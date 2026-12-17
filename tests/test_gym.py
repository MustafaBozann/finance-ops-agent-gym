import asyncio

import pytest

from gym.core import cents, money, rng
from gym.selftest import selftest
from gym.server import ToolError, safe_eval
from gym.tasks import TASKS


@pytest.mark.parametrize("name", sorted(TASKS))
def test_selftest_seed0(name):
    res = asyncio.run(selftest(TASKS[name], 0))
    bad = [r for r in res if not r[1]]
    assert not bad, bad


def test_money_roundtrip():
    for c in (0, 1, 99, 100, 123456, -50, 100000000):
        assert cents(money(c)) == c
    assert cents("1,234.5") == 123450
    with pytest.raises(ValueError):
        cents("12.345")
    with pytest.raises(ValueError):
        cents("abc")


def test_rng_channels_independent():
    assert rng(1, "a").random() == rng(1, "a").random()
    assert rng(1, "a").random() != rng(1, "b").random()


def test_safe_eval():
    assert safe_eval("round(sum([1.005, 2]) * 3, 2)") == 9.02
    for bad in ("__import__('os')", "open('x')", "2**1000", "[x for x in (1,)]"):
        with pytest.raises(ToolError):
            safe_eval(bad)


@pytest.mark.parametrize("name", sorted(TASKS))
def test_generator_deterministic(name):
    a, b = TASKS[name].build(3), TASKS[name].build(3)
    assert a.files == b.files and a.truth["expected"] == b.truth["expected"]


def test_harbor_port_in_sync_and_oracle_passes(tmp_path):
    """The Harbor data and verifier copy match the gym, the standalone oracle scores 1 and a hedge scores 0."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    from gym.tasks.cash_app import BankCashApplication
    task_dir = Path(__file__).resolve().parent.parent / "harbor_tasks" / "bank-cash-application"
    world = BankCashApplication(scale=3).build(7301)
    for t in world.triggers:
        t.fire(world)
    for name, text in world.files.items():
        assert (task_dir / "environment" / "data" / name).read_text(encoding="utf-8") == text, name
    gym_dir = Path(__file__).resolve().parent.parent / "gym"
    for rel in ["core.py", "server.py", "tasks/base.py", "tasks/cash_app.py"]:
        assert (task_dir / "tests" / "gym" / rel).read_bytes() == (gym_dir / rel).read_bytes(), rel

    def verify(out: Path) -> dict:
        env = dict(os.environ, FINOPS_OUTPUT=str(out), FINOPS_LOGS=str(tmp_path / out.stem))
        subprocess.run([sys.executable, str(task_dir / "tests" / "verify.py")], env=env, check=True)
        return json.loads((tmp_path / out.stem / "reward-details.json").read_text())

    oracle = tmp_path / "oracle.json"
    subprocess.run([sys.executable, str(task_dir / "solution" / "solve.py")], check=True,
                   env=dict(os.environ, FINOPS_DATA=str(task_dir / "environment" / "data"), FINOPS_OUTPUT=str(oracle)))
    assert verify(oracle)["reward"] == 1
    doc = json.loads(oracle.read_text())
    hedge = tmp_path / "hedge.json"
    hedge.write_text(json.dumps({"receipts": {k: {"action": "unapplied", "reason": "NO_MATCH"} for k in doc["receipts"]},
                                 "total_applied": "0.00"}))
    assert verify(hedge)["reward"] == 0
    assert verify(tmp_path / "missing.json")["reward"] == 0


def test_verifiers_package_engine_in_sync():
    """environments/finops_gym vendors the gym engine; run environments/finops_gym/sync_engine.py after changing gym/."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    dst = root / "environments" / "finops_gym" / "finops_gym" / "engine"
    rels = ["__init__.py", "core.py", "server.py", "tasks/__init__.py", "tasks/base.py", "tasks/ap_match.py",
            "tasks/cash_app.py", "tasks/payroll_audit.py", "tasks/stock_count.py"]
    for rel in rels:
        assert (dst / rel).read_bytes() == (root / "gym" / rel).read_bytes(), rel

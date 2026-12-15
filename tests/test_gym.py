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

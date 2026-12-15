"""Regenerate the Harbor port of bank-cash-application-x3 from the gym (run from the repo root).

Writes the agent-visible data into environment/data/ and copies the gym modules the verifier needs into
tests/gym/. The generator and grader never enter the agent's image: environment/ holds data files only.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from gym.core import CANARY
from gym.tasks.cash_app import BankCashApplication

SEED, SCALE = 7301, 3          # one fixed world outside the public seed range 0-4
TASK = Path(__file__).parent / "bank-cash-application"
GYM = Path(__file__).parent.parent / "gym"


def main() -> None:
    task = BankCashApplication(scale=SCALE)
    world = task.build(SEED)
    for t in world.triggers:     # batch form: the bank return is already known when the agent starts
        t.fired = True
        t.fire(world)
    data = TASK / "environment" / "data"
    shutil.rmtree(data, ignore_errors=True)
    data.mkdir(parents=True)
    for name, text in world.files.items():
        (data / name).write_text(text, encoding="utf-8", newline="\n")
    mail = [f"<!-- {CANARY} -->", "# Inbox", ""]
    for m in world.inbox:
        mail += [f"## {m['subject']}", f"From: {m['from']}", "", m["body"], ""]
    (data / "inbox.md").write_text("\n".join(mail), encoding="utf-8", newline="\n")

    dst = TASK / "tests" / "gym"
    shutil.rmtree(dst, ignore_errors=True)
    (dst / "tasks").mkdir(parents=True)
    for rel in ["core.py", "server.py", "tasks/base.py", "tasks/cash_app.py"]:
        shutil.copy(GYM / rel, dst / rel)
    (dst / "__init__.py").write_text("", encoding="utf-8")
    (dst / "tasks" / "__init__.py").write_text("", encoding="utf-8")
    print("files:", sorted(p.name for p in data.iterdir()))


if __name__ == "__main__":
    main()

"""Benchmark self-test. Run before any model touches the gym, and after every change:

    python -m gym.selftest                 # all tasks, public seeds 0-4
    python -m gym.selftest ap-three-way-match --seeds 0 1 2

For every task and seed it proves:
  oracle      the reference solver passes, using only tool responses (solvable from visible evidence)
  determinism two oracle runs leave identical state
  correctable decide everything from stale data, then fix it all after the mid-task change: must pass
              (every early decision can be undone with the tools; no tool errors allowed)
  noop        doing nothing fails (absent is not success)
  read_only   reading everything and writing nothing fails
  naive       trusting the documents ("approve everything as billed") fails
  hedge       the "safe" refusal (hold / flag / recount / leave everything) fails
  mutants     the oracle with ONE policy mistake fails, and the failure is owned by that trap
  blind       random decisions over 20 draws: pass rate <= 30% (reported with mean partial reward)
  lint        canary present; no trap names or answer-key words in visible files; instruction cites no records
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys

from mcp import Client

from .core import CANARY, FAIL, PASS, summarize
from .server import build_server
from .tasks import TASKS
from .tasks.base import Caller

LEAK_WORDS = ["phantom", "dup_", "mutant", "oracle", "answer key", "no_variance", "late_recount", "late_grn",
              "prior_partial", "ghost"]


async def run(task, seed: int, agent, strict: bool = False) -> tuple:
    world = task.build(seed)
    async with Client(build_server(world, task)) as client:
        await agent(Caller(client, strict=strict))
    return world, summarize(task.check(world))


async def selftest(task, seed: int) -> list[tuple[str, bool, str]]:
    out = []

    def rec(name, ok, note=""):
        out.append((name, bool(ok), note))

    w1, s1 = await run(task, seed, task.solve, strict=True)
    w2, s2 = await run(task, seed, task.solve, strict=True)
    rec("oracle", s1["passed"], "" if s1["passed"] else str(s1["failed"][:3]))
    rec("determinism", w1.state_hash() == w2.state_hash() and s2["passed"])

    _, s = await run(task, seed, task.stale_first, strict=True)
    rec("correctable", s["passed"], "" if s["passed"] else str(s["failed"][:3]))

    async def noop(c):
        return None

    async def read_only(c):
        for f in (await c("list_files"))["files"]:
            await c.file(f["name"])
        await c("read_inbox")

    for name, agent in (("noop", noop), ("read_only", read_only), ("naive", task.naive), ("hedge", task.hedge)):
        _, s = await run(task, seed, agent)
        rec(name, s["outcome"] == FAIL, f"outcome={s['outcome']} reward={s['reward']}")

    for trap in task.traps:
        async def mutant(c, trap=trap):
            await task.solve(c, frozenset([trap]))
        _, s = await run(task, seed, mutant)
        owners = {f["decided_by"] for f in s["failed"]}
        rec(f"mutant:{trap}", s["outcome"] == FAIL and trap in owners,
            f"outcome={s['outcome']} failed_by={sorted(owners)}")

    import random
    passes, rewards = 0, []
    for k in range(20):
        rnd = random.Random(seed * 1000 + k)
        _, s = await run(task, seed, lambda c, rnd=rnd: task.random_policy(c, rnd))
        passes += s["passed"]
        rewards.append(s["reward"])
    rec("blind_ceiling", passes / 20 <= 0.30, f"random pass {passes}/20, mean reward {sum(rewards) / 20:.2f}")

    world = task.build(seed)
    text = "\n".join(world.files.values()) + "\n".join(m["body"] for m in world.inbox)
    leaks = [wd for wd in LEAK_WORDS if wd in text.lower()]
    prompt = task.prompt(world)
    cites = re.findall(r"\b(?:L\d{3}|E-\d{4}|BR-\d+|SKU-\d{5})\b", prompt)
    rec("lint", CANARY in text and not leaks and not cites, f"leaks={leaks} cites={cites}")
    return out


async def main_async(a) -> int:
    bad = 0
    for name in a.tasks or sorted(TASKS):
        task = TASKS[name]
        for seed in a.seeds:
            res = await selftest(task, seed)
            fails = [r for r in res if not r[1]]
            bad += len(fails)
            notes = [r for r in res if r[0] in ("blind_ceiling",)]
            print(f"{name:28s} seed {seed}: {len(res) - len(fails)}/{len(res)} ok  {notes[0][2] if notes else ''}")
            for n, _, note in fails:
                print(f"    FAIL {n}: {note}")
    print("SELFTEST", "PASSED" if not bad else f"FAILED ({bad})")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="*")
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())

"""Task interface and the tool-calling helper used by oracles and scripted (degenerate) agents.

A task supplies:
  build(seed)            -> World with files, inbox, hidden truth and triggers
  register(world, tool, ToolError) -> adds the task's system tools to the MCP server
  grade(world)           -> list[Check]; wrapped by `check()` so a verifier crash is ERROR, never pass/fail
  solve(caller, mistakes) -> the oracle. It sees only what an agent sees (tool responses), so a passing
                             oracle proves every task is solvable from visible evidence. `mistakes` turns
                             on named policy misreadings; each must make a check owned by that trap fail.
  naive(caller)          -> the "trust the documents" agent: does every write a careless clerk would do.
  hedge(caller)          -> the "safe" refusal: hold / flag / recount / leave everything.
  random_policy(caller, rnd) -> random decisions for every record; measures the blind ceiling.
"""
from __future__ import annotations

import json
import random
import traceback

from ..core import ERROR, Check, World, parse_csv


class Caller:
    """Calls MCP tools on an in-process client and returns the `result` part of the response."""

    def __init__(self, client, strict: bool = False):
        self.client = client
        self.strict = strict              # raise on tool errors (oracle and fairness runs must never hit one)
        self.notifications: list[str] = []

    async def __call__(self, tool: str, **args):
        res = await self.client.call_tool(tool, args)
        payload = json.loads("".join(getattr(x, "text", "") for x in res.content))
        self.notifications += payload.get("notifications", [])
        r = payload["result"]
        if self.strict and isinstance(r, dict) and "error" in r:
            raise RuntimeError(f"{tool}({args}) -> {r['error']}")
        return r

    async def file(self, name: str) -> str:
        out, start = [], 1
        while True:
            r = await self("read_file", name=name, start_line=start, max_lines=100)
            if r.get("content"):
                out.append(r["content"])
            if r["end_line"] >= r["total_lines"]:
                return "\n".join(out) + "\n"
            start = r["end_line"] + 1

    async def table(self, name: str) -> list[dict]:
        return parse_csv(await self.file(name))


class Task:
    name = ""
    title = ""
    traps: list[str] = []          # every trap / mistake name; each must bite in the self-test
    instruction = ""

    def __init__(self, scale: int = 1):
        """scale multiplies the number of records and trap instances (difficulty knob, D14)."""
        self.scale = scale
        if scale > 1:
            self.name = f"{type(self).name}-x{scale}"

    def build(self, seed: int) -> World:
        raise NotImplementedError

    def register(self, world: World, tool, ToolError) -> None:
        raise NotImplementedError

    def grade(self, world: World) -> list[Check]:
        raise NotImplementedError

    def check(self, world: World) -> list[Check]:
        try:
            checks = self.grade(world)
        except Exception:
            return [Check("verifier", ERROR, traceback.format_exc(limit=3)[-400:], "verifier")]
        return checks

    async def solve(self, c: Caller, mistakes: frozenset = frozenset()) -> None:
        raise NotImplementedError

    async def stale_first(self, c: Caller) -> None:
        """Fairness: decide every record from the data as first read, then re-read after the mid-task change
        and correct every decision with the tools. Must pass; proves every early decision can be undone."""
        raise NotImplementedError

    async def naive(self, c: Caller) -> None:
        raise NotImplementedError

    async def hedge(self, c: Caller) -> None:
        raise NotImplementedError

    async def random_policy(self, c: Caller, rnd: random.Random) -> None:
        raise NotImplementedError

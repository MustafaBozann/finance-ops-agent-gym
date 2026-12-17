"""The gym's MCP tools, served to a verifiers rollout.

One server process per rollout. `setup_task` builds the seeded world, and every tool call goes through the
gym's own MCP server for that world, so tools, notifications and the mid-task change behave exactly as in
the gym harness. After each call the world is graded and the summary is written to the rollout state, which
the host reads for the reward. The answer key never leaves this process.
"""
from __future__ import annotations

from typing import Any, cast

import verifiers.v1 as vf
from pydantic import Field

from .engine.core import summarize
from .engine.server import build_server
from .engine.tasks import TASKS

KEEP = ("outcome", "passed", "reward", "check_fraction", "by_owner", "counts")


class FinOpsState(vf.State):
    result: dict[str, Any] = Field(default_factory=dict)
    """Grade of the world after the latest tool call (no answer key, no per-record detail)."""
    tool_calls: int = 0


class FinOpsToolset(vf.Toolset[vf.ToolsetConfig, FinOpsState]):
    TOOL_PREFIX = None  # tools keep the gym's names: read_file, apply_receipt, ...

    def __init__(self, config: vf.ToolsetConfig) -> None:
        super().__init__(config)
        self._task = None
        self._world = None
        self._server = None

    async def setup_task(self, task) -> None:
        self._task = TASKS[task.task_name]
        self._world = self._task.build(task.seed)
        self._server = build_server(self._world, self._task)

    def register(self, mcp) -> None:
        server = cast(Any, mcp)
        server.list_tools = self._with_state(self.list_tools)
        server.call_tool = self._with_state(self.call_tool)

    async def list_tools(self):
        return await self._server.list_tools()

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        result = await self._server.call_tool(name, arguments)
        summary = summarize(self._task.check(self._world))
        self.state.result = {k: summary[k] for k in KEEP}
        self.state.tool_calls = len(self._world.actions)
        return result


if __name__ == "__main__":
    FinOpsToolset.run()

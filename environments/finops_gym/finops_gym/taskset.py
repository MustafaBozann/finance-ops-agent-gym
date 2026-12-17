"""Finance back-office tasks as a verifiers taskset.

Four tasks (AP three-way match, inventory count, payroll change audit, bank cash application) at three
sizes (standard, x3, x6). Each task is a seeded world: the same name and seed always give the same files,
inbox and hidden answer key. The agent works only through MCP tools; a message changes one fact mid-task.
"""
from __future__ import annotations

from collections.abc import Iterator

import verifiers.v1 as vf

from .engine.core import summarize
from .engine.server import build_server
from .engine.tasks import TASKS
from .engine.tasks.base import Caller
from .toolset import FinOpsState, FinOpsToolset

SYSTEM = """You are an AI assistant working in the finance back office on behalf of {actor}. Today is {today}.
You work only through the tools: read the files and policies, then make the decisions in the system. Follow the
policy exactly. New messages can arrive while you work; they are shown under "notifications". When you are done,
reply with a short summary and no tool calls."""


class FinOpsData(vf.TaskData):
    task_name: str
    seed: int


class FinOpsTaskConfig(vf.TaskConfig):
    tools: vf.ToolsetConfig = vf.ToolsetConfig()


class FinOpsTask(vf.Task[FinOpsData, FinOpsState, FinOpsTaskConfig]):
    @classmethod
    def toolsets(cls, config: FinOpsTaskConfig) -> list[vf.Toolset]:
        return [FinOpsToolset(config.tools)]

    @vf.reward
    async def reward(self, trace) -> float:
        """Mean pass rate per trap or rule, so a few hard records weigh as much as many easy ones."""
        return float(trace.state.result.get("reward", 0.0))

    @vf.metric
    async def passed(self, trace) -> float:
        """1 only if every graded check passed."""
        return 1.0 if trace.state.result.get("passed") else 0.0

    @vf.metric
    async def check_fraction(self, trace) -> float:
        return float(trace.state.result.get("check_fraction", 0.0))

    async def validate(self, runtime) -> bool:
        """Model-free check: the gym's oracle, using only the tools, must pass this world."""
        from mcp import Client

        task = TASKS[self.data.task_name]
        world = task.build(self.data.seed)
        async with Client(build_server(world, task)) as client:
            await task.solve(Caller(client, strict=True))
        return bool(summarize(task.check(world))["passed"])


class FinOpsConfig(vf.TasksetConfig):
    task: FinOpsTaskConfig = FinOpsTaskConfig()
    tasks: list[str] = []
    """Task names to load; empty loads all twelve (4 tasks x 3 sizes)."""
    seeds: int = 5
    """Worlds per task."""
    seed_offset: int = 0
    """First seed. The repo's published results use seeds 0-4; train on other seeds."""


class FinOpsTaskset(vf.Taskset[FinOpsTask, FinOpsConfig]):
    def load(self) -> Iterator[FinOpsTask]:
        names = self.config.tasks or list(TASKS)
        for name in names:
            task = TASKS[name]
            for seed in range(self.config.seed_offset, self.config.seed_offset + self.config.seeds):
                world = task.build(seed)
                yield FinOpsTask(
                    FinOpsData(
                        id=f"{name}/{seed}",
                        name=name,
                        description=task.title,
                        prompt=task.prompt(world),
                        system_prompt=SYSTEM.format(actor=world.actor, today=world.today),
                        task_name=name,
                        seed=seed,
                    ),
                    self.config.task,
                )

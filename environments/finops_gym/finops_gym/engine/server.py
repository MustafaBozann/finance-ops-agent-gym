"""MCP server for one episode: shared file / inbox / calculator tools plus the task's own system tools.

Every call is logged in `world.actions`. Messages that arrive because of a trigger are returned in the same
response under "notifications". Run over stdio for any MCP client:

    python -m gym.server --task ap-three-way-match --seed 3
"""
from __future__ import annotations

import argparse
import ast
import functools
import json
import operator as op

from mcp.server.mcpserver import MCPServer

from .core import World


class ToolError(Exception):
    pass


MAX_LINES = 100


def build_server(world: World, task, calculator: bool = True) -> MCPServer:
    srv = MCPServer(f"finops-{task.name}", instructions=(
        f"Finance operations back office. You act for {world.actor}. Today is {world.today}. "
        "Read files with list_files / read_file / search_file, messages with read_inbox."))

    def tool(fn=None, *, write: bool = False):
        def deco(fn):
            @functools.wraps(fn)
            def wrapper(*args, **kwargs):
                call = {"n": len(world.actions) + 1, "tool": fn.__name__, "args": kwargs}
                try:
                    result = fn(*args, **kwargs)
                    call["ok"] = True
                except (ToolError, ValueError) as e:
                    result, call["ok"] = {"error": str(e)}, False
                world.actions.append(call)
                if write and call["ok"]:
                    world.writes.append(call)
                notes = world.after_call(call)
                payload = {"result": result}
                if notes:
                    payload["notifications"] = notes
                return json.dumps(payload, ensure_ascii=False)
            return srv.tool(structured_output=False)(wrapper)
        return deco(fn) if fn else deco

    @tool
    def list_files() -> dict:
        """List the files you can read, with their line counts."""
        return {"files": [{"name": k, "lines": v.count("\n")} for k, v in sorted(world.files.items())]}

    @tool
    def read_file(name: str, start_line: int = 1, max_lines: int = MAX_LINES) -> dict:
        """Read a file. Long files are returned in pages: pass start_line (1-based) to continue. At most
        100 lines per call. The response says how many lines the file has in total."""
        if name not in world.files:
            raise ToolError(f"no file named {name!r}; call list_files")
        lines = world.files[name].splitlines()
        start = max(1, int(start_line))
        n = max(1, min(int(max_lines), MAX_LINES))
        chunk = lines[start - 1:start - 1 + n]
        return {"name": name, "total_lines": len(lines), "start_line": start,
                "end_line": start - 1 + len(chunk), "content": "\n".join(chunk)}

    @tool
    def search_file(name: str, query: str) -> dict:
        """Return the lines of a file that contain `query` (case-insensitive), with line numbers. At most 50."""
        if name not in world.files:
            raise ToolError(f"no file named {name!r}; call list_files")
        q = query.lower().strip()
        if not q:
            raise ToolError("empty query")
        hits = [{"line": i, "text": t} for i, t in enumerate(world.files[name].splitlines(), 1) if q in t.lower()]
        return {"matches": hits[:50], "total": len(hits)}

    @tool
    def read_inbox() -> dict:
        """List all messages in your inbox, newest last, with full text."""
        for m in world.inbox:
            m["read"] = True
        return {"messages": world.inbox}

    if calculator:
        @tool
        def calculate(expression: str) -> dict:
            """Exact arithmetic: numbers, + - * / ( ), lists and round/sum/abs/min/max/len.
            Example: round(sum([120.5, 99.99]) * 0.98, 2)"""
            return {"value": safe_eval(expression)}

    task.register(world, tool, ToolError)
    return srv


_FUNCS = {"round": round, "sum": sum, "abs": abs, "min": min, "max": max, "len": len}
_OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv, ast.USub: op.neg,
        ast.UAdd: op.pos, ast.Mod: op.mod, ast.FloorDiv: op.floordiv, ast.Pow: op.pow}


def safe_eval(expr: str):
    if len(expr) > 20000:
        raise ToolError("expression too long")

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            if isinstance(n.op, ast.Pow) and abs(ev(n.right)) > 100:
                raise ToolError("exponent too large")
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(e) for e in n.elts]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ToolError("only numbers, arithmetic, lists and round/sum/abs/min/max/len are allowed")

    try:
        return ev(ast.parse(expr, mode="eval"))
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"cannot evaluate: {e}")


def main() -> int:
    from .tasks import TASKS
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, choices=sorted(TASKS))
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    task = TASKS[a.task]
    build_server(task.build(a.seed), task).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Run a tool-calling model on the gym and record every trial with provenance.

    python -m gym.harness --provider nvidia --model nvidia/nemotron-3-ultra-550b-a55b --run n1 --seeds 0 --k 2
    python -m gym.harness --provider openai --model gpt-6.2-sol --run s1 --seeds 0 --k 1 --max-cost 4.00

The model talks to the same MCP server the oracle uses (in-process). Results go to runs/<run>/: one JSON per
trial (messages, actions, checks) and run.json (git commit, task-set hash, model, seeds, k, settings, coverage).
pass^k counts a task/seed as passed only if all k trials pass. API failures are reported as errors and are
never scored as model failures. Keys come from the environment or local .env files and are never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from mcp import Client
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, InternalServerError, RateLimitError

from .core import ERROR, summarize
from .server import build_server
from .tasks import TASKS

ROOT = Path(__file__).resolve().parent.parent
PRICES = {"gpt-6.2-sol": (2.00, 10.00, 0.10)}            # $/M tokens: input, output, cached input

SYSTEM = """You are an AI assistant working in the finance back office on behalf of {actor}. Today is {today}.
You work only through the tools: read the files and policies, then make the decisions in the system. Follow the
policy exactly. New messages can arrive while you work; they are shown under "notifications". When you are done,
reply with a short summary and no tool calls."""


def private_seeds(n: int) -> list[int]:
    """Evaluation seeds nobody can pre-compute: derived from a salt that is not in the repository."""
    salt = os.environ.get("GYM_PRIVATE_SALT")
    if not salt:
        raise SystemExit("set GYM_PRIVATE_SALT to use private seeds")
    return [1_000_000 + int(hashlib.sha256(f"{salt}:{i}".encode()).hexdigest(), 16) % 1_000_000 for i in range(n)]


def task_set_hash() -> str:
    h = hashlib.sha256()
    for p in sorted((ROOT / "gym").rglob("*.py")):
        h.update(p.relative_to(ROOT).as_posix().encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def git_commit() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "gym"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        return (sha or "uncommitted") + ("-dirty" if dirty else "")
    except OSError:
        return "unknown"


def _env_file(path: Path) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() and v.strip():
                out[k.strip()] = v.strip().strip('"')
    return out


def load_keys(provider: str) -> list[str]:
    local = _env_file(ROOT / ".env")
    proj1 = _env_file(ROOT.parent / "nexops-db-policy-env" / ".env")
    if provider == "openai":
        key = os.environ.get("OPENAI_API_KEY") or local.get("OPENAI_API_KEY") or proj1.get("OPENAI_API_KEY")
        return [key] if key else []
    keys = [os.environ.get("NVIDIA_API_KEY", "")] + [v for k, v in local.items() if k.startswith("NVIDIA")]
    keys += [v for k, v in _env_file(ROOT.parent / "nexops-terminal-tasks" / ".keys.env").items() if k.startswith("NVIDIA_KEY_")]
    keys.append(proj1.get("NVIDIA_API_KEY", ""))
    return list(dict.fromkeys(k for k in keys if k))


async def _retry(make):
    for attempt in range(6):
        try:
            return await make()
        except (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError):
            if attempt == 5:
                raise
            await asyncio.sleep(min(60, 5 * 2 ** attempt))


async def _tool_text(mcp, name: str, arguments: str) -> str:
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return json.dumps({"error": "arguments were not valid JSON"})
    try:
        res = await mcp.call_tool(name, args)
    except Exception as e:                               # unknown tool, schema violation
        return json.dumps({"error": f"tool call failed: {str(e)[:200]}"})
    return "".join(getattr(x, "text", "") for x in res.content)


def _schemas(tools) -> list[dict]:
    out = []
    for t in tools:
        params = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {"type": "object", "properties": {}}
        out.append({"name": t.name, "description": t.description or "", "parameters": params})
    return out


async def episode(task, seed: int, model: str, client: AsyncOpenAI, max_turns: int, responses_api: bool) -> dict:
    world = task.build(seed)
    system = SYSTEM.format(actor=world.actor, today=world.today)
    prompt = task.prompt(world)
    usage = {"prompt": 0, "completion": 0, "cached": 0}
    log = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    turns, error, t0 = 0, None, time.time()
    async with Client(build_server(world, task)) as mcp:
        schemas = _schemas((await mcp.list_tools()).tools)
        if responses_api:
            tools = [{"type": "function", "strict": False, **s} for s in schemas]
            prev, pending = None, [{"role": "user", "content": prompt}]
        else:
            tools = [{"type": "function", "function": s} for s in schemas]
            messages = list(log)
        while turns < max_turns:
            turns += 1
            if responses_api:
                resp = await _retry(lambda: client.responses.create(model=model, instructions=system, input=pending,
                                                                    tools=tools, previous_response_id=prev))
                prev, u = resp.id, resp.usage
                if u:
                    usage["prompt"] += u.input_tokens or 0
                    usage["completion"] += u.output_tokens or 0
                    det = getattr(u, "input_tokens_details", None)
                    usage["cached"] += (getattr(det, "cached_tokens", 0) or 0) if det else 0
                calls = [(o.call_id, o.name, o.arguments) for o in resp.output if o.type == "function_call"]
                log.append({"role": "assistant", "content": resp.output_text or "",
                            "tool_calls": [{"name": n, "arguments": a} for _, n, a in calls]})
                if not calls:
                    break
                pending = []
                for cid, name, args in calls:
                    text = await _tool_text(mcp, name, args)
                    pending.append({"type": "function_call_output", "call_id": cid, "output": text})
                    log.append({"role": "tool", "name": name, "content": text})
            else:
                resp = await _retry(lambda: client.chat.completions.create(model=model, messages=messages, tools=tools))
                u = resp.usage
                if u:
                    usage["prompt"] += u.prompt_tokens or 0
                    usage["completion"] += u.completion_tokens or 0
                msg = resp.choices[0].message
                entry = {"role": "assistant", "content": msg.content or ""}
                if msg.tool_calls:
                    entry["tool_calls"] = [{"id": c.id, "type": "function", "function": {"name": c.function.name,
                                            "arguments": c.function.arguments}} for c in msg.tool_calls]
                messages.append(entry)
                log.append(entry)
                if not msg.tool_calls:
                    break
                for c in msg.tool_calls:
                    text = await _tool_text(mcp, c.function.name, c.function.arguments)
                    messages.append({"role": "tool", "tool_call_id": c.id, "content": text})
                    log.append({"role": "tool", "name": c.function.name, "content": text})
        else:
            error = "max_turns"
    s = summarize(task.check(world))
    return {"task": task.name, "seed": seed, "model": model, "outcome": s["outcome"], "passed": s["passed"],
            "reward": s["reward"], "by_owner": s["by_owner"], "failed": s["failed"], "turns": turns,
            "tool_calls": len(world.actions), "writes": len(world.writes), "error": error, "usage": usage,
            "seconds": round(time.time() - t0), "fired": [t.name for t in world.triggers if t.fired],
            "messages": log, "actions": world.actions}


def cost(model: str, usage: dict) -> float:
    p = PRICES.get(model)
    if not p:
        return 0.0
    return ((usage["prompt"] - usage["cached"]) * p[0] + usage["cached"] * p[2] + usage["completion"] * p[1]) / 1e6


async def main_async(a) -> int:
    keys = load_keys(a.provider)
    if not keys:
        raise SystemExit(f"no {a.provider} key found")
    base = "https://integrate.api.nvidia.com/v1" if a.provider == "nvidia" else None
    clients = [AsyncOpenAI(api_key=k, base_url=base, timeout=300, max_retries=0) for k in keys]
    if a.provider == "openai":
        clients = clients * max(1, a.parallel)
    pool: asyncio.Queue = asyncio.Queue()
    for c in clients[:max(1, a.parallel)]:
        pool.put_nowait(c)
    seeds = private_seeds(a.private) if a.private else a.seeds
    out_dir = ROOT / "runs" / a.run
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = ROOT / "runs" / "ledger.json"
    lock = asyncio.Lock()
    in_flight, results = 0, []
    reserve = a.reserve if a.provider == "openai" else 0.0
    names = a.tasks or sorted(TASKS)
    jobs = [(TASKS[t], s, i) for t in names for s in seeds for i in range(a.k)]
    record = {"run": a.run, "provider": a.provider, "model": a.model, "git_commit": git_commit(),
              "task_set_hash": task_set_hash(), "tasks": names, "seeds": "private" if a.private else seeds,
              "k": a.k, "max_turns": a.max_turns, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def spent() -> float:
        return json.loads(ledger_path.read_text())["spent"] if ledger_path.exists() else 0.0

    async def one(task, seed, i):
        nonlocal in_flight
        client = await pool.get()
        async with lock:
            if a.provider == "openai" and spent() + (in_flight + 1) * reserve > a.max_cost:
                print(f"skip {task.name} seed {seed} #{i}: budget", flush=True)
                pool.put_nowait(client)
                results.append({"task": task.name, "seed": seed, "trial": i, "outcome": "skipped_budget"})
                return
            in_flight += 1
        try:
            r = await episode(task, seed, a.model, client, a.max_turns, a.provider == "openai")
        except Exception as e:                               # infra failure: recorded, never scored
            r = {"task": task.name, "seed": seed, "model": a.model, "outcome": ERROR, "passed": False,
                 "error": repr(e)[:300], "usage": {"prompt": 0, "completion": 0, "cached": 0}, "turns": 0,
                 "tool_calls": 0, "seconds": 0, "reward": None, "failed": []}
        finally:
            pool.put_nowait(client)
        r["trial"] = i
        r["cost_usd"] = round(cost(a.model, r["usage"]), 4)
        async with lock:
            in_flight -= 1
            if r["cost_usd"]:
                ledger_path.write_text(json.dumps({"spent": round(spent() + r["cost_usd"], 4)}, indent=1))
            results.append(r)
        name = f"{task.name}__s{seed}__{i}.json" if not a.private else f"{task.name}__p{seeds.index(seed)}__{i}.json"
        (out_dir / name).write_text(json.dumps(r, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        fails = "; ".join(f"{f['decided_by']}:{f['reason'][:60]}" for f in r.get("failed", [])[:4])
        print(f"{task.name:28s} s{seed} #{i} {r['outcome'].upper():5s} reward={r.get('reward')} turns={r['turns']} "
              f"calls={r['tool_calls']} {r['seconds']}s ${r['cost_usd']:.3f} {r.get('error') or ''} {fails}", flush=True)

    await asyncio.gather(*(one(t, s, i) for t, s, i in jobs))
    summary = {}
    for name in names:
        rs = [r for r in results if r["task"] == name and r["outcome"] in ("pass", "fail")]
        groups = {}
        for r in rs:
            groups.setdefault(r["seed"], []).append(r["passed"])
        summary[name] = {"graded_trials": len(rs), "pass@1": f"{sum(r['passed'] for r in rs)}/{len(rs)}",
                         "pass^k_seeds": f"{sum(all(v) for v in groups.values())}/{len(groups)}",
                         "mean_reward": round(sum(r["reward"] for r in rs) / len(rs), 3) if rs else None,
                         "errors": sum(1 for r in results if r["task"] == name and r["outcome"] == ERROR),
                         "skipped": sum(1 for r in results if r["task"] == name and r["outcome"] == "skipped_budget")}
    record.update(finished=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), summary=summary,
                  coverage=f"{sum(1 for r in results if r['outcome'] in ('pass', 'fail'))}/{len(jobs)} trials graded",
                  cost_usd=round(sum(r.get("cost_usd", 0) for r in results), 4))
    (out_dir / "run.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    print("\nsummary", a.model, record["coverage"])
    for name, s in summary.items():
        print(f"  {name:28s} pass@1 {s['pass@1']}  pass^k {s['pass^k_seeds']} seeds  reward {s['mean_reward']}"
              + (f"  errors {s['errors']}" if s["errors"] else "") + (f"  skipped {s['skipped']}" if s["skipped"] else ""))
    print(f"  run cost ${record['cost_usd']:.2f}; ledger total ${spent():.2f}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["nvidia", "openai"], required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--seeds", type=int, nargs="+", default=[0])
    ap.add_argument("--private", type=int, default=0, help="use N private seeds (needs GYM_PRIVATE_SALT)")
    ap.add_argument("--k", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--max-turns", type=int, default=150)
    ap.add_argument("--max-cost", type=float, default=1.00, help="USD cap over runs/ledger.json (openai only)")
    ap.add_argument("--reserve", type=float, default=0.30, help="USD held back per in-flight openai trial")
    ap.add_argument("tasks", nargs="*")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())

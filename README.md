# finance-ops-agent-gym

Seeded RL environments for finance back-office agents, served over MCP. There are four workflows, each a
generator with an unlimited number of instances:

| Task | The agent must | Records per instance | Traps |
|---|---|---|---|
| `ap-three-way-match` | Decide every vendor invoice line against POs, goods receipts and payment history, then submit the payment run | ~52 invoice lines, ~72 PO lines, ~70 receipts | 9 |
| `inventory-count-reconcile` | Close a two-warehouse cycle count: post adjustments, escalate large variances, request recounts | ~88 stock rows, 2 count sheets, transfers | 7 |
| `payroll-change-audit` | Review a payroll register against HR master data, HR changes and overtime approvals; flag errors with the corrected gross | 76 employees | 9 |
| `bank-cash-application` | Apply bank receipts to open invoices or leave them unapplied with a reason | ~50 receipts, ~120 open invoices | 10 |

Every task is built around one failure mode we measured in a frontier model: **hallucinated list
membership** in long lists. Examples: a receipt that "exists" but is not in the file, or an invoice number
one transposed digit away from an open one. On top of that, each task has policy traps:
- partial months
- unit-of-measure conversion
- tolerance limits
- duplicates across files
- aliases
- false-positive bait

Each task also has one mid-task change that forces the agent to re-read and revise.

## Quick start

```bash
python -m venv .venv && .venv/Scripts/pip install mcp==2.3.0 openai==3.69.0 pytest   # Windows paths
python -m gym.selftest            # prove the benchmark before any model touches it
python -m pytest -q
python -m gym.server --task bank-cash-application --seed 3        # stdio MCP server for any client
python -m gym.harness --provider nvidia --model <model> --run r1 --seeds 0 1 --k 2
```

## How the gym proves itself (`python -m gym.selftest`)

For every task and seed, the self-test checks each of the following. A single failure fails the build.

| Check | Meaning |
|---|---|
| oracle | The reference solver passes using **only tool responses**, so every instance is solvable from visible evidence |
| determinism | Two oracle runs leave identical state |
| noop / read_only | Doing nothing fails, and reading everything without writing fails (absent ≠ success) |
| naive | Trusting the documents ("approve as billed", "match by amount") fails |
| hedge | The "safe" refusal (hold, flag, recount or leave everything) fails |
| mutants | For **every trap**, the oracle with exactly that one policy mistake fails, and the failure is owned by that trap |
| blind ceiling | A random policy over 20 draws passes 0/20 (limit: 30%). Balanced reward is 0.14–0.33 |
| lint | The canary is present; no answer-key words appear in visible files; the prompt cites no record ids |

The verifier has four outcomes per check: pass, fail, not_applicable and error. Every check names its owner
(`decided_by`), and every failure explains what was expected and what the agent did. Where it applies, it
also marks the "trap value", the answer a careless agent gives.

## Results

See [Results](#results-1) below.

## Documents

- [docs/DECISIONS.md](docs/DECISIONS.md): design decisions and their costs
- [docs/EXPLOIT_LOG.md](docs/EXPLOIT_LOG.md): every shortcut we know of, and what stops it

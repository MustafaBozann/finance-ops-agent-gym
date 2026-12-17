# finops-gym

Four finance back-office jobs for tool-using agents: AP three-way match, inventory count reconciliation,
payroll change audit and bank cash application. Each comes in three sizes (standard, x3, x6), so there are
twelve task names. Every task is a seeded world: the same name and seed always give the same files, inbox
and hidden answer key.

The agent works only through MCP tools (read files, search, read the inbox, a calculator, and the task's
own system actions such as `apply_receipt` or `approve_line`). Partway through, a message changes one fact,
and the agent has to notice and correct earlier decisions.

Source, design notes and model results: https://github.com/MustafaBozann/finance-ops-agent-gym

## Scoring

- `reward`: mean pass rate per trap or policy rule. A few hard records count as much as many easy ones.
- `passed` (metric): 1 only if every graded check passed. This is the number to report for evaluation.
- `check_fraction` (metric): plain share of checks passed.

The world is graded after every tool call, inside the tool server. The answer key never leaves that process.

## Run

Linux only (verifiers uses `fcntl`).

```
vf-validate finops-gym --runtime.type subprocess
vf-run finops-gym -m <model> --env.agent.harness.id null --env.agent.runtime.type subprocess \
  --env.taskset.tasks bank-cash-application --env.taskset.seeds 5
```

Taskset options: `--env.taskset.tasks` (names, default all twelve), `--env.taskset.seeds` (worlds per task,
default 5), `--env.taskset.seed-offset` (first seed, default 0). The published results use seeds 0 to 4,
so train on other seeds.

## Checks

| Check | Result |
|---|---|
| `vf-validate`, all 12 tasks x 5 seeds | 60/60 valid: the oracle passes every world, an untouched world scores 0 |
| One rollout, Nemotron-3 Ultra on `bank-cash-application` seed 0 | reward 0.744, not passed (hit the 40-turn cap) |

## Tasks

| Name | What the agent does |
|---|---|
| `ap-three-way-match` | Match invoice lines to purchase orders and receipts, approve or hold each line |
| `inventory-count-reconcile` | Compare counts to the ledger, recount or post adjustments, escalate large ones |
| `payroll-change-audit` | Check payroll changes against HR records and policy, flag the wrong ones |
| `bank-cash-application` | Apply bank receipts to open invoices, or leave them unapplied with a reason |

Add `-x3` or `-x6` to a name for three or six times the records and traps.

# finance-ops-agent-gym

My office benchmark showed that strong models slip when they have to check whether a record is in a long
list. Finance back-office work is mostly that, so this gym turns it into tasks you can generate without
limit, with a size setting.

GPT-6.2 Sol passes 11 of 12 at normal size, 10 of 12 at three times the data and 2 of 5 at six times. The
mistakes are real ones, like a payment applied to an invoice that was already closed, or a recount nobody
needed. My own self-test caught three generator bugs before any model ran. The rest of what I had to fix is
in the table near the end.

Other environments I've built: [ecommerce-returns-policy-env](https://github.com/MustafaBozann/ecommerce-returns-policy-env), [agent-terminal-tasks](https://github.com/MustafaBozann/agent-terminal-tasks) and [mcp-office-agent-benchmark](https://github.com/MustafaBozann/mcp-office-agent-benchmark).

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

### Difficulty knob

Every task has `-x3` and `-x6` variants (for example `ap-three-way-match-x3`). They have three or six times
the records and the trap instances, under the same rules. The AP x3 invoice has ~150 lines. The cash x3
statement has ~150 receipts against ~370 open invoices; cash x6 has ~290 receipts against ~720.

## Results

Settings:
- **Models:** `gpt-6.2-sol` (frontier) and, as a free mid-size model, `nemotron-3.5-super-120b`.
- **Runs:** k = 1 per seed.
- **Provenance:** all Sol runs below share task-set hash `ee3b0fd4bace06d2`, the same code (see `run.json` in
  each run).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/volume-dark.svg">
  <img alt="GPT-6.2 Sol pass rate: 11/12 at standard size, 10/12 at 3x, 2/5 at 6x" src="docs/charts/volume-light.svg">
</picture>

| Task | Sol, standard (seeds 0–2) | Sol, x3 (seeds 0–2) | Sol, x6 (seeds 0–1) | Nemotron-super, standard (seed 0) |
|---|---|---|---|---|
| ap-three-way-match | 2/3 | 2/3 | not run (cost) | 1/1 |
| inventory-count-reconcile | 3/3 | 3/3 | 1/2 | 0/1 |
| payroll-change-audit | 3/3 | 3/3 | 1/2 | 1/1 |
| bank-cash-application | 3/3 | 2/3 | 0/1 (+1 error) | 1/1 |
| **Total** | **11/12 (92%)** | **10/12 (83%)** | **2/5 (40%)** | **3/4** |

The x6 run (`s7-x6`) used the same task code apart from the generator fix in finding 10, which leaves every
earlier world unchanged. Cash x6 seed 1 is an `error`, not a failure: the API account ran out of credit
before the trial started. **x6 is the variant to use when a frontier pass rate near or below 50% is wanted.**

Cost per Sol trial:
- **Standard:** $0.03–0.11.
- **x3:** $0.08–0.49. AP x3 is the most expensive because Sol decides lines one call at a time.
- **x6:** $0.19–0.31 (payroll, inventory, cash).
- **Total Sol spend** for this repo, including development runs: $4.71.

**Every frontier failure is a list-membership error, in both directions:**
- *AP, standard, seed 1:* approved a line whose PO line has **no goods receipt** (`phantom`).
- *AP, x3, seed 0:* approved phantom line L026, which has no receipt for PO line 4503-240. It also **held**
  line L141 as NO_RECEIPT, although `GRN-78753` for that PO line is in the file.
- *Cash, x3, seed 0:* left `BR-818005` unapplied as NO_MATCH. The remittance cites `SI-51100`, which is open
  for the same customer at exactly that amount, one row among 366 open invoices.
- *Cash, x6, seed 0:* applied a receipt whose remittance cites an invoice that is **not open** for that
  customer (policy: leave it NOT_OPEN).
- *Inventory, x6, seed 1:* requested recounts for five rows whose count already matched, and posted a
  variance above the 500.00 limit instead of escalating it.
- *Payroll, x6, seed 1:* flagged a correctly prorated mid-month joiner as PAY_MISMATCH (false positive).

So more volume does not make the rules harder. It makes the lookups unreliable, and that is the failure mode
this gym is built to train and measure. With k = 1, a frontier model fails roughly one instance in six on the
AP and cash tasks. The pass^k gap is where these environments are useful.

At x3 size Nemotron-super failed all three graded tasks. Its rewards were inventory 0.23, payroll 0.87 and cash 0.91. The AP x3 trial hit an API timeout and is recorded as an error, not as a failure. So x3 separates the two models clearly.

Nemotron-super failed the standard inventory close. It posted two above-limit variances that it should have
escalated, and it missed small variances. That is a judgement and arithmetic failure, not a lookup failure.

These are small samples (k = 1, 3 seeds per cell). They show where the difficulty sits; they are not a
leaderboard.

## What we found in our own pipeline, and how we fixed it

| # | Problem | How we found it | Fix |
|---|---|---|---|
| 1 | **The environment punished a correct model.** Sol escalated a variance from the first count. After the mid-task recount it posted the right adjustment, but no tool could withdraw the escalation, so it failed. | Reading a failed Sol trial (inventory, seed 2) | Added `withdraw_request`, plus a **correctable** self-test: a scripted agent decides everything from stale data, then fixes every decision after the change. It must pass on every task and seed, with zero tool errors. This failure is not counted in the results. |
| 2 | The case-pack trap silently disappeared on seeds 0 and 3 (the generator turned it into a no-variance row) | Self-test: the `case_uom` mutant passed instead of failing | Rewrote the generator to keep that stock in whole cases. The mutant check now guards every trap on every seed. |
| 3 | Partial-credit reward was inflated: a random policy scored 0.36–0.71 because normal records outnumber traps | Self-test blind ceiling | Reward is now the mean pass rate per owner group. Random scores 0.14–0.33. |
| 4 | Standard size was too easy: Sol 11/12, and even a free mid-size model passed 3/4 | Model runs | Added the x3 difficulty variants. More volume exposes the lookup failures without changing the rules. |
| 5 | Alias generation dead-ended at x3 size (no customers with a unique first word were left) | Self-test crash on `bank-cash-application-x3` | Aliases are built from name + sector ("ALDER LOG BV"), which is always unique |
| 6 | Two oracle crashes: a mutant with no "safe" first write, and a shadowed variable | Self-test, before any model ran | Fixed. The oracle now runs in strict mode, where any tool error fails the self-test. |
| 7 | The free NVIDIA endpoint returned 429 on all keys for the 550B model | First dev run | The harness recorded the trials as `error`, not as model failures (by design). Development moved to a model that was available. |
| 8 | The leak lint flagged the ordinary word "expected" in a policy | Self-test lint | The word list now holds only answer-key vocabulary |
| 9 | `apply_receipt` accepted only a JSON list. A model that sent "SI-1, SI-2" as a string was rejected by schema validation before our code ran | Nemotron x3 trial log | The tool now accepts a list or a comma-separated string, as a real system would. Tool friction must not decide the outcome. |
| 10 | **Inventory SKU ids could collide.** Random 5-digit ids had no uniqueness check, so one SKU could hold two roles (a matching count and a variance). The chance was about 1.5% per world at standard size, 13% at x3 and 40% at x6. | Self-test on the new x6 variant: the oracle failed on 3 of 5 seeds | Ids are redrawn on collision. Worlds without a collision keep the exact same random stream, so every earlier world and result is unchanged (verified by state hash). |
| 11 | A Harbor port that ships the gym inside the agent's container would hand the agent the generator and the answer key | Design review of the port | The agent image holds data files only. The generator, grader and seed live only in the verifier image (`environment_mode = "separate"`). |

## Harbor port (`harbor_tasks/bank-cash-application`)

`bank-cash-application-x3` on a fixed seed (7301, outside the public range), packaged as a
[Harbor](https://github.com/laude-institute/harbor) task, in batch form:
- The agent reads `/app/data/` (read-only) and writes `/app/output/cash_application.json`.
- The verifier runs in a **separate** container. It rebuilds the world from the seed and **replays the
  agent's decisions through the gym's own MCP tools**, so balance and open-invoice validation are identical.
  It then grades with the gym's `grade()`. Reward is 1 only when every check passes;
  `reward-details.json` holds the balanced partial reward and the failed checks.
- The bank return is known from the start (`bank_returns.csv`, `inbox.md`), because a terminal task has no
  tool-call hook for a mid-task change.

| Check | Result |
|---|---|
| `harbor lint --select ALL` | 0 findings |
| Oracle (`solution/solve.py`, reads only `/app/data`) in Docker | reward 1.0 |
| `nop` agent in Docker | reward 0.0 |
| Hedge, a missing receipt, and malformed JSON (pytest) | reward 0, no crash |

`python -m harbor_tasks.build` regenerates the data and the verifier's copy of the gym. A pytest check fails
if either drifts from the gym.

## Verifiers package (`environments/finops_gym`)

All twelve tasks as a [verifiers](https://github.com/PrimeIntellect-ai/verifiers) taskset, for the Prime
Intellect Environments Hub and RL training. Each rollout gets its own tool server holding the world, so the
agent sees the same MCP tools and the same mid-task message as in the gym harness. The world is graded after
every tool call and only the grade goes back to the trainer.

| Check | Result |
|---|---|
| `vf-validate`, 12 tasks x 5 seeds (Linux, in Docker) | 60/60 valid: the oracle passes every world, an untouched world scores 0 |
| One rollout, Nemotron-3 Ultra on `bank-cash-application` seed 0 | reward 0.744, not passed (hit the 40-turn cap) |

The package carries a copy of `gym/`. `python environments/finops_gym/sync_engine.py` refreshes it, and a
pytest check fails if the copy drifts.

## Repository layout

```
gym/core.py          RNG channels, money in cents, World, checks, reward
gym/server.py        MCP server: file / inbox / calculator tools + the task's system tools
gym/tasks/*.py       one generator, policy, tools, verifier, oracle and scripted agents per task
gym/selftest.py      the benchmark self-test
gym/harness.py       model runner with provenance, budget cap and pass^k
harbor_tasks/        Harbor port of bank-cash-application-x3 (+ build script)
environments/        verifiers taskset for the Environments Hub (copy of gym/ inside)
tests/               pytest: self-test on seed 0 for all 12 tasks, money, RNG, calculator, determinism,
                     Harbor port in sync and scoring correctly, verifiers copy in sync
```

## Roadmap

- Harbor ports of the other three tasks
- More seeds and k ≥ 4 per model, for pass^k curves
- Messy-format variants: free-text remittances, scanned-invoice text, mixed date formats

## Documents

- [docs/DECISIONS.md](docs/DECISIONS.md): design decisions and their costs
- [docs/EXPLOIT_LOG.md](docs/EXPLOIT_LOG.md): every shortcut we know of, and what stops it

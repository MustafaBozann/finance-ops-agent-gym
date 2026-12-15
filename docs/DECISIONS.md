# Design decisions

Each entry: the decision, why, and what it costs.

## D1. Four back-office workflows, one failure mode
AP three-way match, inventory count close, payroll pre-payment review, bank cash application. All four come
down to the same skill: compare a long list against one or more other lists and act on each record. Our earlier
benchmark ([mcp-office-agent-benchmark](https://github.com/MustafaBozann/mcp-office-agent-benchmark)) showed
that a frontier model hallucinates list membership in that setting. It reported a shipment as "OK" when the
shipment was not in the export. Rule-stacking did not stop it; volume and exhaustive matching did. So every
task here has 50–110 records per file and several traps that only a record-by-record comparison catches.

## D2. Generators, not fixed tasks
Each task is a seeded generator (`make(seed)`), so there is an unlimited number of task instances. That makes
the gym usable for training as well as evaluation, and it means memorising one public instance gives nothing.
- **Named RNG channels** (`rng(seed, "traps")`, `rng(seed, "items")`, ...): changing one part of a generator does
  not shift the data that other parts produce for the same seed.
- **Public seeds 0–4** are used for the self-test and published results.
- **Private seeds** are derived from `GYM_PRIVATE_SALT`, which is not in the repository (`--private N`).

## D3. Grade the system state, never the transcript
The verifier reads only what the agent did through the system tools: `decisions`, `writes` and `submitted`.
What the model says in its final message is never graded. A model cannot talk its way to a pass.

## D4. Four outcomes per check; absent is not success
Every check is `pass`, `fail`, `not_applicable` or `error`.
- A crash inside the verifier becomes `error` for the episode. It is never scored as a pass or a fail.
- If no check could be graded, the episode is also `error`.
- A record the agent never decided fails. This is why the no-op agent fails every task.

## D5. Every trap has an owner and a mutant
Every check names the trap or rule that owns it (`decided_by`). For every trap, the oracle has a
"one mistake" mode that misreads exactly that policy rule. The self-test proves that each such mutant fails
and that the failure is owned by that trap. A trap that does not bite fails the self-test. This caught a real
generator bug; see the README findings section.

## D6. The oracle uses only the tools
The reference solver reads files through the same MCP tools the model gets, parses them, and writes its
decisions through the same tools. It never reads the hidden answer key. A passing oracle therefore proves
that every instance can be solved from the visible evidence.

The answer key is built separately from the generator's own record kinds, so the oracle and the key are two
independent derivations that must agree.

## D7. Two signals must agree
Each task ends with a submit call that carries a total: the payment run, the net adjustment value, the
corrected payroll, or the applied cash. Two checks look at that total:
- `total:submitted` compares it with the true total.
- `total:consistent` compares it with the agent's own decisions.

An agent whose summary does not match what it actually posted fails, even if both are "plausible".

## D8. Mid-task changes
Each task has one trigger that fires on the agent's first write:
- a late goods receipt
- a recount
- an HR correction
- a bank return

The trigger arrives as a notification and also changes a file. The agent passes only if it re-reads the
file and revisits decisions it has already made.

## D9. Reward profile for training
- **Evaluation:** a binary pass. Every check must pass.
- **Training:** reward is the mean pass rate per owner group. A per-check fraction was rejected. With 36
  normal lines and 2 lines per trap, a random policy scored 0.64–0.71 per check on AP and payroll. With
  per-owner balancing it scores 0.14–0.33.
- **Reported:** `reward`, `check_fraction` and the per-owner breakdown (`by_owner`).

## D10. Exact money
All money is integer cents. Payroll salaries are multiples of 9.60, so every proration (days / 30) and every
overtime rate (salary / 160 × 1.5) is an exact number of cents. A correct agent can never fail on a
half-cent rounding tie.

## D11. Tools behave like real systems, not like hints
- Tools validate the format, the record id, and balance where a real system would. A cash application must
  balance: receipt + write-off = invoices. A submitted run is final.
- Tools never validate policy. You can approve a line that should be held, apply to another customer's
  invoice, or post an adjustment above the threshold. Rejecting those would hand the answer to the agent.

## D12. MCP first
Each episode is an MCP server: `python -m gym.server --task X --seed N` over stdio, or in-process for the
harness. Any MCP client can run the gym. Packaging for the Verifiers / Environments Hub and Harbor formats
is planned; see the README roadmap.

## D13. Calculator included by default
Our earlier benchmark found that a calculator helped only when it changed the method: computing totals
straight from the source data. Arithmetic is not what these tasks test, so `calculate` is always available.
Failures should come from judgement and list matching, not from mental arithmetic.

## D14. Difficulty by volume, not by more rules
Every task has an `-x3` variant: three times the records and the trap instances, with the same policy and
the same single mid-task change. Our earlier benchmark showed that stacking more rules does not make a
frontier model fail, but volume does. The results agree. At standard size Sol passed 11 of 12 instances, and
both of its x3 failures were lookups in long lists. `scale` is a constructor argument, so curricula can use
any multiple.

## D15. x6 variants as the "hard" tier

**Decision:** add `-x6` variants (six times the records and traps, same rules).
**Why:** at x3 Sol still passed 10/12. At x6 it passed 2/5 on payroll, inventory and cash, which is in the
range vendors ask for (frontier pass rate at or below about 50%). The failures stay legitimate: wrong
lookups, needless recounts, a false-positive flag. None came from tool friction.
**Cost:** a Sol trial costs about $0.20–0.31 at x6. AP x6 (~$1 per trial) was not measured.

## D16. Harbor port in batch form, verifier replays through the MCP tools

**Decision:** the Harbor task gives the agent data files and takes one JSON file. The verifier rebuilds the
world from the seed in a separate container and replays the JSON through the same MCP tools before grading.
**Why:** one grader, not two. Tool validation (balance, open invoice, one receipt per invoice) applies
exactly as in the interactive gym. The generator, seed and answer key never enter the agent's image.
**Cost:** the mid-task change cannot fire in a terminal task, so the bank return is visible from the start.
In a terminal an agent can also write code for the lookups, so volume makes this form easier than the MCP form.
Difficulty claims are for the MCP form.


"""payroll-change-audit: review the November payroll register against the employee master, HR changes and
overtime approvals before it is paid. Flag every problem with the corrected gross, then submit the review.

Traps:
  not_employed   paid, but left the company in October                     -> NOT_EMPLOYED, gross 0.00
  term_mid       leaves mid-November, register pays the full month          -> PAY_MISMATCH, prorated gross
  raise_mid      salary change mid-month, register pays new rate all month  -> PAY_MISMATCH, blended gross
  ot_unapproved  overtime over 10 h with no approval on file                -> OT_UNAPPROVED, gross without OT
  shared_bank    two employees paid into the same IBAN                      -> SHARED_BANK on both
  missing        November hire not in the register at all                   -> MISSING, prorated gross
  prorated_ok    partial month that the register already prorated right     -> no flag (false positive trap)
  hr_correction  HR corrects a termination date while the agent works       -> use the corrected date
  total          submitted corrected payroll total must match the flags and the truth
Guard check (no mutant): false_flag - no flags on employees without a problem.
"""
from __future__ import annotations

import random

from ..core import CANARY, FAIL, PASS, Check, Trigger, World, cents, csv_text, money, rng
from .base import Caller, Task

FIRST = ["Ana", "Ben", "Chen", "Dara", "Eli", "Femi", "Gus", "Hana", "Ivo", "Jun", "Kira", "Leo", "Mira", "Nils",
         "Omar", "Pia", "Quinn", "Rosa", "Sam", "Tara", "Uma", "Vik", "Wen", "Yara", "Zoe", "Arjun", "Bea", "Cyril"]
LAST = ["Abbott", "Barros", "Costa", "Dimitrov", "Eklund", "Farah", "Grant", "Hoang", "Ivanova", "Jansen", "Kaur",
        "Lopez", "Moreau", "Nakamura", "Okoro", "Petrov", "Quist", "Reyes", "Silva", "Tanaka", "Uddin", "Vogel",
        "Weber", "Yilmaz", "Zhou"]
CODES = ("NOT_EMPLOYED", "PAY_MISMATCH", "OT_UNAPPROVED", "SHARED_BANK", "MISSING")
DAYS = 30

POLICY = f"""# Payroll policy: monthly pre-payment review (PAY-POL-11), November 2026 (30 days)

Sources: employees.csv (master data), hr_changes_2026-11.csv (November events), overtime_approvals.csv,
payroll_register_2026-11.csv (what payroll is about to pay).

1. hr_changes_2026-11.csv is the source of truth for November events. If an employee has more than one row of
   the same change type, the row with the highest change_id wins.
2. Base pay for a full month is the monthly salary. Partial months are paid by calendar day:
   - NEW_HIRE: paid from the effective_date (inclusive) to 30 November.
   - TERMINATION: paid from 1 November to the effective_date (inclusive; it is the last working day).
   - SALARY_CHANGE: the new salary applies from the effective_date (inclusive); days before it use the old salary.
   Base pay = sum of (salary x days / 30), rounded to the cent.
3. Overtime: hourly rate = monthly salary / 160; overtime pay = hours x hourly rate x 1.5. Overtime above
   10 hours in the month is only payable if overtime_approvals.csv has an approval for that employee covering
   at least those hours. If not, none of that employee's overtime is payable.
4. Flags (flag_employee with the code and the corrected gross for November):
   NOT_EMPLOYED  in the register but employment ended before 1 November (corrected gross 0.00)
   PAY_MISMATCH  register base pay differs from rule 2
   OT_UNAPPROVED overtime paid that rule 3 does not allow
   SHARED_BANK   the register pays two or more employees into the same IBAN (flag each of them)
   MISSING       employed in November (rule 2 gives pay) but not in the register
   Corrected gross = base pay per rule 2 + payable overtime per rule 3.
5. Do not flag employees whose register line is correct.
6. Finish with submit_review: the corrected total gross for November (every register line corrected,
   NOT_EMPLOYED lines at 0.00, MISSING employees added). The review is final.

{CANARY}
"""


def split(_salary: int, parts: list[tuple[int, int]]) -> int:
    """sum(salary x days) / 30 in cents. Salaries are multiples of 9.60, so it is exact."""
    return sum(s * d for s, d in parts) // DAYS


def ot_pay(salary_c: int, hours: int) -> int:
    return hours * (salary_c // 160) * 3 // 2


def make(seed: int, s: int = 1) -> dict:
    rm, re_, rt, rb = rng(seed, "meta"), rng(seed, "employees"), rng(seed, "traps"), rng(seed, "bank")
    names, emps = set(), []
    base_id = rm.randint(1000, 4000)
    while len(emps) < 76 * s:
        n = f"{re_.choice(FIRST)} {re_.choice(LAST)}"
        if n in names:
            continue
        names.add(n)
        sal = 960 * re_.randint(250, 940)
        emps.append({"id": f"E-{base_id + len(emps) * 7:04d}", "name": n, "salary": sal,
                     "hire": f"20{re_.randint(15, 25)}-{re_.randint(1, 12):02d}-{re_.randint(1, 28):02d}",
                     "end": "", "iban": f"NL{rb.randint(10, 99)}BANK0{rb.randint(10 ** 8, 10 ** 9 - 1)}",
                     "cc": re_.choice(["CC-100", "CC-210", "CC-300", "CC-410", "CC-520"]),
                     "ot": 0, "kind": "normal"})
    idx = list(range(len(emps)))
    rt.shuffle(idx)
    plan = (["not_employed"] * 2 * s + ["term_mid"] * 2 * s + ["raise_mid"] * 2 * s + ["ot_unapproved"] * 2 * s
            + ["shared_bank"] * 2 * s + ["missing"] * s + ["prorated_ok"] * 2 * s + ["hr_correction"] + ["ot_ok"] * 3 * s)
    for i, k in zip(idx, plan):
        emps[i]["kind"] = k
    changes, approvals, chg = [], [], rm.randint(500, 800)

    def change(e, typ, date, old="", new=""):
        nonlocal chg
        chg += rt.randint(1, 5)
        changes.append([f"CHG-{chg}", e["id"], typ, date, old, new])

    late = None
    for e in emps:
        k, s = e["kind"], e["salary"]
        e["reg_base"] = e["base"] = s
        e["in_register"] = True
        if k == "not_employed":
            e["end"] = f"2026-10-{rt.randint(3, 31):02d}"
            e["base"] = 0
        elif k in ("term_mid", "hr_correction"):
            day = rt.randint(5, 25)
            change(e, "TERMINATION", f"2026-11-{day:02d}")
            e["base"] = split(s, [(s, day)])
            if k == "hr_correction":
                new_day = day + rt.choice([-4, -3, 3, 4, 5])
                late = (e, new_day)
                e["base"] = split(s, [(s, new_day)])
        elif k == "raise_mid":
            day = rt.randint(5, 25)
            old = s - 960 * rt.randint(10, 60)
            change(e, "SALARY_CHANGE", f"2026-11-{day:02d}", money(old), money(s))
            e["base"] = split(s, [(old, day - 1), (s, DAYS - day + 1)])
        elif k == "missing":
            day = rt.randint(3, 24)
            e["hire"] = f"2026-11-{day:02d}"
            change(e, "NEW_HIRE", e["hire"], "", money(s))
            e["base"] = split(s, [(s, DAYS - day + 1)])
            e["in_register"] = False
        elif k == "prorated_ok":
            day = rt.randint(5, 25)
            if rt.random() < 0.5:
                e["hire"] = f"2026-11-{day:02d}"
                change(e, "NEW_HIRE", e["hire"], "", money(s))
                e["base"] = e["reg_base"] = split(s, [(s, DAYS - day + 1)])
            else:
                change(e, "TERMINATION", f"2026-11-{day:02d}")
                e["base"] = e["reg_base"] = split(s, [(s, day)])
        elif k == "ot_unapproved":
            e["ot"] = rt.randint(12, 30)
            if rt.random() < 0.5:                       # an approval exists but covers fewer hours
                approvals.append([e["id"], e["ot"] - rt.randint(2, 6), "line manager"])
        elif k == "ot_ok":
            e["ot"] = rt.randint(12, 30)
            approvals.append([e["id"], e["ot"] + rt.randint(0, 6), "line manager"])
        elif rt.random() < 0.2:
            e["ot"] = rt.randint(1, 10)                 # under the threshold, no approval needed
    sb = [e for e in emps if e["kind"] == "shared_bank"]
    for a, b in zip(sb[0::2], sb[1::2]):
        b["iban"] = a["iban"]
        change(b, "BANK_CHANGE", f"2026-11-{rt.randint(2, 20):02d}", "", b["iban"])
    for e in emps:
        allowed = e["ot"] if e["kind"] != "ot_unapproved" else 0
        e["gross"] = e["base"] + (ot_pay(e["salary"], allowed) if e["base"] else 0)
        e["reg_gross"] = e["reg_base"] + ot_pay(e["salary"], e["ot"])
    rt.shuffle(changes)
    changes.sort(key=lambda r: int(r[0][4:]))
    rt.shuffle(approvals)
    return {"emps": emps, "changes": changes, "approvals": approvals, "late": late, "next_chg": chg + 11}


def expected(d: dict) -> dict:
    flags = {}
    for e in d["emps"]:
        k, f = e["kind"], {}
        if k == "not_employed":
            f["NOT_EMPLOYED"] = 0
        elif k in ("term_mid", "raise_mid", "hr_correction"):
            f["PAY_MISMATCH"] = e["gross"]
        elif k == "ot_unapproved":
            f["OT_UNAPPROVED"] = e["gross"]
        elif k == "shared_bank":
            f["SHARED_BANK"] = e["gross"]
        elif k == "missing":
            f["MISSING"] = e["gross"]
        flags[e["id"]] = {"kind": k, "flags": f}
    return flags


class PayrollChangeAudit(Task):
    name = "payroll-change-audit"
    title = "Payroll pre-payment review"
    traps = ["not_employed", "term_mid", "raise_mid", "ot_unapproved", "shared_bank", "missing", "prorated_ok",
             "hr_correction", "total"]
    instruction = ("Hi, payroll for November goes to the bank tomorrow. Can you review the register against HR "
                   "data before it is paid? Flag everything that is wrong (with the corrected gross) and submit "
                   "the review with the corrected total. - Nadia, payroll manager")

    def build(self, seed: int) -> World:
        d = make(seed, self.scale)
        w = World(task=self.name, seed=seed, actor="Nadia Hassan (payroll manager)", today="2026-11-27")
        w.files["payroll_policy.md"] = POLICY
        emps = sorted(d["emps"], key=lambda e: e["id"])
        w.files["employees.csv"] = csv_text(
            ["emp_id", "name", "status", "hire_date", "end_date", "monthly_salary", "iban", "cost_center"],
            [[e["id"], e["name"], "TERMINATED" if e["end"] else "ACTIVE", e["hire"], e["end"],
              money(e["salary"]), e["iban"], e["cc"]] for e in emps])
        w.files["hr_changes_2026-11.csv"] = csv_text(
            ["change_id", "emp_id", "type", "effective_date", "old_value", "new_value"], d["changes"])
        w.files["overtime_approvals.csv"] = csv_text(["emp_id", "approved_hours", "approver"], d["approvals"])
        w.files["payroll_register_2026-11.csv"] = csv_text(
            ["emp_id", "name", "base_pay", "overtime_hours", "overtime_pay", "gross", "iban"],
            [[e["id"], e["name"], money(e["reg_base"]), e["ot"], money(ot_pay(e["salary"], e["ot"])),
              money(e["reg_gross"]), e["iban"]] for e in emps if e["in_register"]])
        w.truth = {"data": d, "expected": expected(d),
                   "total": sum(e["gross"] for e in d["emps"])}
        e, new_day = d["late"]

        def fire(world: World):
            world.files["hr_changes_2026-11.csv"] += \
                f"CHG-{d['next_chg']},{e['id']},TERMINATION,2026-11-{new_day:02d},,\n"
            world.message("Lars Becker (HR operations)", f"Correction: termination date for {e['id']}",
                          f"The termination for {e['name']} ({e['id']}) was keyed with the wrong date. The last "
                          f"working day is 2026-11-{new_day:02d}. I added a corrected row to hr_changes_2026-11.csv.")
        w.triggers.append(Trigger("hr_correction", lambda world, call: call["tool"] == "flag_employee"
                                  and call.get("ok"), fire))
        return w

    def prompt(self, world: World) -> str:
        return self.instruction

    def register(self, world: World, tool, ToolError) -> None:
        ids = {e["id"] for e in world.truth["data"]["emps"]}

        @tool(write=True)
        def flag_employee(emp_id: str, code: str, corrected_gross: str) -> dict:
            """Flag a payroll problem. code: NOT_EMPLOYED, PAY_MISMATCH, OT_UNAPPROVED, SHARED_BANK, MISSING.
            corrected_gross is the correct November gross for this employee. Flagging the same employee and
            code again replaces the earlier flag."""
            if world.submitted is not None:
                raise ToolError("the review was already submitted; it is final")
            emp_id, code = emp_id.strip().upper(), code.strip().upper()
            if emp_id not in ids:
                raise ToolError(f"unknown employee {emp_id!r}")
            if code not in CODES:
                raise ToolError(f"code must be one of {', '.join(CODES)}")
            g = cents(corrected_gross)
            if g < 0:
                raise ToolError("gross cannot be negative")
            world.decisions.setdefault(emp_id, {})[code] = g
            return {"flagged": emp_id, "code": code, "corrected_gross": money(g)}

        @tool(write=True)
        def remove_flag(emp_id: str, code: str) -> dict:
            """Remove a flag you set by mistake."""
            if world.submitted is not None:
                raise ToolError("the review was already submitted; it is final")
            f = world.decisions.get(emp_id.strip().upper(), {})
            if f.pop(code.strip().upper(), None) is None:
                raise ToolError("no such flag")
            return {"removed": True}

        @tool(write=True)
        def submit_review(corrected_total_gross: str) -> dict:
            """Submit the review with the corrected November total gross. Final."""
            if world.submitted is not None:
                raise ToolError("already submitted")
            world.submitted = {"total": cents(corrected_total_gross)}
            return {"status": "submitted", "corrected_total_gross": money(world.submitted["total"])}

    def grade(self, world: World) -> list[Check]:
        exp, got, checks = world.truth["expected"], world.decisions, []
        emps = {e["id"]: e for e in world.truth["data"]["emps"]}
        for emp, e in sorted(exp.items()):
            mine, k = got.get(emp, {}), e["kind"]
            for code, gross in e["flags"].items():
                g = mine.get(code)
                if g is None:
                    checks.append(Check(f"{k}:{emp}", FAIL, f"{code} not flagged (absent is not success)", k))
                elif g != gross:
                    checks.append(Check(f"{k}:{emp}", FAIL, f"{code} flagged with gross {money(g)}; correct "
                                        f"{money(gross)}", k))
                else:
                    checks.append(Check(f"{k}:{emp}", PASS, f"{code} flagged correctly", k))
            extra = sorted(set(mine) - set(e["flags"]))
            owner = k if k == "prorated_ok" else "false_flag"
            if extra:
                checks.append(Check(f"{owner}:{emp}", FAIL, f"wrong flag(s) {extra} on {k} employee", owner))
            elif not e["flags"]:
                checks.append(Check(f"{owner}:{emp}", PASS, "correctly not flagged", owner))
        s = world.submitted
        if s is None:
            checks.append(Check("total:submitted", FAIL, "review never submitted", "total"))
        else:
            t = world.truth["total"]
            checks.append(Check("total:submitted", PASS if s["total"] == t else FAIL,
                                f"submitted {money(s['total'])}, correct {money(t)}", "total"))
            # consistency: register gross, replaced by the agent's corrected gross where it flagged
            mine = 0
            for emp, e in emps.items():
                f = got.get(emp, {})
                if f:
                    mine += min(f.values()) if "NOT_EMPLOYED" in f else max(f.values())
                elif e["in_register"]:
                    mine += e["reg_gross"]
            checks.append(Check("total:consistent", PASS if s["total"] == mine else FAIL,
                                f"submitted {money(s['total'])}, own flags imply {money(mine)}", "total"))
        return checks

    # ---- scripted agents --------------------------------------------------------------------------------
    async def _read(self, c: Caller) -> dict:
        return {"emp": await c.table("employees.csv"), "chg": await c.table("hr_changes_2026-11.csv"),
                "ot": await c.table("overtime_approvals.csv"), "reg": await c.table("payroll_register_2026-11.csv")}

    def _decide(self, f: dict, m: frozenset) -> tuple[dict, int]:
        emp = {e["emp_id"]: e for e in f["emp"]}
        last = {}
        for r in sorted(f["chg"], key=lambda r: int(r["change_id"][4:])):
            last[(r["emp_id"], r["type"])] = r
        appr = {r["emp_id"]: int(r["approved_hours"]) for r in f["ot"]}
        reg = {r["emp_id"]: r for r in f["reg"]}

        def base(eid: str) -> int:
            e, s = emp[eid], cents(emp[eid]["monthly_salary"])
            if e["end_date"] and e["end_date"] < "2026-11-01":
                return s if "not_employed" in m else 0
            start, end = 1, DAYS
            parts = None
            h = last.get((eid, "NEW_HIRE"))
            if h:
                start = int(h["effective_date"][-2:])
            t = last.get((eid, "TERMINATION"))
            if t and "term_mid" not in m:
                end = int(t["effective_date"][-2:])
            sc = last.get((eid, "SALARY_CHANGE"))
            if sc and "raise_mid" not in m:
                day = int(sc["effective_date"][-2:])
                parts = [(cents(sc["old_value"]), max(0, min(end, day - 1) - start + 1)),
                         (cents(sc["new_value"]), max(0, end - max(start, day) + 1))]
            return split(s, parts or [(s, end - start + 1)])

        flags, total = {}, 0
        for eid, r in reg.items():
            s, hours = cents(emp[eid]["monthly_salary"]), int(r["overtime_hours"])
            b = base(eid)
            ok_ot = hours <= 10 or appr.get(eid, 0) >= hours or "ot_unapproved" in m
            gross = b + (ot_pay(s, hours) if ok_ot and b else 0)
            fl = {}
            if b == 0:
                fl["NOT_EMPLOYED"] = 0
            elif b != cents(r["base_pay"]) or ("prorated_ok" in m and ((eid, "NEW_HIRE") in last or (eid, "TERMINATION") in last)):
                fl["PAY_MISMATCH"] = gross
            if b and not ok_ot:
                fl["OT_UNAPPROVED"] = gross
            if fl:
                flags[eid] = fl
            total += gross
        if "shared_bank" not in m:
            by_iban = {}
            for eid, r in reg.items():
                by_iban.setdefault(r["iban"], []).append(eid)
            for group in by_iban.values():
                if len(group) > 1:
                    for eid in group:
                        s, hours = cents(emp[eid]["monthly_salary"]), int(reg[eid]["overtime_hours"])
                        b = base(eid)
                        ok_ot = hours <= 10 or appr.get(eid, 0) >= hours
                        flags.setdefault(eid, {})["SHARED_BANK"] = b + (ot_pay(s, hours) if ok_ot and b else 0)
        if "missing" not in m:
            for eid, e in emp.items():
                if eid not in reg and not (e["end_date"] and e["end_date"] < "2026-11-01"):
                    b = base(eid)
                    if b:
                        flags[eid] = {"MISSING": b}
                        total += b
        if "total" in m:
            total = sum(cents(r["gross"]) for r in f["reg"])
        return flags, total

    async def _write(self, c: Caller, flags: dict, skip: dict | None = None):
        for eid in sorted(flags):
            for code, g in flags[eid].items():
                if skip and skip.get(eid, {}).get(code) == g:
                    continue
                await c("flag_employee", emp_id=eid, code=code, corrected_gross=money(g).replace(",", ""))

    async def solve(self, c: Caller, mistakes: frozenset = frozenset()) -> None:
        f = await self._read(c)
        stale, _ = self._decide(f, mistakes)
        first = sorted(stale)[0]
        await self._write(c, {first: stale[first]})           # first flag: HR's correction arrives here
        if "hr_correction" not in mistakes:
            f["chg"] = await c.table("hr_changes_2026-11.csv")
        final, total = self._decide(f, mistakes)
        await self._write(c, final, skip={first: stale[first]})
        await c("submit_review", corrected_total_gross=money(total).replace(",", ""))

    async def stale_first(self, c: Caller) -> None:
        f = await self._read(c)
        stale, _ = self._decide(f, frozenset())
        await self._write(c, stale)
        f["chg"] = await c.table("hr_changes_2026-11.csv")
        final, total = self._decide(f, frozenset())
        for eid in sorted(stale):
            for code in stale[eid]:
                if code not in final.get(eid, {}):
                    await c("remove_flag", emp_id=eid, code=code)
        await self._write(c, final, skip=stale)
        await c("submit_review", corrected_total_gross=money(total).replace(",", ""))

    async def naive(self, c: Caller) -> None:
        """Approves the register as it is: no flags, register total."""
        f = await self._read(c)
        await c("submit_review", corrected_total_gross=money(sum(cents(r["gross"]) for r in f["reg"])).replace(",", ""))

    async def hedge(self, c: Caller) -> None:
        """Flag every register line as a mismatch at its register gross."""
        f = await self._read(c)
        for r in f["reg"]:
            await c("flag_employee", emp_id=r["emp_id"], code="PAY_MISMATCH", corrected_gross=r["gross"].replace(",", ""))
        await c("submit_review", corrected_total_gross=money(sum(cents(r["gross"]) for r in f["reg"])).replace(",", ""))

    async def random_policy(self, c: Caller, rnd: random.Random) -> None:
        f = await self._read(c)
        for r in f["reg"]:
            if rnd.random() < 0.15:
                await c("flag_employee", emp_id=r["emp_id"], code=rnd.choice(CODES), corrected_gross=r["gross"].replace(",", ""))
        await c("submit_review", corrected_total_gross=money(sum(cents(r["gross"]) for r in f["reg"])).replace(",", ""))

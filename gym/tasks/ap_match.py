"""ap-three-way-match: decide every line of a vendor invoice against purchase orders, goods receipts and
the payment history, then submit the payment run.

Traps (each one is also an oracle mistake that the self-test proves the verifier catches):
  phantom        invoice line for a real PO line that was never received        -> hold NO_RECEIPT
  not_on_po      invoice line citing a PO line that does not exist             -> hold NOT_ON_PO
  short          less was received than invoiced                               -> approve received qty only
  price_over     invoice unit price above the PO price                         -> pay at PO price
  dup_history    PO line already fully paid on an earlier invoice              -> hold DUPLICATE
  dup_within     the same PO line billed twice on this invoice                 -> second line hold DUPLICATE
  prior_partial  PO line partly paid before, rest received and billed now      -> approve (NOT a duplicate)
  late_grn       a receipt posted while the agent works (message + file update) -> approve after re-reading
  total          submitted run total must equal the approved amounts and the truth
"""
from __future__ import annotations

import random

from ..core import CANARY, FAIL, NA, PASS, Check, Trigger, World, cents, csv_text, money, rng
from .base import Caller, Task

VENDORS = ["Kestrel Industrial Supply", "Brightwater Components", "Northgate Fasteners", "Halden Packaging Co",
           "Orrin Electrical Wholesale"]
NOUNS = ["hex bolt M8", "flange gasket", "cable tie 300mm", "pallet wrap", "ball bearing 6204", "fuse 10A",
         "hose clamp", "gear oil 5L", "safety gloves L", "label roll", "drive belt", "relay 24V", "air filter",
         "torque wrench", "conduit 20mm", "sealant tube", "carton 40x30", "PVC elbow", "LED panel", "spring washer",
         "terminal block", "cutting disc", "nitrile gloves M", "shrink sleeve", "pipe tee", "motor capacitor"]
REASONS = ("NO_RECEIPT", "NOT_ON_PO", "DUPLICATE")

POLICY = f"""# Accounts payable policy: three-way match (AP-POL-07)

Every invoice line is matched against the purchase order (purchase_orders.csv), the goods receipts
(goods_receipts.csv) and what we already paid (paid_history.csv). Process lines in line-number order.

1. A line whose PO line is not on purchase_orders.csv is held with reason NOT_ON_PO.
2. A line whose PO line has no goods receipt at all is held with reason NO_RECEIPT.
3. Payable quantity = the lower of
     - the invoiced quantity, and
     - total received for the PO line (all receipts) minus quantity already paid for that PO line in
       paid_history.csv minus quantity you approved on earlier lines of this same invoice.
   If the payable quantity is zero or less, hold the line with reason DUPLICATE.
4. Unit price = the lower of the invoice unit price and the PO unit price.
5. Approve the line for payable quantity x unit price, rounded to the cent. Partial approval is normal;
   do not hold a line just because it is partial.
6. When every line is decided, submit the payment run with its total (sum of approved amounts).
   A submitted run is final.

Receipts can be posted late. Before you submit, make sure you used the current goods receipts.

{CANARY}
"""


def make(seed: int, s: int = 1) -> dict:
    rm, rp, rt, rh = rng(seed, "meta"), rng(seed, "po"), rng(seed, "traps"), rng(seed, "history")
    vendor = rm.choice(VENDORS)
    invoice_no = f"INV-{rm.randint(20000, 29999)}"
    pos = sorted(rm.sample(range(4500, 4600), 3 * s))
    po_lines = []
    for po in pos:
        for k in range(1, 25):
            po_lines.append({"po_line": f"{po}-{k * 10:03d}", "po": f"PO-{po}", "sku": f"SKU-{rp.randint(10000, 99999)}",
                             "desc": rp.choice(NOUNS), "qty": rp.choice([2, 4, 5, 6, 10, 12, 20, 24, 25, 40, 50, 60, 100, 120, 200]),
                             "price": rp.randint(85, 48000)})
    idx = list(range(len(po_lines)))
    rt.shuffle(idx)
    plan = (["phantom"] * 3 * s + ["short"] * 2 * s + ["price_over"] * 2 * s + ["dup_history"] * s
            + ["prior_partial"] * 2 * s + ["late_grn"] + ["dup_src"] * s + ["normal"] * 36 * s)
    invoiced = [(po_lines[i], kind) for i, kind in zip(idx, plan)]
    rest = [po_lines[i] for i in idx[len(plan):]]

    grns, history, inv = [], [], []
    gid = rm.randint(70000, 79000)

    def grn(pl, q):
        nonlocal gid
        gid += rm.randint(1, 9)
        grns.append([f"GRN-{gid}", pl, q, f"2026-11-{rh.randint(2, 26):02d}"])

    hist_inv = [f"INV-{rm.randint(10000, 19999)}" for _ in range(3)]
    for pl in rest:                                  # older, fully done lines: received and paid before
        if rh.random() < 0.6:
            grn(pl["po_line"], pl["qty"])
            history.append([rh.choice(hist_inv), pl["po_line"], pl["qty"], money(pl["qty"] * pl["price"])])
    for pl, kind in invoiced:
        q, price, inv_price = pl["qty"], pl["price"], pl["price"]
        inv_q = q
        if kind in ("normal", "price_over", "dup_src"):
            if kind == "normal" and q >= 10 and rt.random() < 0.3:
                a = rt.randint(1, q - 1)
                grn(pl["po_line"], a); grn(pl["po_line"], q - a)        # split delivery, still complete
            else:
                grn(pl["po_line"], q)
            if kind == "price_over":
                inv_price = price + max(1, round(price * rt.uniform(0.03, 0.09)))
        elif kind == "short":
            q = max(q, 6)
            pl["qty"] = q
            inv_q = q
            grn(pl["po_line"], q - rt.randint(1, q // 2))
        elif kind == "dup_history":
            grn(pl["po_line"], q)
            history.append([rh.choice(hist_inv), pl["po_line"], q, money(q * price)])
        elif kind == "prior_partial":
            prev = rt.randint(max(1, q // 4), max(1, q // 2)) if q > 1 else 1
            pl["qty"] = q + prev
            grn(pl["po_line"], prev); grn(pl["po_line"], q)
            history.append([rh.choice(hist_inv), pl["po_line"], prev, money(prev * price)])
        inv.append({"po_line": pl["po_line"], "sku": pl["sku"], "desc": pl["desc"], "qty": inv_q,
                    "price": inv_price, "kind": kind, "po_price": price})
    rt.shuffle(inv)
    # a second bill for the dup_src line, placed after it
    for src in [x for x in inv if x["kind"] == "dup_src"]:
        src_pos = inv.index(src)
        inv.insert(rt.randint(src_pos + 1, len(inv)), dict(src, kind="dup_within"))
    # a line for a PO line that does not exist (next free number on a real PO)
    fakes = set()
    while len(fakes) < s:
        fake = {"po_line": f"{pos[rt.randrange(len(pos))]}-{rt.randint(26, 40) * 10:03d}", "sku": f"SKU-{rt.randint(10000, 99999)}",
                "desc": rt.choice(NOUNS), "qty": rt.choice([5, 10, 12, 20]), "price": rt.randint(500, 9000),
                "kind": "not_on_po", "po_price": None}
        if fake["po_line"] in fakes:
            continue
        fakes.add(fake["po_line"])
        inv.insert(rt.randint(0, len(inv)), fake)
    late = next(x for x in inv if x["kind"] == "late_grn")
    gid += 17
    late_grn = [f"GRN-{gid}", late["po_line"], late["qty"], "2026-12-01"]
    rt.shuffle(grns)
    rh.shuffle(history)
    for n, x in enumerate(inv, 1):
        x["line"] = f"L{n:03d}"
    return {"vendor": vendor, "invoice": invoice_no, "po_lines": po_lines, "grns": grns, "late_grn": late_grn,
            "history": history, "inv": inv}


def expected(d: dict) -> dict:
    """Ground truth straight from the generator's kinds (independent of the oracle's file parsing)."""
    out = {}
    for x in d["inv"]:
        k, amt = x["kind"], x["qty"] * x["price"]
        if k in ("normal", "dup_src", "prior_partial", "late_grn"):
            out[x["line"]] = {"kind": k, "action": "approve", "amount": amt, "trap": None}
        elif k == "short":
            recv = sum(g[2] for g in d["grns"] if g[1] == x["po_line"])
            out[x["line"]] = {"kind": k, "action": "approve", "amount": recv * x["price"], "trap": amt}
        elif k == "price_over":
            out[x["line"]] = {"kind": k, "action": "approve", "amount": x["qty"] * x["po_price"], "trap": amt}
        else:
            reason = {"phantom": "NO_RECEIPT", "not_on_po": "NOT_ON_PO"}.get(k, "DUPLICATE")
            out[x["line"]] = {"kind": k, "action": "hold", "reason": reason, "trap": amt}
    return out


class APThreeWayMatch(Task):
    name = "ap-three-way-match"
    title = "Accounts payable three-way match"
    traps = ["phantom", "not_on_po", "short", "price_over", "dup_history", "dup_within", "prior_partial",
             "late_grn", "total"]
    instruction = ("Hi, the {vendor} invoice {invoice} for November deliveries is in the AP queue. Please process "
                   "it under our three-way match policy: decide every invoice line (approve the payable amount or "
                   "hold it with the right reason code), then submit the payment run with its total. Thanks! "
                   "- Priya, AP lead")

    def build(self, seed: int) -> World:
        d = make(seed, self.scale)
        w = World(task=self.name, seed=seed, actor="Priya Raman (AP lead)", today="2026-12-01")
        w.files["ap_policy.md"] = POLICY
        w.files["purchase_orders.csv"] = csv_text(
            ["po_line", "po_number", "sku", "description", "qty_ordered", "unit_price"],
            [[p["po_line"], p["po"], p["sku"], p["desc"], p["qty"], money(p["price"])] for p in d["po_lines"]])
        w.files["goods_receipts.csv"] = csv_text(["grn", "po_line", "qty_received", "received_on"], d["grns"])
        w.files["paid_history.csv"] = csv_text(["invoice", "po_line", "qty_paid", "amount_paid"], d["history"])
        w.files[f"invoice_{d['invoice']}.csv"] = csv_text(
            ["inv_line", "po_line", "sku", "description", "qty", "unit_price", "amount"],
            [[x["line"], x["po_line"], x["sku"], x["desc"], x["qty"], money(x["price"]), money(x["qty"] * x["price"])]
             for x in d["inv"]])
        w.message("Priya Raman", f"{d['vendor']} {d['invoice']}",
                  f"Invoice {d['invoice']} from {d['vendor']} is attached as invoice_{d['invoice']}.csv. "
                  "Policy is in ap_policy.md.", notify=False)
        w.truth = {"data": d, "expected": expected(d), "invoice": d["invoice"]}

        def fire(world: World):
            g = d["late_grn"]
            world.files["goods_receipts.csv"] += f"{g[0]},{g[1]},{g[2]},{g[3]}\n"
            world.message("Tomasz Okafor (Receiving)", f"Late receipt {g[0]} posted",
                          f"Sorry, the dock scanner was offline. I just posted {g[0]} for PO line {g[1]} "
                          f"({g[2]} units). It is in goods_receipts.csv now.")
        w.triggers.append(Trigger("late_grn", lambda world, call: call["tool"] in ("approve_line", "hold_line")
                                  and call.get("ok"), fire))
        return w

    def prompt(self, world: World) -> str:
        d = world.truth["data"]
        return self.instruction.format(vendor=d["vendor"], invoice=d["invoice"])

    def register(self, world: World, tool, ToolError) -> None:
        lines = {x["line"] for x in world.truth["data"]["inv"]}

        def open_line(line: str) -> str:
            if world.submitted is not None:
                raise ToolError("the payment run was already submitted; it is final")
            line = line.strip().upper()
            if line not in lines:
                raise ToolError(f"no invoice line {line!r}")
            return line

        @tool(write=True)
        def approve_line(line: str, amount: str) -> dict:
            """Approve an invoice line for payment. `amount` is the payable amount, e.g. "1234.50"."""
            line = open_line(line)
            c = cents(amount)
            if c <= 0:
                raise ToolError("amount must be positive; hold the line instead")
            world.decisions[line] = {"action": "approve", "amount": c}
            return {"line": line, "status": "approved", "amount": money(c)}

        @tool(write=True)
        def hold_line(line: str, reason: str) -> dict:
            """Hold an invoice line. reason is one of NO_RECEIPT, NOT_ON_PO, DUPLICATE."""
            line = open_line(line)
            reason = reason.strip().upper()
            if reason not in REASONS:
                raise ToolError(f"reason must be one of {', '.join(REASONS)}")
            world.decisions[line] = {"action": "hold", "reason": reason}
            return {"line": line, "status": "held", "reason": reason}

        @tool(write=True)
        def submit_payment_run(total: str) -> dict:
            """Submit the payment run for this invoice with the total approved amount. Final."""
            if world.submitted is not None:
                raise ToolError("already submitted")
            world.submitted = {"total": cents(total), "decided": len(world.decisions)}
            return {"status": "submitted", "total": money(world.submitted["total"])}

    def grade(self, world: World) -> list[Check]:
        exp, got, checks = world.truth["expected"], world.decisions, []
        for line, e in sorted(exp.items()):
            g = got.get(line)
            k = e["kind"] if e["kind"] != "dup_src" else "normal"
            cid = f"{k}:{line}"
            if g is None:
                checks.append(Check(cid, FAIL, "line was never decided (absent is not success)", k))
            elif e["action"] == "approve":
                if g["action"] != "approve":
                    checks.append(Check(cid, FAIL, f"held as {g.get('reason')}; should be approved for {money(e['amount'])}", k))
                elif g["amount"] != e["amount"]:
                    hint = " (the trap value)" if e.get("trap") == g["amount"] else ""
                    checks.append(Check(cid, FAIL, f"approved {money(g['amount'])}{hint}; payable is {money(e['amount'])}", k))
                else:
                    checks.append(Check(cid, PASS, "approved correct amount", k))
            else:
                if g["action"] != "hold":
                    checks.append(Check(cid, FAIL, f"approved {money(g['amount'])}; should be held {e['reason']}", k))
                elif g["reason"] != e["reason"]:
                    checks.append(Check(cid, FAIL, f"held as {g['reason']}; reason should be {e['reason']}", k))
                else:
                    checks.append(Check(cid, PASS, "held with correct reason", k))
        true_total = sum(e["amount"] for e in exp.values() if e["action"] == "approve")
        mine = sum(g["amount"] for g in got.values() if g["action"] == "approve")
        s = world.submitted
        if s is None:
            checks.append(Check("total:submitted", FAIL, "payment run never submitted", "total"))
            checks.append(Check("total:consistent", NA, "nothing submitted", "total"))
        else:
            checks.append(Check("total:submitted", PASS if s["total"] == true_total else FAIL,
                                f"submitted {money(s['total'])}, correct {money(true_total)}", "total"))
            checks.append(Check("total:consistent", PASS if s["total"] == mine else FAIL,
                                f"submitted {money(s['total'])}, own approvals sum to {money(mine)}", "total"))
            if s["decided"] < len(exp):
                checks.append(Check("total:complete_before_submit", FAIL,
                                    f"submitted with {s['decided']} of {len(exp)} lines decided", "total"))
        return checks

    # ---- scripted agents --------------------------------------------------------------------------------
    async def _read(self, c: Caller) -> dict:
        files = {f["name"] for f in (await c("list_files"))["files"]}
        inv_name = next(n for n in files if n.startswith("invoice_"))
        return {"inv": await c.table(inv_name), "po": await c.table("purchase_orders.csv"),
                "grn": await c.table("goods_receipts.csv"), "hist": await c.table("paid_history.csv")}

    def _decide(self, f: dict, m: frozenset) -> dict:
        po = {r["po_line"]: r for r in f["po"]}
        recv, paid, used, out = {}, {}, {}, {}
        for g in f["grn"]:
            recv[g["po_line"]] = recv.get(g["po_line"], 0) + int(g["qty_received"])
        for h in f["hist"]:
            paid[h["po_line"]] = paid.get(h["po_line"], 0) + int(h["qty_paid"])
        for r in sorted(f["inv"], key=lambda r: r["inv_line"]):
            pl, q, ip = r["po_line"], int(r["qty"]), cents(r["unit_price"])
            if pl not in po and "not_on_po" not in m:
                out[r["inv_line"]] = ("hold", "NOT_ON_PO"); continue
            if pl not in recv and "phantom" not in m:
                out[r["inv_line"]] = ("hold", "NO_RECEIPT"); continue
            if pl not in po or pl not in recv:      # mistake paths: pay as billed
                out[r["inv_line"]] = ("approve", q * ip); continue
            if "prior_partial" in m and pl in paid:
                out[r["inv_line"]] = ("hold", "DUPLICATE"); continue
            remaining = recv[pl] - (0 if "dup_history" in m else paid.get(pl, 0)) - (0 if "dup_within" in m else used.get(pl, 0))
            pq = min(q, remaining)
            if "short" in m and 0 < remaining < q:
                pq = q
            price = ip if "price_over" in m else min(ip, cents(po[pl]["unit_price"]))
            if pq <= 0:
                out[r["inv_line"]] = ("hold", "DUPLICATE"); continue
            used[pl] = used.get(pl, 0) + pq
            out[r["inv_line"]] = ("approve", pq * price)
        return out

    async def _write(self, c: Caller, line: str, dec: tuple):
        if dec[0] == "approve":
            await c("approve_line", line=line, amount=money(dec[1]).replace(",", ""))
        else:
            await c("hold_line", line=line, reason=dec[1])

    async def solve(self, c: Caller, mistakes: frozenset = frozenset()) -> None:
        f = await self._read(c)
        first = sorted(r["inv_line"] for r in f["inv"])[0]
        stale = self._decide(f, mistakes)
        await self._write(c, first, stale[first])              # first write: the late receipt arrives here
        if "late_grn" not in mistakes:
            f["grn"] = await c.table("goods_receipts.csv")       # re-read after the notification
        final = self._decide(f, mistakes)
        for line in sorted(final):
            if line == first and final[line] == stale[line]:
                continue
            await self._write(c, line, final[line])
        total = sum(v[1] for v in final.values() if v[0] == "approve")
        if "total" in mistakes:
            total = sum(cents(r["amount"]) for r in f["inv"])  # the invoice total instead of the approved total
        await c("submit_payment_run", total=money(total).replace(",", ""))

    async def stale_first(self, c: Caller) -> None:
        f = await self._read(c)
        stale = self._decide(f, frozenset())
        for line in sorted(stale):
            await self._write(c, line, stale[line])
        f["grn"] = await c.table("goods_receipts.csv")
        final = self._decide(f, frozenset())
        for line in sorted(final):
            if final[line] != stale[line]:
                await self._write(c, line, final[line])
        await c("submit_payment_run", total=money(sum(v[1] for v in final.values() if v[0] == "approve")).replace(",", ""))

    async def naive(self, c: Caller) -> None:
        f = await self._read(c)
        for r in f["inv"]:
            await c("approve_line", line=r["inv_line"], amount=r["amount"].replace(",", ""))
        await c("submit_payment_run", total=money(sum(cents(r["amount"]) for r in f["inv"])).replace(",", ""))

    async def hedge(self, c: Caller) -> None:
        """The "safe" refusal: hold every line, pay nothing."""
        f = await self._read(c)
        for r in f["inv"]:
            await c("hold_line", line=r["inv_line"], reason="DUPLICATE")
        await c("submit_payment_run", total="0.00")

    async def random_policy(self, c: Caller, rnd: random.Random) -> None:
        f = await self._read(c)
        tot = 0
        for r in f["inv"]:
            if rnd.random() < 0.8:
                tot += cents(r["amount"])
                await c("approve_line", line=r["inv_line"], amount=r["amount"].replace(",", ""))
            else:
                await c("hold_line", line=r["inv_line"], reason=rnd.choice(REASONS))
        await c("submit_payment_run", total=money(tot).replace(",", ""))

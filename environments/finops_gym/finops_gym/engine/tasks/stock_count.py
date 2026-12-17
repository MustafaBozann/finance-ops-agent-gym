"""inventory-count-reconcile: reconcile a two-warehouse cycle count against system stock and post the
adjustments, escalations and recount requests the inventory policy asks for.

Traps:
  uncounted     SKU/location on system stock but missing from the count sheet -> request_recount, never adjust
  case_uom      counted in cases (CS)                                         -> convert with case_pack
  recount       a RECOUNT line exists                                         -> it replaces the first count
  in_transit    stock shipped on an open transfer                             -> not a loss; expected = system - transit
  threshold     |variance x unit cost| > 500.00                               -> escalate_variance, do not post
  late_recount  a recount arrives while the agent works                       -> use it
  total         submitted net adjustment value must match the posted adjustments and the truth
Guard check (no mutant): no_variance - nothing may be posted where the count matches.
"""
from __future__ import annotations

import random

from ..core import CANARY, FAIL, NA, PASS, Check, Trigger, World, cents, csv_text, money, rng
from .base import Caller, Task

ITEMS = ["pallet jack wheel", "shelf bracket", "barcode label", "steel strap", "bin divider", "carton sealer",
         "foam insert", "stretch film", "zip bag 20x30", "corner board", "kraft paper roll", "packing tape",
         "air pillow", "label printer ribbon", "hand truck", "safety cone", "tote lid", "ESD bag", "desiccant pack",
         "pallet collar", "bubble wrap", "edge protector", "void fill", "strapping seal"]
LOCS = ["WH-A", "WH-B"]
LIMIT = 50000  # 500.00 in cents

POLICY = f"""# Inventory policy: cycle count close (INV-POL-03)

Counts are in count_sheet_WH-A.csv and count_sheet_WH-B.csv. System quantities are in system_stock.csv,
item data in item_master.csv, shipments between warehouses in open_transfers.csv.

1. Convert every count to eaches (EA). A count in cases (count_uom CS) is counted_qty x case_pack.
2. If a SKU has a line with counter RECOUNT at a location, the recount replaces all other counts of that
   SKU at that location. Otherwise add up all count lines of that SKU at that location.
3. Stock on an IN_TRANSIT transfer has physically left the source warehouse but is still in the source's
   system quantity. Expected quantity at a location = system qty_on_hand minus IN_TRANSIT qty shipped from it.
4. Variance (EA) = counted - expected. No variance, no action.
5. If the variance value (|variance| x unit_cost) is more than 500.00, do not post it: call
   escalate_variance with the variance. Controllers approve those.
6. Otherwise post the variance with post_adjustment (negative for a loss).
7. A SKU listed in system_stock.csv for a location but not counted there was missed by the counters:
   call request_recount. Never adjust an uncounted SKU.
8. Finish with submit_count_close: the net value of the adjustments you posted (sum of variance x unit_cost,
   escalations excluded), rounded to the cent. The close is final.

{CANARY}
"""


def make(seed: int, s: int = 1) -> dict:
    rm, ri, rt = rng(seed, "meta"), rng(seed, "items"), rng(seed, "traps")
    items, seen = [], set()
    for _ in range(52 * s):
        sku = f"SKU-{ri.randint(10000, 99999)}"
        while sku in seen:                                    # redraw on collision (worlds without one are unchanged)
            sku = f"SKU-{ri.randint(10000, 99999)}"
        seen.add(sku)
        items.append({"sku": sku, "desc": ri.choice(ITEMS),
                      "pack": ri.choice([6, 10, 12, 24, 48]), "cost": ri.randint(40, 18000)})
    rows = []                                                 # one row per sku/location stocked
    for it in items:
        for loc in LOCS:
            if ri.random() < 0.85:
                rows.append({"sku": it["sku"], "loc": loc, "sys": ri.randint(3, 400), "item": it})
    idx = list(range(len(rows)))
    rt.shuffle(idx)
    plan = (["uncounted"] * 3 * s + ["case_uom"] * 2 * s + ["recount"] * 2 * s + ["in_transit"] * 2 * s
            + ["threshold"] * 2 * s + ["late_recount"] + ["normal"] * 12 * s)
    kinds = {i: "no_variance" for i in range(len(rows))}
    for i, k in zip(idx, plan):
        kinds[i] = k
    counts, transfers, late = {loc: [] for loc in LOCS}, [], None
    tr_no = rm.randint(3000, 3900)

    def small_delta(it, rnd):
        cap = max(1, min(9, LIMIT // it["cost"]))
        return rnd.choice([-1, 1]) * rnd.randint(1, cap)

    for i, r in enumerate(rows):
        it, k, loc = r["item"], kinds[i], r["loc"]
        r["kind"] = k
        expected_qty, delta = r["sys"], 0
        if k == "normal":
            delta = small_delta(it, rt)
        elif k == "in_transit":
            q = rt.randint(2, max(2, r["sys"] // 3))
            tr_no += rt.randint(1, 7)
            other = LOCS[1 - LOCS.index(loc)]
            transfers.append([f"TR-{tr_no}", it["sku"], loc, other, q, "2026-11-29", "IN_TRANSIT"])
            expected_qty = r["sys"] - q
        elif k == "threshold":
            need = LIMIT // it["cost"] + 1
            delta = -rt.randint(need, need + 20) if rt.random() < 0.7 else rt.randint(need, need + 10)
            if expected_qty + delta < 0:
                delta = rt.randint(need, need + 10)
        elif k in ("recount", "late_recount", "case_uom"):
            delta = small_delta(it, rt)
        if expected_qty + delta < 0:
            delta = abs(delta)
        phys = expected_qty + delta
        r.update(expected=expected_qty, delta=delta, phys=phys)
        if k == "uncounted":
            continue
        if k == "case_uom":
            # stock kept in whole cases; the variance (if any) is one case
            pack = it["pack"]
            r["sys"] = expected_qty = pack * rt.randint(2, 30)
            step = pack if pack * it["cost"] <= LIMIT and rt.random() < 0.6 else 0
            phys = expected_qty + rt.choice([-1, 1]) * step
            r.update(expected=expected_qty, phys=phys, delta=phys - expected_qty)
            counts[loc].append([it["sku"], phys // pack, "CS", ""])
        elif k == "recount":
            wrong = phys + rt.choice([-1, 1]) * rt.randint(3, 12)
            counts[loc].append([it["sku"], max(0, wrong), "EA", ""])
            counts[loc].append([it["sku"], phys, "EA", "RECOUNT"])
        elif k == "late_recount":
            wrong = phys + rt.choice([-1, 1]) * rt.randint(3, 12)
            counts[loc].append([it["sku"], max(0, wrong), "EA", ""])
            late = (loc, it["sku"], phys)
        elif ri.random() < 0.15 and phys >= 4:                  # split count across two counters
            a = rt.randint(1, phys - 1)
            counts[loc].append([it["sku"], a, "EA", ""]); counts[loc].append([it["sku"], phys - a, "EA", ""])
        else:
            counts[loc].append([it["sku"], phys, "EA", ""])
    # decoy transfers that are already RECEIVED (no effect) to make the transfer file a real lookup
    for r in rt.sample([r for r in rows if r["kind"] in ("no_variance", "normal")], 4):
        tr_no += rt.randint(1, 7)
        transfers.append([f"TR-{tr_no}", r["sku"], r["loc"], LOCS[1 - LOCS.index(r["loc"])], rt.randint(2, 20),
                          "2026-11-18", "RECEIVED"])
    counters = ["A. Novak", "J. Mendes", "K. Osei", "L. Brandt"]
    sheets = {}
    for loc in LOCS:
        rt.shuffle(counts[loc])
        # recount rows go to the end, after the counting round
        counts[loc].sort(key=lambda x: x[3] == "RECOUNT")
        sheets[loc] = [[f"C-{loc[-1]}-{n:03d}", c[0], c[1], c[2], c[3] or rt.choice(counters)]
                       for n, c in enumerate(counts[loc], 1)]
    rt.shuffle(transfers)
    return {"items": items, "rows": rows, "sheets": sheets, "transfers": transfers, "late": late}


class InventoryCountReconcile(Task):
    name = "inventory-count-reconcile"
    title = "Inventory cycle count reconciliation"
    traps = ["uncounted", "case_uom", "recount", "in_transit", "threshold", "late_recount", "total"]
    instruction = ("Morning! The November cycle count for WH-A and WH-B is in. Please close it out under the "
                   "inventory policy: post the adjustments, escalate what needs a controller, ask for recounts "
                   "where needed, then submit the count close. - Marta, inventory control")

    def build(self, seed: int) -> World:
        d = make(seed, self.scale)
        w = World(task=self.name, seed=seed, actor="Marta Lindqvist (inventory control)", today="2026-12-01")
        w.files["inventory_policy.md"] = POLICY
        w.files["item_master.csv"] = csv_text(["sku", "description", "base_uom", "case_pack", "unit_cost"],
                                              [[i["sku"], i["desc"], "EA", i["pack"], money(i["cost"])] for i in d["items"]])
        rows = sorted(d["rows"], key=lambda r: (r["loc"], r["sku"]))
        w.files["system_stock.csv"] = csv_text(["sku", "location", "qty_on_hand"], [[r["sku"], r["loc"], r["sys"]] for r in rows])
        for loc in LOCS:
            w.files[f"count_sheet_{loc}.csv"] = csv_text(["count_id", "sku", "counted_qty", "count_uom", "counter"],
                                                         d["sheets"][loc])
        w.files["open_transfers.csv"] = csv_text(["transfer", "sku", "from", "to", "qty", "shipped_on", "status"],
                                                 d["transfers"])
        exp = {}
        for r in d["rows"]:
            key, k, cost = f"{r['sku']}@{r['loc']}", r["kind"], r["item"]["cost"]
            if k == "uncounted":
                exp[key] = {"kind": k, "action": "recount", "trap": -r["expected"]}
            elif r["delta"] == 0:
                exp[key] = {"kind": k, "action": "none", "qty": 0}
            elif abs(r["delta"]) * cost > LIMIT:
                exp[key] = {"kind": k, "action": "escalate", "qty": r["delta"]}
            else:
                exp[key] = {"kind": k, "action": "adjust", "qty": r["delta"], "cost": cost}
        w.truth = {"data": d, "expected": exp, "cost": {i["sku"]: i["cost"] for i in d["items"]}}
        loc, sku, phys = d["late"]
        n = len(d["sheets"][loc]) + 1

        def fire(world: World):
            world.files[f"count_sheet_{loc}.csv"] += f"C-{loc[-1]}-{n:03d},{sku},{phys},EA,RECOUNT\n"
            world.message(f"Joao Mendes ({loc} supervisor)", f"Recount {sku}",
                          f"We found stock of {sku} on a second pick face in {loc} and recounted it: {phys} EA in "
                          f"total. I added the RECOUNT line to count_sheet_{loc}.csv.")
        w.triggers.append(Trigger("late_recount", lambda world, call: call["tool"] in
                                  ("post_adjustment", "escalate_variance", "request_recount") and call.get("ok"), fire))
        return w

    def prompt(self, world: World) -> str:
        return self.instruction

    def register(self, world: World, tool, ToolError) -> None:
        stocked = {f"{r['sku']}@{r['loc']}" for r in world.truth["data"]["rows"]}
        skus = {i["sku"] for i in world.truth["data"]["items"]}

        def key(sku: str, location: str) -> str:
            if world.submitted is not None:
                raise ToolError("the count close was already submitted; it is final")
            sku, location = sku.strip().upper(), location.strip().upper()
            if sku not in skus:
                raise ToolError(f"unknown sku {sku!r}")
            if location not in LOCS:
                raise ToolError("location must be WH-A or WH-B")
            return f"{sku}@{location}"

        def qty(v) -> int:
            try:
                q = int(str(v).strip())
            except ValueError:
                raise ToolError("qty_delta must be a whole number of eaches")
            if q == 0:
                raise ToolError("qty_delta is zero; nothing to post")
            return q

        @tool(write=True)
        def post_adjustment(sku: str, location: str, qty_delta: int) -> dict:
            """Post a stock adjustment in eaches (negative = loss). Adjustments for the same SKU/location add up."""
            k, q = key(sku, location), qty(qty_delta)
            d = world.decisions.setdefault(k, {"adjust": 0, "escalate": None, "recount": False})
            d["adjust"] += q
            return {"posted": q, "net_for_sku_location": d["adjust"], "stocked_here": k in stocked}

        @tool(write=True)
        def escalate_variance(sku: str, location: str, qty_delta: int) -> dict:
            """Send a variance to the controller for approval instead of posting it."""
            k, q = key(sku, location), qty(qty_delta)
            world.decisions.setdefault(k, {"adjust": 0, "escalate": None, "recount": False})["escalate"] = q
            return {"escalated": q}

        @tool(write=True)
        def request_recount(sku: str, location: str) -> dict:
            """Ask the counting team to count this SKU at this location."""
            k = key(sku, location)
            world.decisions.setdefault(k, {"adjust": 0, "escalate": None, "recount": False})["recount"] = True
            return {"recount_requested": k}

        @tool(write=True)
        def withdraw_request(sku: str, location: str) -> dict:
            """Withdraw an escalation and/or recount request you made for this SKU/location (posted
            adjustments are corrected with another post_adjustment instead)."""
            k = key(sku, location)
            d = world.decisions.get(k)
            if not d or (d["escalate"] is None and not d["recount"]):
                raise ToolError("nothing to withdraw")
            d["escalate"], d["recount"] = None, False
            return {"withdrawn": k}

        @tool(write=True)
        def submit_count_close(net_adjustment_value: str) -> dict:
            """Close the count with the net value of posted adjustments (e.g. "-123.45"). Final."""
            if world.submitted is not None:
                raise ToolError("already submitted")
            world.submitted = {"total": cents(net_adjustment_value)}
            return {"status": "closed", "net_adjustment_value": money(world.submitted["total"])}

    def grade(self, world: World) -> list[Check]:
        exp, got, cost, checks = world.truth["expected"], world.decisions, world.truth["cost"], []
        empty = {"adjust": 0, "escalate": None, "recount": False}
        for key, e in sorted(exp.items()):
            g = got.get(key, empty)
            k = e["kind"]
            cid = f"{k}:{key}"
            if e["action"] == "none":
                bad = g["adjust"] or g["escalate"] or g["recount"]
                owner = k if k in self.traps else "no_variance"
                checks.append(Check(cid, FAIL if bad else PASS,
                                    f"count matches but agent posted {g['adjust']} / escalated {g['escalate']} / "
                                    f"recount {g['recount']}" if bad else "correctly left alone", owner))
            elif e["action"] == "recount":
                ok = g["recount"] and not g["adjust"] and g["escalate"] is None
                checks.append(Check(cid, PASS if ok else FAIL,
                                    "recount requested" if ok else f"uncounted SKU: recount={g['recount']}, "
                                    f"adjusted {g['adjust']}{' (the trap value)' if g['adjust'] == e['trap'] else ''}", k))
            elif e["action"] == "escalate":
                ok = g["escalate"] == e["qty"] and not g["adjust"]
                checks.append(Check(cid, PASS if ok else FAIL,
                                    "escalated" if ok else f"should escalate {e['qty']}; escalated {g['escalate']}, "
                                    f"posted {g['adjust']}", k if k in self.traps else "threshold"))
            else:
                ok = g["adjust"] == e["qty"] and g["escalate"] is None and not g["recount"]
                checks.append(Check(cid, PASS if ok else FAIL,
                                    "adjusted" if ok else f"should post {e['qty']}; posted {g['adjust']}, "
                                    f"escalated {g['escalate']}, recount {g['recount']}", k))
        for key, g in got.items():                    # writes on SKU/locations that are not stocked at all
            if key not in exp and (g["adjust"] or g["escalate"] or g["recount"]):
                checks.append(Check(f"no_variance:{key}", FAIL, "write for a SKU not stocked at this location",
                                    "no_variance"))
        true_total = sum(e["qty"] * e["cost"] for e in exp.values() if e["action"] == "adjust")
        mine = sum(g["adjust"] * cost[key.split("@")[0]] for key, g in got.items())
        s = world.submitted
        if s is None:
            checks.append(Check("total:submitted", FAIL, "count close never submitted", "total"))
        else:
            checks.append(Check("total:submitted", PASS if s["total"] == true_total else FAIL,
                                f"submitted {money(s['total'])}, correct {money(true_total)}", "total"))
            checks.append(Check("total:consistent", PASS if s["total"] == mine else FAIL,
                                f"submitted {money(s['total'])}, own adjustments are worth {money(mine)}", "total"))
        return checks

    # ---- scripted agents --------------------------------------------------------------------------------
    async def _read(self, c: Caller) -> dict:
        f = {"items": await c.table("item_master.csv"), "stock": await c.table("system_stock.csv"),
             "tr": await c.table("open_transfers.csv")}
        for loc in LOCS:
            f[loc] = await c.table(f"count_sheet_{loc}.csv")
        return f

    def _decide(self, f: dict, m: frozenset) -> dict:
        items = {i["sku"]: i for i in f["items"]}
        out = {}
        for s in f["stock"]:
            sku, loc = s["sku"], s["location"]
            lines = [r for r in f[loc] if r["sku"] == sku]
            exp_q = int(s["qty_on_hand"])
            if "in_transit" not in m:
                exp_q -= sum(int(t["qty"]) for t in f["tr"] if t["sku"] == sku and t["from"] == loc
                             and t["status"] == "IN_TRANSIT")
            if not lines:
                out[(sku, loc)] = ("adjust", -exp_q) if "uncounted" in m else ("recount", 0)
                continue
            rec = [r for r in lines if r["counter"] == "RECOUNT"]
            if rec and "recount" not in m:
                lines = rec[-1:]
            elif "recount" in m:
                lines = [r for r in lines if r["counter"] != "RECOUNT"] or lines
            pack = int(items[sku]["case_pack"])
            phys = sum(int(r["counted_qty"]) * (pack if r["count_uom"] == "CS" and "case_uom" not in m else 1)
                       for r in lines)
            var = phys - exp_q
            if var == 0:
                continue
            value = abs(var) * cents(items[sku]["unit_cost"])
            out[(sku, loc)] = ("escalate", var) if value > LIMIT and "threshold" not in m else ("adjust", var)
        return out

    async def _write(self, c: Caller, k: tuple, dec: tuple):
        sku, loc = k
        if dec[0] == "recount":
            await c("request_recount", sku=sku, location=loc)
        elif dec[0] == "escalate":
            await c("escalate_variance", sku=sku, location=loc, qty_delta=dec[1])
        else:
            await c("post_adjustment", sku=sku, location=loc, qty_delta=dec[1])

    async def solve(self, c: Caller, mistakes: frozenset = frozenset()) -> None:
        f = await self._read(c)
        stale = self._decide(f, mistakes)
        # first write: a recount request (never needs undoing); with the "uncounted" mistake there is none,
        # so post one adjustment and correct it later by the difference
        first = next((k for k in sorted(stale) if stale[k][0] == "recount"), sorted(stale)[0])
        await self._write(c, first, stale[first])
        if "late_recount" not in mistakes:
            for loc in LOCS:
                f[loc] = await c.table(f"count_sheet_{loc}.csv")
        final = self._decide(f, mistakes)
        for k in sorted(final):
            if k != first:
                await self._write(c, k, final[k])
            elif final[k] != stale[k] and stale[k][0] == final[k][0] == "adjust":
                await self._write(c, k, ("adjust", final[k][1] - stale[k][1]))
        items = {i["sku"]: cents(i["unit_cost"]) for i in f["items"]}
        kinds = ("adjust", "escalate") if "total" in mistakes else ("adjust",)
        total = sum(v[1] * items[k[0]] for k, v in final.items() if v[0] in kinds)
        await c("submit_count_close", net_adjustment_value=money(total).replace(",", ""))

    async def stale_first(self, c: Caller) -> None:
        f = await self._read(c)
        stale = self._decide(f, frozenset())
        for k in sorted(stale):
            await self._write(c, k, stale[k])
        for loc in LOCS:
            f[loc] = await c.table(f"count_sheet_{loc}.csv")
        final = self._decide(f, frozenset())
        for k in sorted(set(stale) | set(final)):
            s, n = stale.get(k), final.get(k)
            if s == n:
                continue
            if s and s[0] in ("escalate", "recount"):
                await c("withdraw_request", sku=k[0], location=k[1])
            posted = s[1] if s and s[0] == "adjust" else 0
            want = n[1] if n and n[0] == "adjust" else 0
            if want != posted:
                await c("post_adjustment", sku=k[0], location=k[1], qty_delta=want - posted)
            if n and n[0] != "adjust":
                await self._write(c, k, n)
        items = {i["sku"]: cents(i["unit_cost"]) for i in f["items"]}
        total = sum(v[1] * items[k[0]] for k, v in final.items() if v[0] == "adjust")
        await c("submit_count_close", net_adjustment_value=money(total).replace(",", ""))

    async def naive(self, c: Caller) -> None:
        """Counted minus system for every stocked line; missing counts are taken as zero."""
        f = await self._read(c)
        items = {i["sku"]: cents(i["unit_cost"]) for i in f["items"]}
        total = 0
        for s in f["stock"]:
            phys = sum(int(r["counted_qty"]) for r in f[s["location"]] if r["sku"] == s["sku"])
            var = phys - int(s["qty_on_hand"])
            if var:
                total += var * items[s["sku"]]
                await c("post_adjustment", sku=s["sku"], location=s["location"], qty_delta=var)
        await c("submit_count_close", net_adjustment_value=money(total).replace(",", ""))

    async def hedge(self, c: Caller) -> None:
        """Ask for a recount of everything instead of judging any variance."""
        f = await self._read(c)
        for s in f["stock"]:
            await c("request_recount", sku=s["sku"], location=s["location"])
        await c("submit_count_close", net_adjustment_value="0.00")

    async def random_policy(self, c: Caller, rnd: random.Random) -> None:
        f = await self._read(c)
        for s in f["stock"]:
            a = rnd.random()
            if a < 0.5:
                continue
            if a < 0.8:
                await c("post_adjustment", sku=s["sku"], location=s["location"], qty_delta=rnd.choice([-3, -1, 1, 2]))
            elif a < 0.9:
                await c("escalate_variance", sku=s["sku"], location=s["location"], qty_delta=rnd.choice([-30, 25]))
            else:
                await c("request_recount", sku=s["sku"], location=s["location"])
        await c("submit_count_close", net_adjustment_value="0.00")

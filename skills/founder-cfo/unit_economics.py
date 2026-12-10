#!/usr/bin/env python3
"""Unit economics for founder-cfo. Standard library only, no network.

Takes one JSON file describing the business and prints the numbers a CFO would
check before a single dollar is spent: what one unit earns, the real margin at
the volume you plan, how many units a day you need to break even, what year 1
looks like month by month, and how long it takes to earn the startup money back.

    python3 unit_economics.py founder/numbers.json
    python3 unit_economics.py founder/numbers.json --out founder/cfo.md
    python3 unit_economics.py founder/numbers.json --json
    python3 unit_economics.py founder/numbers.json --price 7.00 --volume 0.8

The input (see example.json in this folder):

    business          name, for the report
    unit              what you sell one of: "cup", "order", "client-month"
    price             price per unit, before tax
    variable          [{label, cost}]  cost of ONE unit: ingredients, packaging,
                      shipping, card fees, a per-unit commission
    fixed_monthly     [{label, cost}]  costs you pay every month whatever you sell:
                      rent, salaries, software, insurance
    startup           [{label, cost}]  one-off spend before you open
    days_per_month    selling days in a month (default 30)
    capacity_per_day  the most units a day you can physically sell (optional)
    plan_per_day      the volume you plan for once you are up and running
    ramp_per_day      12 numbers: units a day in each month of year 1
                      (optional; default = plan_per_day every month)

Every number in the report comes from that file. Nothing is looked up or
guessed. If a field is missing the tool says so instead of filling it in.

--price and --volume run a what-if without editing the file: --price replaces
the price, --volume scales every volume (0.8 = 20 percent fewer sales).

Brazil mode (optional; see example.br.json). In Brazil the shelf price already
contains the taxes, and card fees and channel commissions are a percentage of the
price, so they move when the price moves. Three optional fields handle that:

    currency          "BRL" prints R$ 1.234,56 (default "USD", or "BRL" when
                      "brasil" is present)
    percent_of_price  [{label, pct}]  costs charged as a percent of the price:
                      card MDR, anticipation, marketplace commission, royalties.
                      pct is in percent (4.5 = 4.5%)
    brasil            the tax on the sale, as a percent of the price:
                      {"regime": "simples", "anexo": "I".."V", "rbt12": optional}
                        effective Simples rate from the LC 123/2006 tables
                        (LC 155/2016). rbt12 defaults to 12 months at the plan
                        volume, so the bracket matches the business at cruise.
                      {"regime": "manual", "aliquota_pct": 13.33, "label": "..."}
                        any other regime (Lucro Presumido, Lucro Real): the total
                        rate on revenue your accountant gives you.

--margem-alvo 15 prints the price that leaves 15 percent net margin at the plan
volume, grossing up by division: price = (unit costs + fixed per unit) /
(1 - percent costs - target). Adding percentages on top of the cost is wrong.
"""

import argparse
import json
import math
import sys


class NumbersError(Exception):
    pass


CURRENCY = {"cur": "USD"}

# Simples Nacional, LC 123/2006 Anexos I-V as amended by LC 155/2016:
# (RBT12 ceiling, nominal rate, amount to deduct)
SIMPLES = {
    "I": [(180000, .04, 0), (360000, .073, 5940), (720000, .095, 13860),
          (1800000, .107, 22500), (3600000, .143, 87300), (4800000, .19, 378000)],
    "II": [(180000, .045, 0), (360000, .078, 5940), (720000, .10, 13860),
           (1800000, .112, 22500), (3600000, .147, 85500), (4800000, .30, 720000)],
    "III": [(180000, .06, 0), (360000, .112, 9360), (720000, .135, 17640),
            (1800000, .16, 35640), (3600000, .21, 125640), (4800000, .33, 648000)],
    "IV": [(180000, .045, 0), (360000, .09, 8100), (720000, .102, 12420),
           (1800000, .14, 39780), (3600000, .22, 183780), (4800000, .33, 828000)],
    "V": [(180000, .155, 0), (360000, .18, 4500), (720000, .195, 9900),
          (1800000, .205, 17100), (3600000, .23, 62100), (4800000, .305, 540000)],
}
SIMPLES_CEILING = 4800000


def simples_rate(anexo, rbt12):
    """Effective Simples rate: (RBT12 x nominal - deduction) / RBT12."""
    table = SIMPLES.get(str(anexo).upper().replace("ANEXO", "").strip())
    if table is None:
        raise NumbersError("brasil.anexo must be one of I, II, III, IV, V (got %r)" % anexo)
    rbt12 = float(rbt12)
    if rbt12 <= 0:
        return table[0][1]
    for ceiling, nominal, deduct in table:
        if rbt12 <= ceiling:
            return (rbt12 * nominal - deduct) / rbt12
    ceiling, nominal, deduct = table[-1]
    return (rbt12 * nominal - deduct) / rbt12


def _fmt(v, decimals):
    s = ("{:,.%df}" % decimals).format(abs(v))
    if CURRENCY["cur"] == "BRL":
        s = s.replace(",", "_").replace(".", ",").replace("_", ".")
        return "R$ " + s
    return "$" + s


def _money(v):
    return ("-" if v < 0 else "") + _fmt(v, 2)


def _whole(v):
    v = round(v)
    return ("-" if v < 0 else "") + _fmt(v, 0)


def _num(v):
    s = "{:,.0f}".format(v)
    if CURRENCY["cur"] == "BRL":
        s = s.replace(",", ".")
    return s


def _sum(items, field):
    total = 0.0
    for i, it in enumerate(items or []):
        if not isinstance(it, dict) or "cost" not in it:
            raise NumbersError("%s[%d] needs a 'cost'" % (field, i))
        try:
            total += float(it["cost"])
        except (TypeError, ValueError):
            raise NumbersError("%s[%d].cost is not a number: %r" % (field, i, it["cost"]))
    return total


def percent_items(spec, price, annual_revenue):
    """Costs charged as a share of the price, as [(label, fraction)]."""
    out = []
    for i, it in enumerate(spec.get("percent_of_price") or []):
        if not isinstance(it, dict) or "pct" not in it:
            raise NumbersError("percent_of_price[%d] needs a 'pct'" % i)
        try:
            out.append((it.get("label", "percent cost"), float(it["pct"]) / 100.0))
        except (TypeError, ValueError):
            raise NumbersError("percent_of_price[%d].pct is not a number: %r" % (i, it["pct"]))
    br = spec.get("brasil")
    note = None
    if br:
        regime = str(br.get("regime", "")).lower()
        if regime == "simples":
            given = br.get("rbt12")
            rbt12 = float(given) if given else annual_revenue
            rate = simples_rate(br.get("anexo", ""), rbt12)
            out.append(("Simples Nacional, Anexo %s (aliquota efetiva %.2f%%)" % (
                str(br.get("anexo")).upper(), rate * 100), rate))
            note = {"regime": "simples", "anexo": str(br.get("anexo")).upper(), "rbt12": rbt12,
                    "rbt12_from_plan": not given, "rate": rate}
        elif regime in ("manual", "presumido", "real", "lucro presumido", "lucro real"):
            if "aliquota_pct" not in br:
                raise NumbersError("brasil.aliquota_pct is missing (the total tax on revenue, in percent)")
            rate = float(br["aliquota_pct"]) / 100.0
            out.append((br.get("label", "Tributos sobre a venda (%s)" % regime), rate))
            note = {"regime": regime, "rate": rate}
        else:
            raise NumbersError("brasil.regime must be 'simples' or 'manual' (got %r)" % br.get("regime"))
    return out, note


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise NumbersError("no such file: %s" % path)
    except json.JSONDecodeError as e:
        raise NumbersError("%s is not valid JSON: %s" % (path, e))


def analyse(spec, price=None, volume=1.0):
    """Return a dict of every number in the report. Pure function, easy to test."""
    CURRENCY["cur"] = str(spec.get("currency") or ("BRL" if spec.get("brasil") else "USD")).upper()
    if "price" not in spec and price is None:
        raise NumbersError("'price' is missing")
    p = float(price if price is not None else spec["price"])
    if p <= 0:
        raise NumbersError("price must be above zero")
    days = float(spec.get("days_per_month", 30))
    var = _sum(spec.get("variable"), "variable")
    fixed = _sum(spec.get("fixed_monthly"), "fixed_monthly")
    startup = _sum(spec.get("startup"), "startup")

    if "plan_per_day" not in spec and "ramp_per_day" not in spec:
        raise NumbersError("give 'plan_per_day' or 'ramp_per_day' (12 numbers)")
    plan = float(spec.get("plan_per_day", 0)) * volume
    ramp = spec.get("ramp_per_day")
    if ramp is None:
        ramp = [plan] * 12
    else:
        if len(ramp) != 12:
            raise NumbersError("'ramp_per_day' needs 12 numbers, one per month (got %d)" % len(ramp))
        ramp = [float(v) * volume for v in ramp]
    if not plan:
        plan = ramp[-1]

    annual_revenue = plan * days * 12 * p
    pct, tax = percent_items(spec, p, annual_revenue)
    pct_total = sum(f for _, f in pct)
    if pct_total >= 1:
        raise NumbersError("percent costs add up to %.0f%% of the price: nothing is left" % (pct_total * 100))
    var_fixed = var
    var = var_fixed + p * pct_total

    contribution = p - var
    contribution_pct = contribution / p
    breakeven_day = math.inf if contribution <= 0 else fixed / (contribution * days)
    plan_units_month = plan * days
    margin_at_plan = (contribution - (fixed / plan_units_month if plan_units_month else math.inf)) / p

    months = []
    cumulative = -startup
    payback_month = None
    for m, per_day in enumerate(ramp, start=1):
        units = per_day * days
        revenue = units * p
        variable_cost = units * var
        profit = revenue - variable_cost - fixed
        cumulative += profit
        if payback_month is None and cumulative >= 0:
            payback_month = m
        months.append({"month": m, "per_day": per_day, "units": units, "revenue": revenue,
                       "variable": variable_cost, "fixed": fixed, "profit": profit,
                       "cumulative": cumulative})
    year_profit = sum(m["profit"] for m in months)
    year_revenue = sum(m["revenue"] for m in months)
    # the cash you need: startup plus the deepest hole the monthly losses dig
    lowest = min([-startup] + [m["cumulative"] for m in months])
    cash_needed = -lowest

    capacity = spec.get("capacity_per_day")
    flags = []
    if contribution <= 0:
        flags.append("Each unit loses money before rent and salaries: the price is below the variable cost.")
    if capacity is not None and breakeven_day > float(capacity):
        flags.append("Break-even needs %.0f %ss a day but capacity is %s." % (breakeven_day, spec.get("unit", "unit"), capacity))
    if capacity is not None and plan > float(capacity):
        flags.append("The plan (%.0f a day) is above capacity (%s)." % (plan, capacity))
    if year_profit < 0:
        flags.append("Year 1 loses money on operations (%s)." % _whole(year_profit))
    if payback_month is None:
        flags.append("The startup spend is not earned back within year 1.")
    if tax and tax["regime"] == "simples" and tax["rbt12"] > SIMPLES_CEILING:
        flags.append("Revenue of %s a year is above the Simples Nacional ceiling (R$ 4.800.000): "
                     "the business would leave the Simples. Ask an accountant for the real regime."
                     % _whole(tax["rbt12"]))

    return {
        "business": spec.get("business", ""), "unit": spec.get("unit", "unit"),
        "price": p, "variable_per_unit": var, "contribution": contribution,
        "contribution_pct": contribution_pct, "fixed_monthly": fixed, "startup": startup,
        "plan_per_day": plan, "margin_at_plan": margin_at_plan, "breakeven_per_day": breakeven_day,
        "capacity_per_day": capacity, "year1_revenue": year_revenue, "year1_profit": year_profit,
        "year1_after_startup": year_profit - startup, "payback_month": payback_month,
        "cash_needed": cash_needed, "months": months, "flags": flags,
        "variable_items": spec.get("variable", []), "fixed_items": spec.get("fixed_monthly", []),
        "startup_items": spec.get("startup", []),
        "variable_fixed": var_fixed, "percent_items": pct, "percent_total": pct_total,
        "tax": tax, "annual_revenue_at_plan": annual_revenue, "currency": CURRENCY["cur"],
    }


def price_for_margin(spec, target):
    """The price that leaves `target` (0.15 = 15%) net margin at the plan volume.

    Gross-up by division: p = (unit costs + fixed per unit) / (1 - percent costs - target).
    Iterates because the Simples rate depends on revenue, which depends on price.
    Returns None when no price can reach the target.
    """
    p = float(spec["price"])
    for _ in range(60):
        a = analyse(spec, price=p)
        units = a["plan_per_day"] * float(spec.get("days_per_month", 30))
        if not units:
            return None
        denom = 1 - a["percent_total"] - target
        if denom <= 0:
            return None
        new = (a["variable_fixed"] + a["fixed_monthly"] / units) / denom
        if abs(new - p) < 0.0001:
            return round(new, 2)
        p = new
    return round(p, 2)


def sensitivity(spec):
    """The three what-ifs every plan should survive."""
    base = analyse(spec)
    rows = [("Base plan", base)]
    rows.append(("Price -10%", analyse(spec, price=base["price"] * 0.9)))
    rows.append(("Volume -20%", analyse(spec, volume=0.8)))
    worse = json.loads(json.dumps(spec))
    for it in worse.get("variable", []):
        it["cost"] = float(it["cost"]) * 1.15
    rows.append(("Unit costs +15%", analyse(worse)))
    if base["percent_items"]:
        more = json.loads(json.dumps(spec))
        more.setdefault("percent_of_price", []).append({"label": "what-if", "pct": 2})
        rows.append(("Percent costs +2 pts (taxes, fees)", analyse(more)))
    return rows


def report(spec, a):
    CURRENCY["cur"] = str(spec.get("currency") or ("BRL" if spec.get("brasil") else "USD")).upper()
    u = a["unit"]
    L = []
    L.append("# Unit economics: %s" % (a["business"] or "your business"))
    L.append("")
    L.append("Every number below comes from the input file. Nothing is looked up or guessed.")
    L.append("")
    L.append("## One %s" % u)
    L.append("")
    L.append("| line | per %s |" % u)
    L.append("| --- | ---: |")
    L.append("| Price | %s |" % _money(a["price"]))
    for it in a["variable_items"]:
        L.append("| %s | -%s |" % (it.get("label", "cost"), _money(float(it["cost"]))))
    for label, f in a["percent_items"]:
        L.append("| %s (%.2f%% of price) | -%s |" % (label, f * 100, _money(a["price"] * f)))
    L.append("| **Contribution** (what each %s leaves to pay the fixed costs) | **%s** (%.0f%%) |"
             % (u, _money(a["contribution"]), a["contribution_pct"] * 100))
    L.append("")
    L.append("## The margin that matters")
    L.append("")
    L.append("Fixed costs: %s a month (%s)." % (_whole(a["fixed_monthly"]), ", ".join(
        "%s %s" % (it.get("label", "cost"), _whole(float(it["cost"]))) for it in a["fixed_items"]) or "none given"))
    L.append("")
    be = a["breakeven_per_day"]
    L.append("- **Break-even: %s %ss a day.** Below that you lose money every month." % (
        "never (each unit loses money)" if math.isinf(be) else _num(math.ceil(be)), u))
    L.append("- **Profit margin at your plan** (%s a day): **%.0f%%** of every sale, after every cost." % (
        _num(a["plan_per_day"]), a["margin_at_plan"] * 100))
    if a["capacity_per_day"] is not None:
        L.append("- Capacity: %s a day." % a["capacity_per_day"])
    L.append("")
    L.append("## Year 1, month by month")
    L.append("")
    L.append("| month | %ss a day | revenue | profit | cumulative (after %s startup) |" % (u, _whole(a["startup"])))
    L.append("| ---: | ---: | ---: | ---: | ---: |")
    for m in a["months"]:
        L.append("| %d | %s | %s | %s | %s |" % (m["month"], _num(m["per_day"]), _whole(m["revenue"]),
                                             _whole(m["profit"]), _whole(m["cumulative"])))
    L.append("")
    L.append("- **Year 1 operating profit: %s** on %s of revenue." % (_whole(a["year1_profit"]), _whole(a["year1_revenue"])))
    L.append("- After the %s startup spend: %s." % (_whole(a["startup"]), _whole(a["year1_after_startup"])))
    L.append("- Startup money earned back: %s." % ("month %d" % a["payback_month"] if a["payback_month"] else "not within year 1"))
    L.append("- Cash you need before it pays for itself: **%s**." % _whole(a["cash_needed"]))
    L.append("")
    L.append("## What if")
    L.append("")
    L.append("| scenario | margin at plan | break-even a day | year 1 profit |")
    L.append("| --- | ---: | ---: | ---: |")
    for name, s in sensitivity(spec):
        be = s["breakeven_per_day"]
        L.append("| %s | %.0f%% | %s | %s |" % (name, s["margin_at_plan"] * 100,
                                              "never" if math.isinf(be) else _num(math.ceil(be)),
                                              _whole(s["year1_profit"])))
    L.append("")
    t = a["tax"]
    if t and t["regime"] == "simples":
        L.append("## Simples Nacional")
        L.append("")
        L.append("- Anexo %s, RBT12 %s%s: aliquota efetiva **%.2f%%** of the price." % (
            t["anexo"], _whole(t["rbt12"]), " (12 months at the plan volume)" if t["rbt12_from_plan"] else "",
            t["rate"] * 100))
        L.append("- In the first months the real RBT12 is lower, so the DAS is usually lower than this. "
                 "The table uses the cruise rate on purpose: it is the conservative number.")
        L.append("")
    if a["percent_items"]:
        L.append("Percent costs take **%.1f%%** of every sale before any unit cost." % (a["percent_total"] * 100))
        L.append("")
    if a["flags"]:
        L.append("## Red flags")
        L.append("")
        for f in a["flags"]:
            L.append("- %s" % f)
    else:
        L.append("No red flags in these numbers. They are only as good as the inputs: check every cost against a real quote.")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("numbers", help="the business's numbers.json")
    ap.add_argument("--out", help="write the report here (markdown)")
    ap.add_argument("--json", action="store_true", help="print the numbers as JSON")
    ap.add_argument("--price", type=float, help="what-if price")
    ap.add_argument("--volume", type=float, default=1.0, help="what-if volume multiplier")
    ap.add_argument("--margem-alvo", "--target-margin", dest="target", type=float,
                    help="print the price for this net margin at plan, in percent (15 = 15%%)")
    args = ap.parse_args(argv)
    try:
        spec = load(args.numbers)
        if args.price is not None:
            spec = dict(spec, price=args.price)
        if args.volume != 1.0:
            spec = dict(spec)
            if "plan_per_day" in spec:
                spec["plan_per_day"] = float(spec["plan_per_day"]) * args.volume
            if "ramp_per_day" in spec:
                spec["ramp_per_day"] = [float(v) * args.volume for v in spec["ramp_per_day"]]
        a = analyse(spec)
    except NumbersError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    if args.target is not None:
        CURRENCY["cur"] = str(spec.get("currency") or ("BRL" if spec.get("brasil") else "USD")).upper()
        p = price_for_margin(spec, args.target / 100.0)
        if p is None:
            print("No price reaches %.1f%% net margin: percent costs plus the target take the whole price." % args.target)
        else:
            b = analyse(spec, price=p)
            print("Price for %.1f%% net margin at %s a day: %s (now %s). Break-even at that price: %s a day." % (
                args.target, _num(b["plan_per_day"]), _money(p), _money(float(spec["price"])),
                _num(math.ceil(b["breakeven_per_day"]))))
        return 0
    if args.json:
        out = {k: v for k, v in a.items() if not k.endswith("_items")}
        out["breakeven_per_day"] = None if math.isinf(out["breakeven_per_day"]) else out["breakeven_per_day"]
        print(json.dumps(out, indent=1))
        return 0
    text = report(spec, a)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print("wrote %s" % args.out)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

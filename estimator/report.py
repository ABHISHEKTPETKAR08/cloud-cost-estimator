"""Turn an Analysis into downloadable reports: HTML (for stakeholders), Markdown, CSV, JSON."""
from __future__ import annotations

import csv
import html
import io
import json
import math

from .analysis import Analysis
from .forecast import ACCOUNT_STATUS

CATEGORY_ORDER = ["Compute", "Storage", "Database", "Networking"]
STATUS_ICON = {"good": "✓", "warning": "!", "critical": "✕", "none": "–"}
PROVIDER_SERIES = {"aws": "s1", "azure": "s2", "gcp": "s3"}        # colour follows the cloud, never its rank
PROVIDER_DASH = {"aws": "", "azure": "7 4", "gcp": "2 3"}          # secondary encoding for colour-blind readers


# ------------------------------------------------------------------------- formatting
def money(x: float | None, cents: bool = True) -> str:
    if x is None:
        return "n/a"
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.2f}" if cents else f"{sign}${abs(x):,.0f}"


def human(n: float | None) -> str:
    if n is None:
        return "never"
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= div:
            v = n / div
            return f"{v:,.1f}".rstrip("0").rstrip(".") + suffix
    return f"{n:,.0f}"


def qty(n: float) -> str:
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}"


def pct(x: float | None) -> str:
    return "–" if x is None else f"{x:.0%}"


def e(text) -> str:
    return html.escape(str(text))


# ------------------------------------------------------------------------- forecast summaries
def forecast_headline(a: Analysis) -> dict | None:
    """Plain-English numbers for the top of the report and app."""
    if not a.forecast:
        return None
    f, s = a.forecast.main, a.forecast.settings
    budget = a.usage.monthly_budget
    first_over = next((m["month"] for m in f["months"] if m["p50"] > budget), None) if budget > 0 else None
    first_risk = next((m["month"] for m in f["months"] if m["p90"] > budget), None) if budget > 0 else None
    last = f["months"][-1]
    seg = a.forecast.comparison.get("segments", [])
    ranking = a.forecast.comparison.get("ranking", [])
    return dict(
        months=s.months, prob=f["prob_within_budget"], first_over=first_over, first_risk=first_risk,
        total_mean=f["totals"]["mean"], total_p10=f["totals"]["p10"], total_p90=f["totals"]["p90"],
        last_p50=last["p50"], last_p10=last["p10"], last_p90=last["p90"],
        cheapest_overall=a.forecast.providers[ranking[0]]["name"] if ranking else None,
        segments=seg,
    )


def segments_sentence(segments: list[dict], months: int) -> str:
    if not segments:
        return ""
    if len(segments) == 1:
        return f"{segments[0]['name']} is the cheapest every month of the {months}-month forecast."
    parts = [f"{s['name']} for month{'s' if s['end'] > s['start'] else ''} "
             f"{s['start']}{'–' + str(s['end']) if s['end'] > s['start'] else ''}" for s in segments]
    return "Cheapest cloud changes over time: " + ", then ".join(parts) + "."


# ------------------------------------------------------------------------- JSON / CSV
def to_json(a: Analysis) -> str:
    return json.dumps(a.to_dict(), indent=2, default=str)


def to_csv(a: Analysis) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Category", "Item", "Usage", "Unit", "Free tier applied", "Billable",
                "Rate", "Monthly cost (USD)", "Cost without free tier (USD)", "Working"])
    for li in a.estimate.line_items:
        w.writerow([li.category, li.item, round(li.quantity, 2), li.unit, round(li.free_applied, 2),
                    round(li.billable, 2), li.rate, f"{li.cost:.2f}", f"{li.list_cost:.2f}", li.formula])
    w.writerow([])
    w.writerow(["TOTAL", "", "", "", "", "", "", f"{a.estimate.total:.2f}", f"{a.estimate.list_total:.2f}", ""])
    w.writerow(["Monthly budget", "", "", "", "", "", "", f"{a.usage.monthly_budget:.2f}", "", ""])
    return buf.getvalue()


def to_forecast_csv(a: Analysis) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Cloud", "Month", "Free-tier plan", "Cost P10 (USD)", "Cost P50 (USD)", "Cost P90 (USD)",
                "Servers (P50)", "Traffic vs today (P50)", "Chance under budget this month",
                "Chance under budget so far"])
    if a.forecast:
        for r in a.forecast.providers.values():
            for m in r["months"]:
                w.writerow([r["name"], m["month"], m["plan_label"], f"{m['p10']:.2f}", f"{m['p50']:.2f}",
                            f"{m['p90']:.2f}", m["servers_p50"], f"{m['traffic_p50']:.2f}",
                            "" if m["prob_under"] is None else f"{m['prob_under']:.2f}",
                            "" if m["prob_under_so_far"] is None else f"{m['prob_under_so_far']:.2f}"])
    return buf.getvalue()


# ------------------------------------------------------------------------- Markdown
def to_markdown(a: Analysis) -> str:
    est, u, meta = a.estimate, a.usage, a.pricing["meta"]
    terms = meta["terms"]
    plan_label = a.pricing["free_tier"]["plans"][u.free_tier_plan]["label"]
    L = [
        f"# Cloud Cost Estimate: {u.project_name}",
        "",
        f"*Generated {a.generated_on} · {meta['provider']} {meta['region']} · prices as of "
        f"{meta['pricing_snapshot']} · free tier: {plan_label}*",
        "",
        "## Summary",
        "",
        "| | |",
        "|---|---|",
        f"| **Estimated monthly cost (today)** | **{money(est.total)}** |",
        f"| Estimated annual cost at today's usage | {money(est.annual_total)} |",
        f"| Monthly budget | {money(u.monthly_budget)} |",
        f"| Budget status | {STATUS_ICON[a.status['level']]} {a.status['label']}: {a.status['message']} |",
        f"| Saved by free tier | {money(est.free_tier_savings)} / month |",
    ]
    h = forecast_headline(a)
    if h:
        s = a.forecast.settings
        L += [f"| Chance of staying within budget for {h['months']} months | **{pct(h['prob'])}** |",
              f"| Expected spend over {h['months']} months | {money(h['total_mean'], False)} "
              f"(likely {money(h['total_p10'], False)}–{money(h['total_p90'], False)}) |",
              "", "## Budget forecast", "",
              f"Assumes traffic grows {s.growth_expected:.0%}/month (range {s.growth_low:.0%} to "
              f"{s.growth_high:.0%}), with ±{s.volatility:.0%} month-to-month swings, across "
              f"{s.simulations} simulated futures. Account: {ACCOUNT_STATUS[s.account_status].lower()}.", "",
              "### Decision timeline", ""]
        for ev in a.forecast.main["events"]:
            L.append(f"- **Month {ev['month']}: {ev['title']}.** {ev['detail']}")
        if not a.forecast.main["events"]:
            L.append("- No decisions needed within the forecast horizon.")
        L += ["", "### Month by month", "", "| Month | Free-tier plan | Low (P10) | Expected (P50) | High (P90) | Servers | Chance under budget |",
              "|---:|---|---:|---:|---:|---:|---:|"]
        for m in a.forecast.main["months"]:
            L.append(f"| {m['month']} | {m['plan_label']} | {money(m['p10'])} | {money(m['p50'])} | "
                     f"{money(m['p90'])} | {m['servers_p50']} | {pct(m['prob_under'])} |")
        if len(a.forecast.providers) > 1:
            L += ["", "## Which cloud is cheapest?", "", segments_sentence(h["segments"], h["months"]), "",
                  f"| Cloud | Servers | Database | Month 1 | Month {h['months']} | {h['months']}-month expected total | Chance within budget |",
                  "|---|---|---|---:|---:|---:|---:|"]
            for k in a.forecast.comparison["ranking"]:
                r = a.forecast.providers[k]
                L.append(f"| {r['name']} | {r['usage'].compute_instance_count} x {r['usage'].compute_instance_type} | "
                         f"{r['usage'].db_instance_type} | {money(r['months'][0]['p50'])} | {money(r['months'][-1]['p50'])} | "
                         f"{money(r['totals']['mean'], False)} | {pct(r['prob_within_budget'])} |")
    L += ["", "## Cost by category (today)", "", "| Category | Monthly cost | Share |", "|---|---:|---:|"]
    cats = est.by_category()
    for c in CATEGORY_ORDER:
        v = cats.get(c, 0.0)
        L.append(f"| {c} | {money(v)} | {v / est.total:.0%} |" if est.total else f"| {c} | {money(v)} | – |")
    L += ["", "## Line-by-line breakdown", "",
          "Free-tier allowances are subtracted from usage first; only the billable remainder is priced.", "",
          "| Category | Item | Usage | Free tier | Billable | Rate | Monthly cost |",
          "|---|---|---:|---:|---:|---|---:|"]
    for li in est.line_items:
        L.append(f"| {li.category} | {li.item} | {qty(li.quantity)} {li.unit} | {qty(li.free_applied)} | "
                 f"{qty(li.billable)} | {li.rate} | {money(li.cost)} |")
    L.append(f"| **Total** | | | | | | **{money(est.total)}** |")

    L += ["", f"## On-Demand vs committed ({terms['commitment']})", "",
          "| Pricing model | Monthly | Annual | Saving vs On-Demand | Note |", "|---|---:|---:|---:|---|"]
    for t in a.commitments["totals"]:
        L.append(f"| {t['label']} | {money(t['monthly'])} | {money(t['annual'])} | "
                 f"{money(t['savings_monthly'])} ({t['savings_pct']:.0%}) | {t['note']} |")
    L += ["", "| Resource | Model | Rate/h | Monthly | Break-even (hours/month) |", "|---|---|---:|---:|---:|"]
    for r in a.commitments["rows"]:
        if not r["available"]:
            L.append(f"| {r['resource']} | {r['label']} | n/a | n/a | not offered |")
            continue
        be = "–" if r["breakeven_hours"] is None else f"{r['breakeven_hours']:,.0f} h ({r['breakeven_pct']:.0%})"
        L.append(f"| {r['resource']} | {r['label']} | ${r['hourly_rate']} | {money(r['monthly'])} | {be} |")

    s = a.serverless
    L += ["", "## Serverless vs provisioned servers", "",
          f"Workload: {u.monthly_requests:,} requests/month, {u.avg_duration_ms:g} ms average, "
          f"{u.lambda_memory_mb} MB memory.", "",
          "| Option | Monthly cost |", "|---|---:|",
          f"| Serverless ({s['label']}) | {money(s['serverless']['total'])} |",
          f"| Provisioned servers, On-Demand | {money(s['provisioned_on_demand'])} |",
          f"| Provisioned servers, 1-yr commitment | {money(s['provisioned_reserved_1yr'])} |", "",
          f"**{'Serverless' if s['cheaper'] == 'serverless' else 'Provisioned servers'}** is cheaper by "
          f"{money(s['difference'])}/month at this traffic. Break-even: about "
          f"{human(s['breakeven_requests_on_demand'])} requests/month vs On-Demand servers "
          f"({human(s['breakeven_requests_reserved'])} vs committed). Below that, serverless wins.", ""]

    L += [f"## Budget alerts (set in {terms['budgets']})", "",
          "| Alert at | Amount | Type | Would today's estimate trigger it? | Action |",
          "|---:|---:|---|---|---|"]
    for al in a.alerts:
        L.append(f"| {al['threshold_pct']}% | {money(al['amount'])} | {al['type']} | "
                 f"{'Yes' if al['would_trigger'] else 'No'} | {al['action']} |")
    L += ["", "## Recommendations", ""]
    for i, r in enumerate(a.recommendations, 1):
        sav = "" if r["monthly_saving"] is None else (
            f" *(saves ~{money(r['monthly_saving'])}/month)*" if r["monthly_saving"] >= 0
            else f" *(adds ~{money(-r['monthly_saving'])}/month)*")
        L.append(f"{i}. **[{r['priority']}] {r['title']}**{sav} - {r['detail']}")
    L += ["", "### Cost guardrails", ""] + [f"- {g}" for g in a.guardrails]
    L += ["", "## Assumptions", ""] + [f"- {n}" for n in assumptions(a)]
    return "\n".join(L) + "\n"


def assumptions(a: Analysis) -> list[str]:
    notes = list(a.pricing["meta"]["notes"]) + [
        "730 hours per month. Commitments are billed for every hour of the term.",
        "Free-tier hours apply only to On-Demand usage of eligible instance types.",
    ]
    if a.forecast:
        notes += [
            "Forecast: traffic drives file storage, data transfer and serverless requests. Servers are added "
            "when traffic outgrows the fleet (today's servers absorb +20%); databases stay as configured.",
            "Forecast band: 80% of simulated futures fall between the low (P10) and high (P90) lines.",
            "Cross-cloud matching: the cheapest size with at least the same memory; storage with the same "
            "access pattern; the same commitment term where offered.",
        ]
        for k, r in a.forecast.providers.items():
            if k != a.forecast.primary:
                notes += [f"{r['name']}: {n}" for n in a.forecast.providers[k].get("mapping_notes", [])]
    return notes


# ------------------------------------------------------------------------- HTML charts
def _category_bars(a: Analysis) -> str:
    est = a.estimate
    cats = est.by_category()
    rows = sorted(((c, cats.get(c, 0.0)) for c in CATEGORY_ORDER), key=lambda kv: -kv[1])
    top = max((v for _, v in rows), default=0) or 1
    out = ['<div class="bars" role="img" aria-label="Monthly cost by category">']
    for c, v in rows:
        share = v / est.total if est.total else 0
        out.append(
            f'<div class="bar-row" title="{e(c)}: {money(v)} ({share:.0%} of total)">'
            f'<span class="bar-label">{e(c)}</span>'
            f'<span class="bar-track"><span class="bar" style="width:{max(v / top * 100, 0.5):.1f}%"></span></span>'
            f'<span class="bar-value">{money(v)} <small>{share:.0%}</small></span></div>')
    out.append("</div>")
    return "".join(out)


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1.0
    mag = 10 ** math.floor(math.log10(v))
    for step in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if step * mag >= v:
            return step * mag
    return 10 * mag


def _nudge(ys: dict, gap: float = 15) -> dict:
    """Spread direct labels vertically so they never overlap."""
    keys = sorted(ys, key=ys.get)
    out = dict(ys)
    for i in range(1, len(keys)):
        if out[keys[i]] - out[keys[i - 1]] < gap:
            out[keys[i]] = out[keys[i - 1]] + gap
    return out


def _y_axis(parts, Y, y_max, ml, pw):
    for i in range(5):
        val = y_max * i / 4
        y = Y(val)
        parts.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{y:.1f}" y2="{y:.1f}" class="{"axis" if i == 0 else "grid"}"/>')
        parts.append(f'<text x="{ml - 8}" y="{y + 4:.1f}" class="tick" text-anchor="end">{money(val, cents=False)}</text>')


def _forecast_chart(a: Analysis) -> str:
    r = a.forecast.main
    months, budget = r["months"], a.usage.monthly_budget
    series = PROVIDER_SERIES.get(r["provider"], "s1")
    M = len(months)
    W, H, ml, mr, mt, mb = 760, 320, 64, 118, 24, 40
    pw, ph = W - ml - mr, H - mt - mb
    y_max = _nice_max(max(max(m["p90"] for m in months), budget) * 1.08)

    def X(month):
        return ml + (month - 1) / max(M - 1, 1) * pw

    def Y(v):
        return mt + ph - min(v, y_max) / y_max * ph

    p = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="Forecast monthly cost with 80% range and budget">']
    _y_axis(p, Y, y_max, ml, pw)
    step = 1 if M <= 12 else 3 if M <= 36 else 6
    for m in [1] + list(range(step, M + 1, step)):
        p.append(f'<text x="{X(m):.1f}" y="{mt + ph + 18}" class="tick" text-anchor="middle">{m}</text>')
    p.append(f'<text x="{ml + pw / 2}" y="{H - 4}" class="axis-title" text-anchor="middle">Month</text>')

    band = [f"{X(m['month']):.1f},{Y(m['p90']):.1f}" for m in months] + \
           [f"{X(m['month']):.1f},{Y(m['p10']):.1f}" for m in reversed(months)]
    p.append(f'<polygon points="{" ".join(band)}" class="band {series}"/>')
    p.append(f'<polyline points="{" ".join(f"{X(m["month"]):.1f},{Y(m["p50"]):.1f}" for m in months)}" '
             f'class="series {series}"/>')
    labels = {"p50": Y(months[-1]["p50"]), "p90": Y(months[-1]["p90"]), "p10": Y(months[-1]["p10"])}
    if budget > 0:
        yb = Y(budget)
        p.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{yb:.1f}" y2="{yb:.1f}" class="budget-line"/>')
        labels["budget"] = yb
    lab = _nudge(labels)
    text = {"p50": f"Expected {money(months[-1]['p50'], False)}", "p90": f"High {money(months[-1]['p90'], False)}",
            "p10": f"Low {money(months[-1]['p10'], False)}", "budget": f"Budget {money(budget, False)}"}
    for k, y in lab.items():
        p.append(f'<text x="{ml + pw + 8}" y="{y + 4:.1f}" class="direct">{text[k]}</text>')

    # decision markers, stacked when several land in the same month
    stack: dict[int, int] = {}
    for i, ev in enumerate(r["events"], 1):
        m = ev["month"]
        j = stack.get(m, 0)
        stack[m] = j + 1
        cx, cy = X(m), Y(months[m - 1]["p50"]) - 16 - j * 20
        p.append(f'<g class="marker"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="9"/>'
                 f'<text x="{cx:.1f}" y="{cy + 4:.1f}" text-anchor="middle">{i}</text>'
                 f'<title>Month {m}: {e(ev["title"])}. {e(ev["detail"])}</title></g>')
    # hover targets per month
    for m in months:
        x0 = X(m["month"]) - pw / max(M - 1, 1) / 2
        under = "" if m["prob_under"] is None else f"; {m['prob_under']:.0%} chance under budget"
        p.append(f'<rect x="{x0:.1f}" y="{mt}" width="{pw / max(M - 1, 1):.1f}" height="{ph}" class="hit">'
                 f'<title>Month {m["month"]}: expected {money(m["p50"])} (likely {money(m["p10"])}–{money(m["p90"])})'
                 f'{under}; {m["servers_p50"]} servers</title></rect>')
    p.append("</svg>")
    return "".join(p)


def _clouds_chart(a: Analysis) -> str:
    f = a.forecast
    keys = list(f.providers)
    M = f.settings.months
    budget = a.usage.monthly_budget
    W, H, ml, mr, mt, mb = 760, 300, 64, 150, 16, 40
    pw, ph = W - ml - mr, H - mt - mb
    y_max = _nice_max(max(max(m["p50"] for m in f.providers[k]["months"]) for k in keys) * 1.08)

    def X(month):
        return ml + (month - 1) / max(M - 1, 1) * pw

    def Y(v):
        return mt + ph - min(v, y_max) / y_max * ph

    p = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="Expected monthly cost on each cloud">']
    _y_axis(p, Y, y_max, ml, pw)
    step = 1 if M <= 12 else 3 if M <= 36 else 6
    for m in [1] + list(range(step, M + 1, step)):
        p.append(f'<text x="{X(m):.1f}" y="{mt + ph + 18}" class="tick" text-anchor="middle">{m}</text>')
    p.append(f'<text x="{ml + pw / 2}" y="{H - 4}" class="axis-title" text-anchor="middle">Month</text>')
    if budget > 0 and budget <= y_max:
        p.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{Y(budget):.1f}" y2="{Y(budget):.1f}" class="budget-line"/>')
    ends = {}
    for k in keys:
        r = f.providers[k]
        dash = f' stroke-dasharray="{PROVIDER_DASH.get(k, "")}"' if PROVIDER_DASH.get(k) else ""
        pts = " ".join(f"{X(m['month']):.1f},{Y(m['p50']):.1f}" for m in r["months"])
        p.append(f'<polyline points="{pts}" class="series {PROVIDER_SERIES.get(k, "s1")}"{dash}/>')
        ends[k] = Y(r["months"][-1]["p50"])
    for k, y in _nudge(ends).items():
        r = f.providers[k]
        p.append(f'<text x="{ml + pw + 8}" y="{y + 4:.1f}" class="direct">{e(r["name"])} '
                 f'{money(r["months"][-1]["p50"], False)}</text>')
    for i in range(M):
        x0 = X(i + 1) - pw / max(M - 1, 1) / 2
        tip = "; ".join(f"{f.providers[k]['name']} {money(f.providers[k]['months'][i]['p50'])}" for k in keys)
        p.append(f'<rect x="{x0:.1f}" y="{mt}" width="{pw / max(M - 1, 1):.1f}" height="{ph}" class="hit">'
                 f'<title>Month {i + 1}: {tip}</title></rect>')
    p.append("</svg>")
    return "".join(p)


def _serverless_chart(a: Analysis) -> str:
    s, u = a.serverless, a.usage
    curve = s["curve"]
    W, H, ml, mr, mt, mb = 760, 300, 64, 130, 16, 40
    pw, ph = W - ml - mr, H - mt - mb
    x0, x1 = math.log10(curve[0]["requests"]), math.log10(curve[-1]["requests"])
    y_max = _nice_max(max(s["provisioned_on_demand"], s["provisioned_reserved_1yr"], s["serverless"]["total"]) * 1.8)

    def X(req):
        return ml + (math.log10(req) - x0) / (x1 - x0) * pw

    def Y(cost):
        return mt + ph - min(cost, y_max * 1.05) / y_max * ph

    parts = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" '
             f'aria-label="Monthly cost against monthly requests for serverless and provisioned servers">',
             f'<defs><clipPath id="plot"><rect x="{ml}" y="{mt}" width="{pw}" height="{ph}"/></clipPath></defs>']
    _y_axis(parts, Y, y_max, ml, pw)
    for exp in range(math.ceil(x0), math.floor(x1) + 1):
        x = X(10 ** exp)
        parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{mt}" y2="{mt + ph}" class="grid"/>')
        parts.append(f'<text x="{x:.1f}" y="{mt + ph + 18}" class="tick" text-anchor="middle">{human(10 ** exp)}</text>')
    parts.append(f'<text x="{ml + pw / 2}" y="{H - 4}" class="axis-title" text-anchor="middle">'
                 'Requests per month (log scale)</text>')

    be = s["breakeven_requests_on_demand"]
    if be and curve[0]["requests"] <= be <= curve[-1]["requests"]:
        bx = X(be)
        parts.append(f'<line x1="{bx:.1f}" x2="{bx:.1f}" y1="{mt}" y2="{mt + ph}" class="marker-line"/>')
        parts.append(f'<text x="{bx - 6:.1f}" y="{mt + 12}" class="note" text-anchor="end">'
                     f'Break-even ≈ {human(be)}</text>')

    flat = [("provisioned_on_demand", "s2", "Servers, On-Demand", "On-Demand"),
            ("provisioned_reserved_1yr", "s3 dashed", "Servers, 1-yr commitment", "1-yr commit")]
    label_y = _nudge({k: Y(s[k]) for k, *_ in flat})
    for key, cls, label, short in flat:
        y = Y(s[key])
        parts.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{y:.1f}" y2="{y:.1f}" class="series {cls}">'
                     f'<title>{label}: {money(s[key])}/month at any traffic</title></line>')
        parts.append(f'<text x="{ml + pw + 8}" y="{label_y[key] + 4:.1f}" class="direct">{short} {money(s[key])}</text>')
    pts = " ".join(f"{X(p['requests']):.1f},{Y(p['serverless']):.1f}" for p in curve)
    parts.append(f'<polyline points="{pts}" class="series s1" clip-path="url(#plot)"/>')
    for p in curve[::2]:
        if p["serverless"] <= y_max:
            parts.append(f'<circle cx="{X(p["requests"]):.1f}" cy="{Y(p["serverless"]):.1f}" r="7" class="hit">'
                         f'<title>Serverless at {human(p["requests"])} requests: {money(p["serverless"])}/month</title></circle>')
    cx, cy = X(max(u.monthly_requests, curve[0]["requests"])), Y(s["serverless"]["total"])
    parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5" class="dot s1">'
                 f'<title>Your traffic: {human(u.monthly_requests)} requests → {money(s["serverless"]["total"])}/month serverless</title></circle>')
    parts.append(f'<text x="{cx - 9:.1f}" y="{cy - 8:.1f}" class="note" text-anchor="end">'
                 f'You: {human(u.monthly_requests)} req → {money(s["serverless"]["total"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


# ------------------------------------------------------------------------- HTML
CSS = """
.viz-root{color-scheme:light;--surface:#ffffff;--page:#f9f9f9;--ink:#191919;--ink2:#666666;
 --grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.10);
 --s1:#257de0;--s2:#f47230;--s3:#00b894;--good:#0aac23;--warning:#fbb315;--critical:#dc3c3d;--goodtext:#006c10}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--surface:#191919;--page:#0b0b0b;--ink:#efefef;
 --ink2:#9c9c9c;--grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);
 --s1:#338ced;--s2:#e76624;--s3:#00a888;--goodtext:#53c556}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:32px 24px 48px}
h1{font-size:28px;margin:0 0 4px}h2{font-size:19px;margin:0 0 4px}h3{font-size:15px;margin:16px 0 6px}
.sub{color:var(--ink2);margin:0 0 24px;font-size:13px}
section{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:20px 22px;margin:0 0 18px;break-inside:avoid}
section.hero{border-width:2px}
.lead{color:var(--ink2);margin:0 0 14px;font-size:14px}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:14px 16px}
section .tile{background:transparent}
.tile .k{color:var(--ink2);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.tile .v{font-size:26px;font-weight:650;margin-top:2px}.tile .d{color:var(--ink2);font-size:12px}
.status{display:flex;gap:12px;align-items:center;padding:12px 16px;border-radius:10px;border:1px solid var(--border);margin-bottom:18px;background:var(--surface)}
.badge{display:inline-flex;align-items:center;justify-content:center;width:26px;height:26px;border-radius:50%;font-weight:700;flex:none}
.good .badge{background:var(--good);color:#fff}.warning .badge{background:var(--warning);color:#0b0b0b}
.critical .badge{background:var(--critical);color:#fff}.none .badge{background:var(--axis);color:#fff}
.bars{display:grid;gap:8px}.bar-row{display:grid;grid-template-columns:110px 1fr 130px;align-items:center;gap:10px}
.bar-label{color:var(--ink2);font-size:13px}.bar-track{height:18px}
.bar{display:block;height:18px;background:var(--s1);border-radius:0 4px 4px 0}
.bar-value{font-variant-numeric:tabular-nums;font-size:14px}.bar-value small{color:var(--ink2)}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--ink2);font-weight:600;border-bottom:1px solid var(--axis);padding:7px 8px}
td{border-bottom:1px solid var(--grid);padding:7px 8px;vertical-align:top}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr.total td{font-weight:650;border-top:1px solid var(--axis);border-bottom:none}
tr.best td{font-weight:650}
.formula{display:block;color:var(--ink2);font-size:12px}
.free{color:var(--goodtext)}
.legend{display:flex;gap:18px;flex-wrap:wrap;font-size:13px;color:var(--ink2);margin:4px 0 6px}
.legend i{display:inline-block;width:18px;height:0;border-top:2px solid;vertical-align:middle;margin-right:6px}
.legend i.area{height:10px;border:none;opacity:.25}
.chart{width:100%;height:auto;display:block}
.chart .grid{stroke:var(--grid);stroke-width:1}.chart .axis{stroke:var(--axis);stroke-width:1}
.chart .tick{fill:var(--ink2);font-size:11px;font-variant-numeric:tabular-nums}
.chart .axis-title{fill:var(--ink2);font-size:12px}
.chart .series{fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.chart .s1{stroke:var(--s1)}.chart .s2{stroke:var(--s2)}.chart .s3{stroke:var(--s3)}
.chart .band{stroke:none;opacity:.18}.chart .band.s1{fill:var(--s1)}.chart .band.s2{fill:var(--s2)}.chart .band.s3{fill:var(--s3)}
.chart .budget-line{stroke:var(--ink);stroke-width:1.5;stroke-dasharray:6 4}
.chart .dashed{stroke-dasharray:6 4}.chart .dot{fill:var(--s1);stroke:var(--surface);stroke-width:2}
.chart .hit{fill:transparent}.chart .marker-line{stroke:var(--ink2);stroke-dasharray:3 3;stroke-width:1}
.chart .direct,.chart .note{fill:var(--ink);font-size:12px}
.chart .marker circle{fill:var(--surface);stroke:var(--ink);stroke-width:1.5}
.chart .marker text{fill:var(--ink);font-size:11px;font-weight:700}
.timeline{list-style:none;padding:0;margin:8px 0 0;display:grid;gap:8px}
.timeline li{display:grid;grid-template-columns:28px 84px 1fr;gap:10px;align-items:start;font-size:13.5px}
.timeline .num{display:inline-flex;width:22px;height:22px;border-radius:50%;border:1.5px solid var(--ink);align-items:center;justify-content:center;font-size:11px;font-weight:700}
.timeline .when{color:var(--ink2);font-variant-numeric:tabular-nums}
.timeline p{margin:2px 0 0;color:var(--ink2)}
.recs{list-style:none;padding:0;margin:0;display:grid;gap:10px}
.recs li{border:1px solid var(--border);border-radius:10px;padding:12px 14px}
.pri{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;
 padding:2px 8px;border-radius:99px;border:1px solid var(--axis);color:var(--ink2);margin-right:8px}
.pri.High{border-color:var(--ink);color:var(--ink)}
.save{float:right;font-variant-numeric:tabular-nums;font-weight:600}
.recs p{margin:6px 0 0;color:var(--ink2);font-size:13.5px}
ul.plain{margin:6px 0 0;padding-left:18px;color:var(--ink2);font-size:13.5px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
details summary{cursor:pointer;color:var(--ink2);font-size:13.5px;margin-top:10px}
@media (max-width:760px){.tiles{grid-template-columns:repeat(2,1fr)}.two{grid-template-columns:1fr}
 .bar-row{grid-template-columns:90px 1fr 110px}}
@media print{body{background:#fff}section,.tile{border-color:#ccc}details{display:block}details>*{display:block}}
"""


def _forecast_section(a: Analysis) -> str:
    h = forecast_headline(a)
    f, s = a.forecast.main, a.forecast.settings
    budget = a.usage.monthly_budget
    series = PROVIDER_SERIES.get(f["provider"], "s1")
    if budget <= 0:
        verdict = "Set a monthly budget to see the chance of staying within it."
    elif h["first_over"]:
        verdict = (f"On the expected path the bill passes the {money(budget, False)} budget in "
                   f"<strong>month {h['first_over']}</strong>.")
    elif h["first_risk"]:
        verdict = (f"The expected bill stays within budget, but from month {h['first_risk']} there is at least "
                   "a 1-in-10 chance of overspending.")
    else:
        verdict = f"The bill stays within the {money(budget, False)} budget in at least 9 of 10 simulated futures."
    tiles = f"""<div class="tiles">
      <div class="tile"><div class="k">Chance within budget</div><div class="v">{pct(h['prob'])}</div>
        <div class="d">every month for {h['months']} months</div></div>
      <div class="tile"><div class="k">Budget first exceeded</div>
        <div class="v">{'month ' + str(h['first_over']) if h['first_over'] else 'not expected'}</div>
        <div class="d">on the expected path</div></div>
      <div class="tile"><div class="k">Expected {h['months']}-month spend</div><div class="v">{money(h['total_mean'], False)}</div>
        <div class="d">likely {money(h['total_p10'], False)}–{money(h['total_p90'], False)}</div></div>
      <div class="tile"><div class="k">Month {h['months']} bill</div><div class="v">{money(h['last_p50'], False)}</div>
        <div class="d">likely {money(h['last_p10'], False)}–{money(h['last_p90'], False)}</div></div>
    </div>"""
    events = "".join(
        f"<li><span class='num'>{i}</span><span class='when'>Month {ev['month']}</span>"
        f"<div><strong>{e(ev['title'])}</strong><p>{e(ev['detail'])}</p></div></li>"
        for i, ev in enumerate(f["events"], 1)) or "<li><span></span><span></span><div>No decisions needed within the forecast.</div></li>"
    rows = "".join(
        f"<tr><td class='n'>{m['month']}</td><td>{e(m['plan_label'])}</td><td class='n'>{money(m['p10'])}</td>"
        f"<td class='n'>{money(m['p50'])}</td><td class='n'>{money(m['p90'])}</td><td class='n'>{m['servers_p50']}</td>"
        f"<td class='n'>{pct(m['prob_under'])}</td></tr>" for m in f["months"])
    return f"""
<section class="hero"><h2>Budget forecast: the next {s.months} months on {e(f['name'])}</h2>
<p class="lead">{verdict} Traffic is assumed to grow about {s.growth_expected:.0%} a month (anywhere from
{s.growth_low:.0%} to {s.growth_high:.0%}) with ±{s.volatility:.0%} swings, across {s.simulations} simulated futures.
{e(f['account_note'])}</p>
{tiles}
<div class="legend"><span><i style="border-color:var(--{series})"></i>Expected cost (P50)</span>
<span><i class="area" style="background:var(--{series})"></i>Likely range: 8 in 10 futures (P10–P90)</span>
<span><i style="border-color:var(--ink);border-top-style:dashed"></i>Monthly budget</span>
<span>① Decision points, listed below</span></div>
{_forecast_chart(a)}
<h3>Decision timeline</h3><ol class="timeline">{events}</ol>
<details><summary>Show month-by-month table</summary>
<table style="margin-top:8px"><thead><tr><th class="n">Month</th><th>Free-tier plan</th><th class="n">Low (P10)</th>
<th class="n">Expected (P50)</th><th class="n">High (P90)</th><th class="n">Servers</th><th class="n">Chance under budget</th></tr></thead>
<tbody>{rows}</tbody></table></details>
</section>"""


def _clouds_section(a: Analysis) -> str:
    f = a.forecast
    h = forecast_headline(a)
    M = f.settings.months
    best = f.comparison["ranking"][0]
    style = {"": "solid", "7 4": "dashed", "2 3": "dotted"}
    legend = "".join(
        f'<span><i style="border-color:var(--{PROVIDER_SERIES.get(k, "s1")});'
        f'border-top-style:{style.get(PROVIDER_DASH.get(k, ""), "solid")}"></i>{e(f.providers[k]["name"])}</span>'
        for k in f.providers)
    rows = []
    for k in f.comparison["ranking"]:
        r = f.providers[k]
        u = r["usage"]
        rows.append(
            f"<tr class='{'best' if k == best else ''}'><td>{e(r['name'])}<span class='formula'>{e(r['region'])}</span></td>"
            f"<td>{u.compute_instance_count} x {e(u.compute_instance_type)}<span class='formula'>DB: {e(u.db_instance_type)}</span></td>"
            f"<td class='n'>{money(r['months'][0]['p50'])}</td><td class='n'>{money(r['months'][-1]['p50'])}</td>"
            f"<td class='n'>{money(r['totals']['mean'], False)}</td><td class='n'>{pct(r['prob_within_budget'])}</td></tr>")
    return f"""
<section><h2>Which cloud is cheapest?</h2>
<p class="lead">The same workload, matched to equivalent services on each cloud and run through the same simulated
futures. {e(segments_sentence(h['segments'], M))} Over {M} months, <strong>{e(f.providers[best]['name'])}</strong>
is cheapest overall.</p>
<div class="legend">{legend}<span><i style="border-color:var(--ink);border-top-style:dashed"></i>Budget</span></div>
{_clouds_chart(a)}
<table style="margin-top:10px"><thead><tr><th>Cloud</th><th>Equivalent setup</th><th class="n">Month 1</th>
<th class="n">Month {M}</th><th class="n">{M}-month expected total</th><th class="n">Chance within budget</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></section>"""


def to_html(a: Analysis) -> str:
    est, u, meta = a.estimate, a.usage, a.pricing["meta"]
    terms = meta["terms"]
    plan_label = a.pricing["free_tier"]["plans"][u.free_tier_plan]["label"]
    st, s = a.status, a.serverless
    pct_text = "–" if st["pct"] is None else f"{st['pct']:.0%}"

    tiles = f"""
    <div class="tiles">
      <div class="tile"><div class="k">Estimated cost this month</div><div class="v">{money(est.total)}</div>
        <div class="d">{money(est.annual_total)} per year at today's usage</div></div>
      <div class="tile"><div class="k">Monthly budget</div><div class="v">{money(u.monthly_budget, cents=False)}</div>
        <div class="d">{pct_text} used this month</div></div>
      <div class="tile"><div class="k">Saved by free tier</div><div class="v">{money(est.free_tier_savings)}</div>
        <div class="d">vs {money(est.list_total)} list price</div></div>
      <div class="tile"><div class="k">Biggest saving found</div>
        <div class="v">{money(max([r['monthly_saving'] or 0 for r in a.recommendations] + [0]))}</div>
        <div class="d">up to, per month (see recommendations)</div></div>
    </div>
    <div class="status {st['level']}"><span class="badge" aria-hidden="true">{STATUS_ICON[st['level']]}</span>
      <div><strong>{e(st['label'])} this month.</strong> {e(st['message'])}</div></div>"""

    rows = []
    for li in est.line_items:
        free = f'<span class="free">-{qty(li.free_applied)}</span>' if li.free_applied else "0"
        rows.append(f"<tr><td>{e(li.category)}</td><td>{e(li.item)}<span class='formula'>{e(li.formula)}</span></td>"
                    f"<td class='n'>{qty(li.quantity)} <small>{e(li.unit)}</small></td><td class='n'>{free}</td>"
                    f"<td class='n'>{qty(li.billable)}</td><td class='n'>{e(li.rate)}</td>"
                    f"<td class='n'>{money(li.cost)}</td></tr>")
    rows.append(f"<tr class='total'><td colspan='6'>Total per month</td><td class='n'>{money(est.total)}</td></tr>")

    totals = "".join(
        f"<tr><td>{e(t['label'])}{'<span class=formula>' + e(t['note']) + '</span>' if t['note'] else ''}</td>"
        f"<td class='n'>{money(t['monthly'])}</td><td class='n'>{money(t['annual'])}</td>"
        f"<td class='n'>{money(t['savings_monthly'])} ({t['savings_pct']:.0%})</td></tr>"
        for t in a.commitments["totals"])
    per_res = []
    for r in a.commitments["rows"]:
        if not r["available"]:
            per_res.append(f"<tr><td>{e(r['resource'])}</td><td>{e(r['label'])}</td>"
                           "<td class='n' colspan='3'>not offered for this size</td></tr>")
            continue
        be = "–" if r["breakeven_hours"] is None else f"{r['breakeven_hours']:,.0f} h ({r['breakeven_pct']:.0%})"
        per_res.append(f"<tr><td>{e(r['resource'])}</td><td>{e(r['label'])}</td><td class='n'>${r['hourly_rate']}</td>"
                       f"<td class='n'>{money(r['monthly'])}</td><td class='n'>{be}</td></tr>")

    winner = "Serverless" if s["cheaper"] == "serverless" else "Provisioned servers"
    alerts = "".join(
        f"<tr><td class='n'>{al['threshold_pct']}%</td><td class='n'>{money(al['amount'])}</td><td>{e(al['type'])}</td>"
        f"<td>{'Yes' if al['would_trigger'] else 'No'}</td><td>{e(al['action'])}</td></tr>" for al in a.alerts)

    recs = []
    for r in a.recommendations:
        sav = ""
        if r["monthly_saving"] is not None:
            sav = (f"saves ~{money(r['monthly_saving'])}/mo" if r["monthly_saving"] >= 0
                   else f"adds ~{money(-r['monthly_saving'])}/mo")
        recs.append(f"<li><span class='save'>{sav}</span><span class='pri {e(r['priority'])}'>{e(r['priority'])}</span>"
                    f"<strong>{e(r['title'])}</strong><p>{e(r['detail'])}</p></li>")

    notes = "".join(f"<li>{e(n)}</li>" for n in assumptions(a))
    forecast_html = _forecast_section(a) if a.forecast else ""
    clouds_html = _clouds_section(a) if a.forecast and len(a.forecast.providers) > 1 else ""

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cloud cost estimate: {e(u.project_name)}</title><style>{CSS}</style></head>
<body class="viz-root"><div class="wrap">
<h1>Cloud cost estimate: {e(u.project_name)}</h1>
<p class="sub">Generated {e(a.generated_on)} · {e(meta['provider'])} {e(meta['region'])} · prices as of
 {e(meta['pricing_snapshot'])} · free tier: {e(plan_label)}</p>
{tiles}
{forecast_html}
{clouds_html}
<section><h2>Where the money goes this month</h2><p class="lead">Cost by category at today's usage, after free-tier deductions.</p>
{_category_bars(a)}</section>

<section><h2>Line-by-line breakdown</h2>
<p class="lead">Free-tier allowances are subtracted from usage first. Only the billable remainder is priced.</p>
<table><thead><tr><th>Category</th><th>Item and working</th><th class="n">Usage</th><th class="n">Free tier</th>
<th class="n">Billable</th><th class="n">Rate</th><th class="n">Monthly</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
</section>

<section><h2>On-Demand vs committed pricing ({e(terms['commitment'])})</h2>
<p class="lead">Committing for 1 or 3 years lowers the hourly rate, but you pay for every hour whether
or not the server runs. The break-even column shows how many hours a month a resource must run for the
commitment to be worth it.</p>
<div class="two"><div><table><thead><tr><th>Whole architecture</th><th class="n">Monthly</th><th class="n">Annual</th>
<th class="n">Saving</th></tr></thead><tbody>{totals}</tbody></table></div>
<div><table><thead><tr><th>Resource</th><th>Model</th><th class="n">Rate/h</th><th class="n">Monthly</th>
<th class="n">Break-even</th></tr></thead><tbody>{''.join(per_res)}</tbody></table></div></div>
</section>

<section><h2>Serverless vs provisioned servers</h2>
<p class="lead">Serverless ({e(s['label'])}) costs grow with traffic; servers cost the same at any traffic.
Workload: {u.monthly_requests:,} requests/month, {u.avg_duration_ms:g} ms each, {u.lambda_memory_mb} MB.
<strong>{winner} is cheaper by {money(s['difference'])}/month</strong> at this traffic;
serverless stays cheaper up to about {human(s['breakeven_requests_on_demand'])} requests/month.</p>
<div class="legend"><span><i style="border-color:var(--s1)"></i>Serverless</span>
<span><i style="border-color:var(--s2)"></i>Servers, On-Demand</span>
<span><i style="border-color:var(--s3);border-top-style:dashed"></i>Servers, 1-yr commitment</span></div>
{_serverless_chart(a)}
<table style="margin-top:10px"><thead><tr><th>Option</th><th class="n">Monthly cost</th><th class="n">Break-even traffic</th></tr></thead><tbody>
<tr><td>Serverless at your traffic</td><td class="n">{money(s['serverless']['total'])}</td><td class="n">–</td></tr>
<tr><td>Servers, On-Demand</td><td class="n">{money(s['provisioned_on_demand'])}</td><td class="n">{human(s['breakeven_requests_on_demand'])} req/mo</td></tr>
<tr><td>Servers, 1-yr commitment</td><td class="n">{money(s['provisioned_reserved_1yr'])}</td><td class="n">{human(s['breakeven_requests_reserved'])} req/mo</td></tr>
</tbody></table></section>

<section><h2>Budget alerts</h2>
<p class="lead">Set these alerts in {e(terms['budgets'])} so overspend is caught before the invoice arrives.</p>
<table><thead><tr><th class="n">Alert at</th><th class="n">Amount</th><th>Type</th><th>Triggered by this month's estimate?</th>
<th>Action</th></tr></thead><tbody>{alerts}</tbody></table></section>

<section><h2>Recommendations</h2><ul class="recs">{''.join(recs)}</ul>
<h2 style="margin-top:16px">Cost guardrails</h2><ul class="plain">{''.join(f'<li>{e(g)}</li>' for g in a.guardrails)}</ul>
</section>

<section><h2>Assumptions</h2><ul class="plain">{notes}</ul></section>
</div></body></html>
"""

"""Budget alerts and plain-English cost recommendations (provider-aware)."""
from __future__ import annotations

from dataclasses import replace

from .calculator import Estimate, Usage, build_estimate, tiered_cost

ALERT_THRESHOLDS = [
    # (percent of budget, alert type, who/what)
    (50, "Actual", "Informational email to the owning team."),
    (80, "Actual", "Notify the team lead and finance; review the largest line items."),
    (100, "Forecasted", "Early warning before the bill lands; pause non-essential resources."),
    (100, "Actual", "Escalate to the budget owner; approve overspend or cut usage."),
]


def budget_status(total: float, budget: float) -> dict:
    """Traffic-light status: good < 80% <= warning < 100% <= critical."""
    if budget <= 0:
        return dict(level="none", label="No budget set", pct=None,
                    message="Set a monthly budget to get alerts.")
    pct = total / budget
    if pct >= 1.0:
        level, label = "critical", "Over budget"
        message = f"Estimate is ${total - budget:,.2f} ({pct - 1:.0%}) over the ${budget:,.2f} budget."
    elif pct >= 0.8:
        level, label = "warning", "Approaching budget"
        message = f"Estimate uses {pct:.0%} of the budget; ${budget - total:,.2f} headroom left."
    else:
        level, label = "good", "Within budget"
        message = f"Estimate uses {pct:.0%} of the budget; ${budget - total:,.2f} headroom left."
    return dict(level=level, label=label, pct=pct, message=message)


def alert_plan(total: float, budget: float) -> list[dict]:
    """Recommended budget-alert thresholds and whether this estimate would trip each one."""
    if budget <= 0:
        return []
    return [dict(threshold_pct=pct, type=kind, amount=budget * pct / 100,
                 would_trigger=total >= budget * pct / 100, action=action)
            for pct, kind, action in ALERT_THRESHOLDS]


def _first_class(pricing: dict, access: str) -> tuple[str, dict] | None:
    return next(((k, c) for k, c in pricing["object_storage"]["classes"].items() if c["access"] == access), None)


def recommendations(estimate: Estimate, pricing: dict, commitments: dict, serverless: dict) -> list[dict]:
    """Rule-based recommendations, each with an estimated monthly saving (negative = extra cost)."""
    u: Usage = estimate.usage
    terms = pricing["meta"]["terms"]
    recs: list[dict] = []
    hours_per_month = pricing["meta"]["hours_per_month"]

    def add(priority, title, detail, saving=None):
        recs.append(dict(priority=priority, title=title, detail=detail, monthly_saving=saving))

    # 1. Budget
    status = budget_status(estimate.total, u.monthly_budget)
    if status["level"] == "critical":
        add("High", "Estimate exceeds the budget", status["message"] +
            " Apply the savings below or raise the budget before launch.")

    # 2. Reserved vs On-Demand, per resource
    for resource, model_field, hours in (
        ("Virtual servers", "compute_pricing_model", u.compute_hours_per_instance),
        ("Databases", "db_pricing_model", u.db_hours_per_instance),
    ):
        rows = {r["model"]: r for r in commitments["rows"] if r["resource"] == resource}
        current = getattr(u, model_field)
        ri = rows.get("reserved_1yr")
        if current == "on_demand" and ri and ri["available"] and ri["savings_monthly"] > 0.5:
            best = max((r for r in rows.values() if r["available"]), key=lambda r: r["savings_monthly"])
            add("High" if ri["savings_pct"] >= 0.25 else "Medium",
                f"Commit to your {resource.lower()} ({terms['commitment']})",
                f"They run {hours:,.0f} h/month, above the {ri['breakeven_hours']:,.0f} h break-even. "
                f"A 1-yr commitment saves ${ri['savings_monthly']:,.2f}/month ({ri['savings_pct']:.0%}); "
                f"{best['label']} saves ${best['savings_monthly']:,.2f}/month. "
                "Only commit for resources you are confident will run all year.",
                ri["savings_monthly"])
        elif current != "on_demand" and rows[current]["available"] and \
                rows["on_demand"]["monthly"] < rows[current]["monthly"]:
            extra = rows[current]["monthly"] - rows["on_demand"]["monthly"]
            add("High", f"Commitment is costing more than On-Demand for {resource.lower()}",
                f"They only run {hours:,.0f} of {hours_per_month} h/month, below the "
                f"{rows[current]['breakeven_hours']:,.0f} h break-even. "
                "Stay On-Demand, or keep the instances running to use what you paid for.", extra)

    # 3. Serverless vs provisioned
    s_total = serverless["serverless"]["total"]
    prov = serverless["provisioned_on_demand"]
    if prov > 0 and s_total < prov * 0.8:
        add("Medium", "Serverless could be cheaper at this traffic level",
            f"At {u.monthly_requests:,.0f} requests/month, {serverless['label']} costs about ${s_total:,.2f} "
            f"vs ${prov:,.2f} for always-on servers. Worth it for spiky or low traffic, if the app "
            "fits short, stateless requests.", prov - s_total)
    elif serverless["breakeven_requests_on_demand"]:
        add("Low", "Provisioned servers are the right call at this traffic",
            f"Serverless would cost ${s_total:,.2f}/month vs ${prov:,.2f}. It only becomes cheaper below "
            f"about {serverless['breakeven_requests_on_demand']:,.0f} requests/month.")

    # 4. Storage class
    current_cls = pricing["object_storage"]["classes"][u.object_storage_class]
    cooler = _first_class(pricing, "infrequent")
    if current_cls["access"] == "hot" and cooler and u.object_storage_gb >= 100:
        hot_price = current_cls["tiers"][0]["price"]
        cool_price = cooler[1]["tiers"][0]["price"]
        saving = 0.5 * u.object_storage_gb * (hot_price - cool_price)
        add("Medium", "Move cold files to a cheaper storage class",
            f"Add a lifecycle rule that moves objects untouched for 30+ days to {cooler[1]['label']}. "
            f"If half your {u.object_storage_gb:,.0f} GB is rarely read, that saves about "
            f"${saving:,.2f}/month. (Cheaper classes charge to read data back, so keep hot data where it is.)",
            saving)

    # 5. Egress
    egress = next(li for li in estimate.line_items if li.category == "Networking")
    std = pricing["networking"].get("standard_tier")
    if std and egress.cost >= 5:
        std_cost = tiered_cost(max(u.egress_gb - std["free_gb"], 0), std["tiers"])
        if egress.cost - std_cost >= 1:
            add("Medium", f"Switch to the {std['label'].lower()}",
                f"Data transfer out costs ${egress.cost:,.2f}/month on the default Premium tier. The "
                f"{std['label'].lower()} includes {std['free_gb']} GB free and costs about ${std_cost:,.2f}, "
                "trading some latency for price.", egress.cost - std_cost)
    if egress.cost >= 5:
        free_gb = terms.get("cdn_free_gb", 0)
        if free_gb:
            saving = min(egress.cost, min(u.egress_gb, free_gb) * pricing["networking"]["egress_tiers"][0]["price"])
            add("Medium" if egress.cost >= 25 else "Low", f"Serve downloads through a CDN ({terms['cdn']})",
                f"Data transfer out costs ${egress.cost:,.2f}/month. {terms['cdn']} includes "
                f"{free_gb / 1024:g} TB/month of free transfer out and caches content closer to users; "
                f"savings of up to ${saving:,.2f}/month.", saving)
        elif egress.cost >= 25:
            add("Low", f"Cache static content with {terms['cdn']}",
                f"Data transfer out costs ${egress.cost:,.2f}/month. A CDN cuts repeat downloads from your "
                "servers and speeds up pages; the saving depends on how cacheable your content is.")

    # 6. Free tier expiry
    plan = pricing["free_tier"]["plans"][u.free_tier_plan]
    if plan.get("duration_months"):
        after = build_estimate(replace(u, free_tier_plan=plan["then"]), pricing).total
        if after > estimate.total + 0.01:
            add("High" if after > u.monthly_budget > 0 else "Medium",
                f"Plan for the {plan['duration_months']}-month free tier ending",
                f"Today's ${estimate.total:,.2f}/month rises to about ${after:,.2f}/month once the "
                f"trial allowances expire. Budget for the higher figure from month {plan['duration_months'] + 1}.",
                estimate.total - after)

    # 7. Credits
    if u.credit_balance > 0 and estimate.total > 0:
        months = u.credit_balance / estimate.total
        add("Low", "Use your promotional credits wisely",
            f"A ${u.credit_balance:,.2f} credit balance covers about {months:.1f} month(s) of this bill. "
            "Sign-up credits expire, so track the balance in the billing console.")

    # 8. Reliability trade-off
    if not u.db_multi_az and u.db_instance_count > 0:
        db_lines = [li for li in estimate.line_items if li.category == "Database"]
        extra = sum(li.list_cost for li in db_lines)
        add("Low", f"Production databases: consider {terms['ha']}",
            f"A standby copy in another zone gives automatic failover. It roughly doubles database cost "
            f"(about +${extra:,.2f}/month at list price) - a reliability choice, not a saving.", -extra)

    order = {"High": 0, "Medium": 1, "Low": 2}
    recs.sort(key=lambda r: (order[r["priority"]], -(r["monthly_saving"] or 0)))
    return recs


def guardrails(pricing: dict) -> list[str]:
    t = pricing["meta"]["terms"]
    return [
        f"Create a budget in {t['budgets']} with the alert thresholds above, sent to email and a team chat channel.",
        f"Turn on {t['anomaly']} so unusual spikes are flagged within a day.",
        f"Tag every resource with project, environment and owner ({t['tags']}) so costs can be traced.",
        "Review this estimate monthly against the actual bill and update usage inputs.",
    ]

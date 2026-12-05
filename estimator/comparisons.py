"""Side-by-side comparisons: On-Demand vs Reserved, and Serverless vs Provisioned."""
from __future__ import annotations

import math
from dataclasses import replace

from .calculator import PRICING_MODELS, Usage, build_estimate, free_allowance, instance_line


def best_available_model(spec: dict, wanted: str) -> str:
    """Fall back 3-yr -> 1-yr -> On-Demand when a commitment term is not offered."""
    order = ["reserved_3yr", "reserved_1yr", "on_demand"]
    for model in order[order.index(wanted):]:
        if spec.get(model) is not None:
            return model
    return "on_demand"


# ------------------------------------------------------------------ On-Demand vs Reserved
def commitment_comparison(usage: Usage, pricing: dict) -> dict:
    """Monthly / annual cost of each pricing model for servers and databases.

    Break-even utilisation = reserved effective hourly / on-demand hourly.
    Above that share of the month, the reservation is cheaper.
    """
    hours_per_month = pricing["meta"]["hours_per_month"]
    resources = {
        "Virtual servers": dict(family="compute", instance_type=usage.compute_instance_type,
                                count=usage.compute_instance_count,
                                hours_per_instance=usage.compute_hours_per_instance),
        "Databases": dict(family="database", instance_type=usage.db_instance_type,
                          count=usage.db_instance_count,
                          hours_per_instance=usage.db_hours_per_instance, multi_az=usage.db_multi_az),
    }

    rows = []
    for resource, kwargs in resources.items():
        spec = pricing[kwargs["family"]]["instances"][kwargs["instance_type"]]
        od = instance_line(pricing, model="on_demand", plan=usage.free_tier_plan, **kwargs).cost
        for model, label in PRICING_MODELS.items():
            rate = spec.get(model)
            if rate is None:
                rows.append(dict(resource=resource, model=model, label=label, available=False,
                                 hourly_rate=None, monthly=None, annual=None, savings_monthly=None,
                                 savings_pct=None, breakeven_hours=None, breakeven_pct=None))
                continue
            monthly = instance_line(pricing, model=model, plan=usage.free_tier_plan, **kwargs).cost
            breakeven_pct = None if model == "on_demand" else rate / spec["on_demand"]
            rows.append(dict(
                resource=resource, model=model, label=label, available=True, hourly_rate=rate,
                monthly=monthly, annual=monthly * 12,
                savings_monthly=od - monthly,
                savings_pct=((od - monthly) / od) if od else 0.0,
                breakeven_pct=breakeven_pct,
                breakeven_hours=None if breakeven_pct is None else breakeven_pct * hours_per_month,
            ))

    # Whole-architecture totals. Where a term is not offered for the database,
    # fall back to the next shorter term (or On-Demand) and say so.
    db_spec = pricing["database"]["instances"][usage.db_instance_type]
    totals = []
    for model, label in PRICING_MODELS.items():
        db_model = best_available_model(db_spec, model)
        scenario = replace(usage, compute_pricing_model=model, db_pricing_model=db_model)
        est = build_estimate(scenario, pricing)
        note = "" if db_model == model else f"database stays {PRICING_MODELS[db_model]} (term not offered)"
        totals.append(dict(model=model, label=label, monthly=est.total, annual=est.total * 12, note=note))
    od_total = totals[0]["monthly"]
    for t in totals:
        t["savings_monthly"] = od_total - t["monthly"]
        t["savings_pct"] = (od_total - t["monthly"]) / od_total if od_total else 0.0
    return {"rows": rows, "totals": totals}


# ------------------------------------------------------------- Serverless vs Provisioned
def _round_up(value: float, options: list[float]) -> float:
    for opt in sorted(options):
        if opt >= value:
            return opt
    return max(options)


def functions_cost(requests: float, duration_ms: float, memory_mb: float, plan: str,
                   pricing: dict, include_api_gateway: bool = True) -> dict:
    """Serverless monthly cost (Lambda / Azure Functions / Cloud Run functions).

    Free-tier grants are deducted from requests, GB-seconds and vCPU-seconds
    before any price is applied.
    """
    fn = pricing["serverless"]["functions"]
    if fn.get("memory_options_mb"):
        memory_mb = _round_up(memory_mb, fn["memory_options_mb"])
    seconds = requests * duration_ms / 1000
    gb_seconds = seconds * memory_mb / 1024

    vcpu_seconds = 0.0
    if fn.get("vcpu_by_memory_mb"):
        table = {float(k): v for k, v in fn["vcpu_by_memory_mb"].items()}
        vcpu_seconds = seconds * table[_round_up(memory_mb, list(table))]

    billable_req = max(requests - free_allowance(pricing, plan, "functions_requests"), 0.0)
    billable_gbs = max(gb_seconds - free_allowance(pricing, plan, "functions_gb_seconds"), 0.0)
    billable_vcpu = max(vcpu_seconds - free_allowance(pricing, plan, "functions_vcpu_seconds"), 0.0)

    request_cost = billable_req / 1e6 * fn["request_price_per_million"]
    memory_cost = billable_gbs * fn["gb_second_price"]
    cpu_cost = billable_vcpu * fn.get("vcpu_second_price", 0)

    gw = pricing["serverless"].get("http_gateway", {})
    api_cost = 0.0
    if include_api_gateway and not gw.get("built_in", True):
        free_api = free_allowance(pricing, plan, "api_requests")
        api_cost = max(requests - free_api, 0.0) / 1e6 * gw["request_price_per_million"]

    return dict(service=fn["service"], gateway=gw.get("service", ""), memory_mb=memory_mb,
                requests=requests, gb_seconds=gb_seconds, vcpu_seconds=vcpu_seconds,
                billable_requests=billable_req, billable_gb_seconds=billable_gbs,
                billable_vcpu_seconds=billable_vcpu, request_cost=request_cost,
                compute_cost=memory_cost + cpu_cost, api_gateway_cost=api_cost,
                total=request_cost + memory_cost + cpu_cost + api_cost)


lambda_cost = functions_cost  # backwards-compatible name


def serverless_label(pricing: dict, include_gateway: bool) -> str:
    gw = pricing["serverless"].get("http_gateway", {})
    name = pricing["serverless"]["functions"]["service"]
    return f"{name} + {gw['service']}" if include_gateway and gw and not gw.get("built_in", True) else name


def provisioned_cost(usage: Usage, pricing: dict, model: str) -> float:
    spec = pricing["compute"]["instances"][usage.compute_instance_type]
    return instance_line(pricing, family="compute", instance_type=usage.compute_instance_type,
                         count=usage.compute_instance_count,
                         hours_per_instance=usage.compute_hours_per_instance,
                         model=best_available_model(spec, model), plan=usage.free_tier_plan).cost


def _serverless_total(usage: Usage, pricing: dict, requests: float) -> float:
    return functions_cost(requests, usage.avg_duration_ms, usage.lambda_memory_mb,
                          usage.free_tier_plan, pricing, usage.include_api_gateway)["total"]


def breakeven_requests(usage: Usage, pricing: dict, target_cost: float) -> float | None:
    """Monthly request volume at which serverless costs the same as `target_cost`.

    Serverless cost only ever rises with traffic, so a bisection search is exact enough.
    Returns None if serverless never reaches the target within 1 trillion requests.
    """
    if target_cost <= 0:
        return 0.0
    lo, hi = 0.0, 1e12
    if _serverless_total(usage, pricing, hi) < target_cost:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if _serverless_total(usage, pricing, mid) < target_cost:
            lo = mid
        else:
            hi = mid
    return hi


def serverless_comparison(usage: Usage, pricing: dict, points: int = 41) -> dict:
    serverless = functions_cost(usage.monthly_requests, usage.avg_duration_ms, usage.lambda_memory_mb,
                                usage.free_tier_plan, pricing, usage.include_api_gateway)
    prov_od = provisioned_cost(usage, pricing, "on_demand")
    prov_ri = provisioned_cost(usage, pricing, "reserved_1yr")
    be_od = breakeven_requests(usage, pricing, prov_od)
    be_ri = breakeven_requests(usage, pricing, prov_ri)

    # Cost curve across traffic levels (log-spaced) for the chart, centred on
    # whichever is larger: today's traffic or the break-even point.
    anchor = max(be_od or 0.0, float(usage.monthly_requests), 1e5)
    hi_exp = math.ceil(math.log10(anchor * 5))
    lo_exp = max(hi_exp - 5, 3)
    curve = []
    for i in range(points):
        req = 10 ** (lo_exp + (hi_exp - lo_exp) * i / (points - 1))
        curve.append(dict(requests=req,
                          serverless=_serverless_total(usage, pricing, req),
                          provisioned_on_demand=prov_od,
                          provisioned_reserved_1yr=prov_ri))

    cheaper = "serverless" if serverless["total"] < prov_od else "provisioned"
    return dict(serverless=serverless, label=serverless_label(pricing, usage.include_api_gateway),
                provisioned_on_demand=prov_od, provisioned_reserved_1yr=prov_ri,
                breakeven_requests_on_demand=be_od, breakeven_requests_reserved=be_ri,
                cheaper=cheaper, difference=abs(prov_od - serverless["total"]), curve=curve)

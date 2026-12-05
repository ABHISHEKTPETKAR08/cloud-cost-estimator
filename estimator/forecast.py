"""Budget forecaster: month-by-month cost with a confidence band and decision points.

How it works
------------
1. Traffic paths. Each simulated future draws its own monthly growth rate from a
   triangular distribution (low / expected / high), plus random month-to-month swings
   (volatility). Month 1 is today's usage. All clouds share the same paths, so they are
   compared on identical futures.
2. Usage per month. Traffic scales object storage, data transfer and serverless
   requests. Servers are added when traffic outgrows the fleet (today's servers are
   assumed to absorb +20% before another is needed). Databases stay as configured.
3. Cost per month. The existing estimate engine prices each month with the free-tier
   plan in force that month (trials end, then always-free applies). Cost only ever
   rises with traffic, so each month is priced on a grid of 41 traffic levels and every
   path is interpolated from it: about 1,000 estimates instead of hundreds of thousands.
4. Credits. Sign-up credits are drawn down path by path until used up or expired.
5. Outputs. P10 / P50 / P90 cost per month (80% of futures fall inside the band),
   the chance of staying within budget, and dated decision points.
"""
from __future__ import annotations

import bisect
import math
import random
from dataclasses import asdict, dataclass, field, replace

from .calculator import PRICING_MODELS, Usage, build_estimate
from .comparisons import commitment_comparison, functions_cost, provisioned_cost
from .multicloud import translate_usage

ACCOUNT_STATUS = {
    "new": "Brand-new account (free trials + sign-up credits)",
    "existing": "Existing account (always-free allowances only)",
    "none": "Ignore free tiers (worst case)",
}
SERVER_HEADROOM = 1.2   # today's fleet can absorb +20% traffic before adding servers
GRID_POINTS = 41


@dataclass
class ForecastSettings:
    months: int = 24
    growth_expected: float = 0.05   # +5% traffic per month
    growth_low: float = 0.0
    growth_high: float = 0.12
    volatility: float = 0.10        # random month-to-month swing (std dev, log scale)
    account_status: str = "existing"
    scale_servers: bool = True
    simulations: int = 400
    seed: int = 7

    @classmethod
    def from_dict(cls, data: dict) -> "ForecastSettings":
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown forecast fields: {', '.join(sorted(unknown))}")
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)

    def validate(self) -> None:
        errors = []
        if not 1 <= self.months <= 60:
            errors.append("months must be between 1 and 60")
        if not (-0.5 < self.growth_low <= self.growth_expected <= self.growth_high < 2):
            errors.append("growth rates must satisfy -50% < low <= expected <= high < 200%")
        if not 0 <= self.volatility <= 1:
            errors.append("volatility must be between 0 and 1")
        if self.account_status not in ACCOUNT_STATUS:
            errors.append(f"account_status must be one of {list(ACCOUNT_STATUS)}")
        if not 20 <= self.simulations <= 5000:
            errors.append("simulations must be between 20 and 5000")
        if errors:
            raise ValueError("; ".join(errors))


# ------------------------------------------------------------------------- building blocks
def simulate_traffic(s: ForecastSettings) -> list[list[float]]:
    """Traffic multipliers per path and month (month 1 = 1.0 = today's usage)."""
    rng = random.Random(s.seed)
    paths = []
    for _ in range(s.simulations):
        g = rng.triangular(s.growth_low, s.growth_high, s.growth_expected) \
            if s.growth_high > s.growth_low else s.growth_expected
        path = [1.0]
        for m in range(1, s.months):
            noise = math.exp(rng.gauss(0, s.volatility) - s.volatility ** 2 / 2) if s.volatility else 1.0
            path.append((1 + g) ** m * noise)
        paths.append(path)
    return paths


def servers_needed(base_count: int, k: float, scale: bool) -> int:
    if not scale or base_count <= 0:
        return base_count
    needed = math.ceil(base_count * k / SERVER_HEADROOM - 1e-9)
    return max(base_count, needed) if k >= 1 else max(1, needed)


def scale_usage(base: Usage, k: float, scale_servers: bool) -> Usage:
    servers = servers_needed(base.compute_instance_count, k, scale_servers)
    ratio = servers / base.compute_instance_count if base.compute_instance_count else 1.0
    return replace(base, compute_instance_count=servers,
                   block_storage_gb=base.block_storage_gb * ratio,
                   object_storage_gb=base.object_storage_gb * k,
                   egress_gb=base.egress_gb * k,
                   monthly_requests=int(base.monthly_requests * k))


def plan_schedule(pricing: dict, status: str, months: int) -> tuple[list[str], float, int]:
    """Free-tier plan in force each month, plus (credit amount, months credits stay valid)."""
    profile = pricing["free_tier"]["account_profiles"][status]
    plans = pricing["free_tier"]["plans"]
    key = profile["plan"]
    duration = plans[key].get("duration_months")
    schedule = [key if not duration or m < duration else plans[key]["then"] for m in range(months)]
    return schedule, float(profile["credits"]), int(profile["credit_months"])


def _interp(x: float, xs: list[float], ys: list[float]) -> float:
    if len(xs) == 1 or x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect.bisect_right(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def _quantile(sorted_vals: list[float], q: float) -> float:
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _apply_credits(gross: list[float], amount: float, valid_months: int) -> tuple[list[float], int | None]:
    """Net bill per month after credits, and the 0-based month credits stop helping (or None)."""
    remaining, net, stop = amount, [], None
    for m, g in enumerate(gross):
        if m < valid_months and remaining > 0:
            used = min(remaining, g)
            remaining -= used
            net.append(g - used)
            if stop is None and (remaining <= 1e-9 or m == valid_months - 1):
                stop = m + 1
        else:
            net.append(g)
    return net, (stop if amount > 0 and stop is not None and stop < len(gross) else None)


# ------------------------------------------------------------------------- one provider
def forecast_provider(base: Usage, pricing: dict, s: ForecastSettings, paths: list[list[float]],
                      budget: float) -> dict:
    M, P = s.months, len(paths)
    schedule, credit_amt, credit_months = plan_schedule(pricing, s.account_status, M)
    plan_labels = {k: v["label"] for k, v in pricing["free_tier"]["plans"].items()}

    # 1) gross cost per path via a monotone grid per month
    gross = [[0.0] * M for _ in range(P)]
    k_median, usage_median = [], []
    for m in range(M):
        ks = sorted(p[m] for p in paths)
        grid = sorted({ks[round(i * (P - 1) / (GRID_POINTS - 1))] for i in range(GRID_POINTS)})
        base_m = replace(base, free_tier_plan=schedule[m])
        costs = [build_estimate(scale_usage(base_m, k, s.scale_servers), pricing).total for k in grid]
        for i, p in enumerate(paths):
            gross[i][m] = _interp(p[m], grid, costs)
        k_median.append(_quantile(ks, 0.5))
        usage_median.append(scale_usage(base_m, k_median[-1], s.scale_servers))

    # 2) credits, path by path
    net = [_apply_credits(g, credit_amt, credit_months)[0] for g in gross]

    # 3) bands and budget odds
    months, alive = [], [True] * P
    for m in range(M):
        vals = sorted(n[m] for n in net)
        if budget > 0:
            for i in range(P):
                alive[i] = alive[i] and net[i][m] <= budget + 1e-9
        um = usage_median[m]
        months.append(dict(
            month=m + 1, plan=schedule[m], plan_label=plan_labels[schedule[m]],
            p10=_quantile(vals, 0.1), p50=_quantile(vals, 0.5), p90=_quantile(vals, 0.9),
            mean=sum(vals) / P, gross_p50=_quantile(sorted(g[m] for g in gross), 0.5),
            traffic_p50=k_median[m], servers_p50=um.compute_instance_count,
            requests_p50=um.monthly_requests, egress_p50=um.egress_gb,
            prob_under=(sum(v <= budget + 1e-9 for v in vals) / P) if budget > 0 else None,
            prob_under_so_far=(sum(alive) / P) if budget > 0 else None,
        ))
    path_totals = sorted(sum(n) for n in net)
    totals = dict(p10=_quantile(path_totals, 0.1), p50=_quantile(path_totals, 0.5),
                  p90=_quantile(path_totals, 0.9), mean=sum(path_totals) / P)

    events = decision_points(base, pricing, s, schedule, usage_median, months, budget,
                             credit_amt, credit_months)
    return dict(provider=pricing["meta"]["key"], name=pricing["meta"]["provider"],
                region=pricing["meta"]["region"], usage=base, months=months, totals=totals,
                prob_within_budget=months[-1]["prob_under_so_far"],
                credits=dict(amount=credit_amt, valid_months=credit_months),
                account_note=pricing["free_tier"]["account_profiles"][s.account_status]["note"],
                events=events)


def decision_points(base: Usage, pricing: dict, s: ForecastSettings, schedule: list[str],
                    usage_median: list[Usage], months: list[dict], budget: float,
                    credit_amt: float, credit_months: int) -> list[dict]:
    """Dated, plain-English events on the median (P50) path."""
    M = len(months)
    terms = pricing["meta"]["terms"]
    gross50 = [build_estimate(u, pricing).total for u in usage_median]
    events = []

    def add(month, kind, title, detail, impact=None):
        events.append(dict(month=month, kind=kind, title=title, detail=detail, impact=impact))

    # Credits run out / expire
    if credit_amt > 0:
        _, stop = _apply_credits(gross50, credit_amt, credit_months)
        if stop is not None:
            used_up = sum(gross50[:stop]) >= credit_amt - 1e-6
            add(stop + 1, "credits", "Sign-up credits used up" if used_up else "Sign-up credits expire",
                f"The ${credit_amt:,.0f} credit covers the bill until month {stop}. From month {stop + 1} "
                f"you pay the full amount, about ${gross50[stop]:,.2f}/month.", gross50[stop])

    # Free trial ends
    for m in range(1, M):
        if schedule[m] != schedule[m - 1]:
            before = build_estimate(replace(usage_median[m], free_tier_plan=schedule[m - 1]), pricing).total
            jump = gross50[m] - before
            add(m + 1, "free_tier", "Free trial allowances end",
                f"The {pricing['free_tier']['plans'][schedule[m - 1]]['label'].lower()} ends. "
                f"The bill rises by about ${jump:,.2f}/month to ${gross50[m]:,.2f}.", jump)

    # Servers needed
    base_n = base.compute_instance_count
    for m in range(M):
        n = usage_median[m].compute_instance_count
        if n > base_n:
            final = usage_median[-1].compute_instance_count
            add(m + 1, "scale", f"Traffic outgrows {base_n} server{'s' if base_n != 1 else ''}",
                f"Add server #{n}. On the expected path you will run about {final} servers by month {M}.")
            break

    # Budget milestones
    if budget > 0:
        m80 = next((r["month"] for r in months if r["p50"] >= 0.8 * budget), None)
        m100 = next((r["month"] for r in months if r["p50"] > budget), None)
        mrisk = next((r["month"] for r in months if r["p90"] > budget), None)
        if mrisk and (m100 is None or mrisk < m100):
            add(mrisk, "risk", "Overspend risk begins",
                f"From here at least 1 in 10 simulated futures go over the ${budget:,.0f} budget.")
        if m80 and (m100 is None or m80 < m100):
            add(m80, "alert", "80% budget alert likely to fire",
                f"Expected cost reaches ${months[m80 - 1]['p50']:,.2f} ({months[m80 - 1]['p50'] / budget:.0%} of budget).")
        if m100:
            add(m100, "over", "Expected to exceed budget",
                f"Expected cost ${months[m100 - 1]['p50']:,.2f} vs ${budget:,.0f} budget. "
                "Raise the budget or act on the savings in the recommendations.",
                months[m100 - 1]["p50"] - budget)

    # Commitments start paying off (only if currently On-Demand)
    for resource, field_name in (("Virtual servers", "compute_pricing_model"), ("Databases", "db_pricing_model")):
        if getattr(base, field_name) != "on_demand":
            continue
        for m in range(M):
            rows = {r["model"]: r for r in commitment_comparison(usage_median[m], pricing)["rows"]
                    if r["resource"] == resource}
            ri = rows.get("reserved_1yr")
            if ri and ri["available"] and ri["savings_monthly"] >= 1:
                add(m + 1, "commit", f"Commit to your {resource.lower()} for 1 year",
                    f"From here a 1-yr {terms['commitment'][:-1] if terms['commitment'].endswith('s') else terms['commitment']} "
                    f"saves about ${ri['savings_monthly']:,.2f}/month ({ri['savings_pct']:.0%}). "
                    "Commit only to the baseline you will keep all year.", ri["savings_monthly"])
                break

    # Serverless break-even crossings
    prev = None
    for m in range(M):
        u = replace(usage_median[m], free_tier_plan=schedule[m])
        s_cost = functions_cost(u.monthly_requests, u.avg_duration_ms, u.lambda_memory_mb,
                                schedule[m], pricing, u.include_api_gateway)["total"]
        p_cost = provisioned_cost(u, pricing, "on_demand")
        cheaper = "serverless" if s_cost < p_cost else "servers"
        if prev and cheaper != prev:
            add(m + 1, "serverless", "Traffic crosses the serverless break-even",
                (f"At ~{u.monthly_requests / 1e6:,.1f}M requests/month, always-on servers become cheaper "
                 f"(${p_cost:,.2f}) than serverless (${s_cost:,.2f}).") if cheaper == "servers" else
                (f"Serverless becomes cheaper (${s_cost:,.2f}) than servers (${p_cost:,.2f})."),
                abs(p_cost - s_cost))
            break
        prev = cheaper

    order = ["credits", "free_tier", "scale", "commit", "serverless", "risk", "alert", "over"]
    return sorted(events, key=lambda e: (e["month"], order.index(e["kind"])))


# ------------------------------------------------------------------------- all providers
@dataclass
class ForecastResult:
    settings: ForecastSettings
    primary: str
    providers: dict = field(default_factory=dict)
    comparison: dict = field(default_factory=dict)

    @property
    def main(self) -> dict:
        return self.providers[self.primary]

    def to_dict(self) -> dict:
        def clean(r):
            return {k: (v.to_dict() if isinstance(v, Usage) else v) for k, v in r.items()}
        return dict(settings=self.settings.to_dict(), primary=self.primary,
                    providers={k: clean(v) for k, v in self.providers.items()},
                    comparison=self.comparison)


def run_forecast(usage: Usage, pricings: dict[str, dict], settings: ForecastSettings,
                 providers: list[str] | None = None) -> ForecastResult:
    settings.validate()
    src = pricings[usage.provider]
    keys = providers or list(pricings)
    if usage.provider not in keys:
        keys = [usage.provider] + keys
    paths = simulate_traffic(settings)
    out = ForecastResult(settings=settings, primary=usage.provider)
    for key in keys:
        dst = pricings[key]
        u2, notes = translate_usage(usage, src, dst, settings.account_status) if key != usage.provider else (usage, [])
        res = forecast_provider(u2, dst, settings, paths, usage.monthly_budget)
        res["mapping_notes"] = notes
        out.providers[key] = res

    # Which cloud is cheapest, month by month (expected cost), and over the whole horizon
    M = settings.months
    names = {k: v["name"] for k, v in out.providers.items()}
    cheapest = [min(keys, key=lambda k: (round(out.providers[k]["months"][m]["p50"], 2), k != usage.provider))
                for m in range(M)]
    segments = []
    for m, k in enumerate(cheapest, 1):
        if segments and segments[-1]["provider"] == k:
            segments[-1]["end"] = m
        else:
            segments.append(dict(provider=k, name=names[k], start=m, end=m))
    ranking = sorted(keys, key=lambda k: out.providers[k]["totals"]["mean"])
    out.comparison = dict(cheapest_by_month=cheapest, segments=segments, ranking=ranking,
                          totals={k: out.providers[k]["totals"]["mean"] for k in keys})
    return out

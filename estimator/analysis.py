"""One call that runs every calculation and returns a single result object."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .calculator import Estimate, Usage, build_estimate
from .comparisons import commitment_comparison, serverless_comparison
from .forecast import ForecastResult, ForecastSettings, run_forecast
from .multicloud import compare_clouds
from .recommendations import alert_plan, budget_status, guardrails, recommendations


@dataclass
class Analysis:
    usage: Usage
    pricing: dict
    estimate: Estimate
    commitments: dict
    serverless: dict
    status: dict
    alerts: list[dict]
    recommendations: list[dict]
    guardrails: list[str]
    generated_on: str
    clouds: list[dict] | None = None
    forecast: ForecastResult | None = None

    def to_dict(self) -> dict:
        est = self.estimate
        out = {
            "generated_on": self.generated_on,
            "pricing_meta": {k: v for k, v in self.pricing["meta"].items() if k not in ("notes", "terms")},
            "inputs": self.usage.to_dict(),
            "summary": {
                "monthly_total": round(est.total, 2),
                "annual_total": round(est.annual_total, 2),
                "list_total_without_free_tier": round(est.list_total, 2),
                "free_tier_savings": round(est.free_tier_savings, 2),
                "by_category": {k: round(v, 2) for k, v in est.by_category().items()},
                "budget": self.usage.monthly_budget,
                "budget_status": self.status,
            },
            "line_items": [li.to_dict() for li in est.line_items],
            "on_demand_vs_reserved": self.commitments,
            "serverless_vs_provisioned": {k: v for k, v in self.serverless.items() if k != "curve"},
            "budget_alerts": self.alerts,
            "recommendations": self.recommendations,
            "guardrails": self.guardrails,
        }
        if self.clouds:
            out["cloud_comparison_this_month"] = [
                {k: v for k, v in c.items() if k != "usage"} for c in self.clouds]
        if self.forecast:
            out["forecast"] = self.forecast.to_dict()
        return out


def parse_scenario(data: dict) -> tuple[Usage, ForecastSettings | None]:
    """Split a scenario dict into usage inputs and (optional) forecast settings."""
    data = dict(data)
    fc = data.pop("forecast", None)
    return Usage.from_dict(data), (ForecastSettings.from_dict(fc) if fc is not None else None)


def run_analysis(usage: Usage, pricing: dict, forecast_settings: ForecastSettings | None = None,
                 all_pricing: dict[str, dict] | None = None) -> Analysis:
    """Single-month estimate + comparisons; optionally the multi-cloud comparison and forecast."""
    estimate = build_estimate(usage, pricing)
    commitments = commitment_comparison(usage, pricing)
    serverless = serverless_comparison(usage, pricing)
    pricings = dict(all_pricing or {})
    pricings[usage.provider] = pricing
    clouds = compare_clouds(usage, pricings) if len(pricings) > 1 else None
    forecast = run_forecast(usage, pricings, forecast_settings) if forecast_settings else None
    return Analysis(
        usage=usage, pricing=pricing, estimate=estimate,
        commitments=commitments, serverless=serverless,
        status=budget_status(estimate.total, usage.monthly_budget),
        alerts=alert_plan(estimate.total, usage.monthly_budget),
        recommendations=recommendations(estimate, pricing, commitments, serverless),
        guardrails=guardrails(pricing),
        generated_on=date.today().isoformat(),
        clouds=clouds, forecast=forecast,
    )

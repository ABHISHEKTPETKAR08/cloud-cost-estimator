"""Tests for the multi-cloud engine and the budget forecaster.   Run:  pytest -q"""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from estimator.analysis import parse_scenario, run_analysis
from estimator.calculator import Usage, build_estimate, sustained_use_factor
from estimator.comparisons import functions_cost
from estimator.forecast import (ForecastSettings, _apply_credits, plan_schedule, run_forecast,
                                scale_usage, servers_needed, simulate_traffic)
from estimator.multicloud import compare_clouds, match_instance, match_storage_class, translate_usage
from estimator.pricing import available_providers, load_all_pricing

ALL = load_all_pricing()
SCENARIOS = Path(__file__).resolve().parent.parent / "scenarios"


# ---------------------------------------------------------------- pricing files
def test_three_providers_load_in_order():
    assert list(available_providers()) == ["aws", "azure", "gcp"]


@pytest.mark.parametrize("key", ["aws", "azure", "gcp"])
def test_every_provider_prices_the_default_workload(key):
    src = ALL["aws"]
    u, _ = translate_usage(Usage(), src, ALL[key], "existing")
    est = build_estimate(u, ALL[key])
    assert est.total > 0
    assert {li.category for li in est.line_items} == {"Compute", "Storage", "Database", "Networking"}


# ---------------------------------------------------------------- provider-specific rules
def test_gcp_sustained_use_discount():
    assert sustained_use_factor(730, 730, 0.20) == pytest.approx(0.80)
    assert sustained_use_factor(730, 730, 0.30) == pytest.approx(0.70)
    assert sustained_use_factor(182.5, 730, 0.20) == pytest.approx(1.0)   # first quarter: no discount
    assert sustained_use_factor(365, 730, 0.20) == pytest.approx((1 + (1 - 0.2 * 2 / 3)) / 2)


def test_n2_gets_sud_but_e2_does_not():
    g = ALL["gcp"]
    base = Usage(provider="gcp", compute_instance_type="e2-standard-2", compute_instance_count=1,
                 db_instance_type="db-f1-micro", object_storage_class="standard", free_tier_plan="none")
    e2 = build_estimate(base, g).line_items[0].cost
    n2 = build_estimate(replace(base, compute_instance_type="n2-standard-2"), g).line_items[0].cost
    assert e2 == pytest.approx(730 * 0.06701)
    assert n2 == pytest.approx(730 * 0.0971 * 0.8)


def test_gcp_free_e2_micro_covers_one_full_month():
    g = ALL["gcp"]
    u = Usage(provider="gcp", compute_instance_type="e2-micro", compute_instance_count=1,
              db_instance_type="db-f1-micro", object_storage_class="standard", free_tier_plan="always_free")
    assert build_estimate(u, g).line_items[0].cost == 0


def test_azure_functions_round_memory_up_and_gcp_bills_vcpu():
    az = functions_cost(1_000_000, 100, 256, "none", ALL["azure"], True)
    assert az["memory_mb"] == 512  # Flex Consumption minimum instance size
    assert az["api_gateway_cost"] == 0  # HTTP trigger is built in
    gc = functions_cost(1_000_000, 100, 512, "none", ALL["gcp"], True)
    assert gc["vcpu_seconds"] == pytest.approx(100_000 * 0.333)
    assert gc["compute_cost"] == pytest.approx(100_000 * 0.5 * 0.0000025 + 100_000 * 0.333 * 0.000024)


def test_gcp_standard_network_tier_recommended_for_heavy_egress():
    g = ALL["gcp"]
    u = Usage(provider="gcp", compute_instance_type="e2-small", db_instance_type="db-g1-small",
              object_storage_class="standard", egress_gb=2000)
    titles = [r["title"] for r in run_analysis(u, g).recommendations]
    assert any("standard network tier" in t.lower() for t in titles)


# ---------------------------------------------------------------- cross-cloud matching
def test_instance_matching_uses_at_least_the_same_memory():
    aws_micro = ALL["aws"]["compute"]["instances"]["t3.micro"]
    assert match_instance(aws_micro, ALL["azure"]["compute"]["instances"]) == "B1s"
    assert match_instance(aws_micro, ALL["gcp"]["compute"]["instances"]) == "e2-micro"
    aws_large = ALL["aws"]["compute"]["instances"]["t3.large"]
    assert match_instance(aws_large, ALL["gcp"]["compute"]["instances"]) == "e2-standard-2"  # cheaper than n2
    aws_db = ALL["aws"]["database"]["instances"]["db.t3.micro"]
    assert match_instance(aws_db, ALL["gcp"]["database"]["instances"]) == "db-g1-small"  # f1-micro too small


def test_storage_class_falls_back_to_warmer_class():
    glacier = ALL["aws"]["object_storage"]["classes"]["glacier_instant"]   # 'cold'
    assert match_storage_class(glacier, ALL["gcp"]["object_storage"]["classes"]) == "coldline"
    assert match_storage_class(glacier, ALL["azure"]["object_storage"]["classes"]) == "cool"


def test_translation_falls_back_when_commitment_not_offered():
    u = Usage(db_pricing_model="reserved_1yr")
    u2, notes = translate_usage(u, ALL["aws"], ALL["azure"], "existing")
    assert u2.db_pricing_model == "on_demand" and notes


def test_compare_clouds_returns_all_sorted():
    rows = compare_clouds(Usage(), ALL)
    assert [r["provider"] for r in rows] != [] and len(rows) == 3
    assert rows == sorted(rows, key=lambda r: r["monthly"])


# ---------------------------------------------------------------- forecaster building blocks
def test_traffic_simulation_is_reproducible_and_starts_at_today():
    s = ForecastSettings(simulations=50)
    a, b = simulate_traffic(s), simulate_traffic(s)
    assert a == b and all(p[0] == 1.0 for p in a) and len(a[0]) == s.months


def test_servers_scale_with_headroom_and_never_shrink_while_growing():
    assert servers_needed(2, 1.0, True) == 2
    assert servers_needed(2, 1.2, True) == 2
    assert servers_needed(2, 1.25, True) == 3
    assert servers_needed(10, 1.0, True) == 10
    assert servers_needed(4, 3.0, False) == 4


def test_cost_never_falls_as_traffic_rises():
    p = ALL["aws"]
    costs = [build_estimate(scale_usage(Usage(), k, True), p).total for k in (0.5, 1, 1.3, 2, 4, 9)]
    assert costs == sorted(costs)


def test_azure_trial_switches_to_always_free_in_month_13():
    sched, credits, months = plan_schedule(ALL["azure"], "new", 24)
    assert sched[11] == "new_account_12_month" and sched[12] == "always_free"
    assert (credits, months) == (200, 1)


def test_credits_cover_bills_until_used_up():
    net, stop = _apply_credits([60, 60, 60, 60], 100, 6)
    assert net == [0, 20, 60, 60] and stop == 2


def test_credits_expire_even_if_unused():
    net, stop = _apply_credits([50, 50, 50], 300, 1)
    assert net == [0, 50, 50] and stop == 1


# ---------------------------------------------------------------- forecaster end to end
def flat(**kw):
    return ForecastSettings(months=6, growth_expected=0, growth_low=0, growth_high=0, volatility=0,
                            simulations=20, **kw)


def test_zero_growth_forecast_equals_the_monthly_estimate():
    u = Usage(monthly_budget=500)
    f = run_forecast(u, {"aws": ALL["aws"]}, flat(account_status="existing"))
    expected = build_estimate(u, ALL["aws"]).total
    for m in f.main["months"]:
        assert m["p10"] == pytest.approx(expected) and m["p90"] == pytest.approx(expected)
    assert f.main["prob_within_budget"] == 1.0


def test_band_is_ordered_and_widens_over_time():
    f = run_forecast(Usage(), ALL, ForecastSettings(simulations=200))
    for r in f.providers.values():
        assert all(m["p10"] <= m["p50"] <= m["p90"] for m in r["months"])
        first, last = r["months"][1], r["months"][-1]
        assert last["p90"] - last["p10"] > first["p90"] - first["p10"]


def test_budget_probability_never_increases():
    f = run_forecast(Usage(monthly_budget=120), ALL, ForecastSettings(simulations=200))
    probs = [m["prob_under_so_far"] for m in f.main["months"]]
    assert probs == sorted(probs, reverse=True)


def test_decision_points_include_trial_end_and_budget_breach():
    u, s = parse_scenario(json.loads((SCENARIOS / "startup_new_account.json").read_text()))
    f = run_forecast(u, ALL, s)
    az_kinds = {e["kind"]: e["month"] for e in f.providers["azure"]["events"]}
    assert az_kinds.get("free_tier") == 13
    assert "credits" in {e["kind"] for e in f.providers["aws"]["events"]}
    assert f.comparison["segments"][0]["start"] == 1 and f.comparison["segments"][-1]["end"] == s.months


def test_forecast_settings_validation():
    with pytest.raises(ValueError):
        ForecastSettings(growth_low=0.2, growth_expected=0.1).validate()
    with pytest.raises(ValueError):
        ForecastSettings(account_status="vip").validate()


def test_scenarios_parse_and_run():
    for path in SCENARIOS.glob("*.json"):
        u, s = parse_scenario(json.loads(path.read_text()))
        a = run_analysis(u, ALL[u.provider], s, ALL)
        assert a.forecast and a.clouds and a.estimate.total > 0

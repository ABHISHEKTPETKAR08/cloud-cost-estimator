"""Tests that pin down the acceptance criteria.   Run:  pytest -q"""
import copy
from dataclasses import replace

import pytest

from estimator.analysis import run_analysis
from estimator.calculator import Usage, apply_free_tier, build_estimate, tiered_cost
from estimator.comparisons import breakeven_requests, commitment_comparison, lambda_cost
from estimator.pricing import PricingError, load_pricing, validate_pricing
from estimator.recommendations import budget_status
from estimator.report import to_csv, to_html, to_json, to_markdown

P = load_pricing()


def line(est, category, contains=""):
    return next(li for li in est.line_items if li.category == category and contains in li.item)


# ---------------------------------------------------------------- free tier is deducted BEFORE pricing
def test_free_tier_never_exceeds_usage():
    assert apply_free_tier(40, 100) == (40, 0)
    assert apply_free_tier(250, 100) == (100, 150)
    assert apply_free_tier(0, 100) == (0, 0)


def test_egress_free_100gb_then_billed():
    est = build_estimate(Usage(egress_gb=250, free_tier_plan="always_free"), P)
    eg = line(est, "Networking")
    assert eg.free_applied == 100 and eg.billable == 150
    assert eg.cost == pytest.approx(150 * 0.09)
    assert eg.list_cost == pytest.approx(250 * 0.09)


def test_egress_under_allowance_is_free():
    eg = line(build_estimate(Usage(egress_gb=80), P), "Networking")
    assert eg.cost == 0 and eg.free_applied == 80


def test_egress_tiers_match_aws_schedule():
    # 20,000 GB total: 100 free, next 10,140 @ 0.09, remaining 9,760 @ 0.085
    eg = line(build_estimate(Usage(egress_gb=20_000), P), "Networking")
    assert eg.cost == pytest.approx(10_140 * 0.09 + 9_760 * 0.085)


def test_legacy_compute_hours_shared_across_instances():
    u = Usage(compute_instance_type="t3.micro", compute_instance_count=2,
              compute_hours_per_instance=730, free_tier_plan="legacy_12_month")
    c = line(build_estimate(u, P), "Compute", "t3.micro")
    assert c.quantity == 1460 and c.free_applied == 750 and c.billable == 710
    assert c.cost == pytest.approx(710 * 0.0104)


def test_ineligible_instance_gets_no_free_hours():
    u = Usage(compute_instance_type="t3.small", free_tier_plan="legacy_12_month")
    assert line(build_estimate(u, P), "Compute", "t3.small").free_applied == 0


def test_always_free_plan_has_no_12_month_allowances():
    u = Usage(compute_instance_type="t3.micro", object_storage_gb=3, free_tier_plan="always_free")
    est = build_estimate(u, P)
    assert line(est, "Compute", "t3.micro").free_applied == 0
    assert line(est, "Storage").free_applied == 0


def test_multi_az_database_excluded_from_free_tier():
    base = Usage(db_instance_type="db.t3.micro", free_tier_plan="legacy_12_month")
    single = line(build_estimate(base, P), "Database", "db.t3.micro")
    multi = line(build_estimate(replace(base, db_multi_az=True), P), "Database", "db.t3.micro")
    assert single.cost == 0
    assert multi.free_applied == 0 and multi.cost == pytest.approx(730 * 2 * 0.017)


def test_no_free_tier_plan_bills_everything():
    est = build_estimate(Usage(free_tier_plan="none"), P)
    assert est.free_tier_savings == pytest.approx(0)
    assert all(li.free_applied == 0 for li in est.line_items)


def test_reservations_ignore_free_tier_and_bill_full_month():
    u = Usage(compute_instance_type="t3.micro", compute_instance_count=1, compute_hours_per_instance=200,
              compute_pricing_model="reserved_1yr", free_tier_plan="legacy_12_month")
    c = line(build_estimate(u, P), "Compute", "t3.micro")
    assert c.free_applied == 0 and c.billable == 730
    assert c.cost == pytest.approx(730 * 0.0060)


def test_total_is_sum_of_line_items():
    est = build_estimate(Usage(), P)
    assert est.total == pytest.approx(sum(li.cost for li in est.line_items))
    assert est.total + est.free_tier_savings == pytest.approx(est.list_total)


def test_s3_volume_tiers():
    # 60,000 GB: first 51,200 @ 0.023, rest @ 0.022
    assert tiered_cost(60_000, P["object_storage"]["classes"]["standard"]["tiers"]) == \
        pytest.approx(51_200 * 0.023 + 8_800 * 0.022)


# ---------------------------------------------------------------- serverless matches AWS's published example
def test_lambda_matches_aws_worked_example():
    # AWS example: 3M requests, 120 ms, 1536 MB -> $2.33 compute + $0.40 requests
    c = lambda_cost(3_000_000, 120, 1536, "always_free", P, include_api_gateway=False)
    assert c["gb_seconds"] == pytest.approx(540_000)
    assert c["compute_cost"] == pytest.approx(2.33, abs=0.01)
    assert c["request_cost"] == pytest.approx(0.40)


def test_breakeven_is_where_costs_meet():
    u = Usage()
    target = 30.0
    r = breakeven_requests(u, P, target)
    total = lambda_cost(r, u.avg_duration_ms, u.lambda_memory_mb, u.free_tier_plan, P, True)["total"]
    assert total == pytest.approx(target, rel=1e-6)


# ---------------------------------------------------------------- on-demand vs reserved
def test_reserved_cheaper_for_always_on_and_breakeven_correct():
    u = Usage(compute_instance_type="t3.large", compute_hours_per_instance=730, free_tier_plan="none")
    rows = {r["model"]: r for r in commitment_comparison(u, P)["rows"] if r["resource"] == "Virtual servers"}
    assert rows["reserved_1yr"]["monthly"] < rows["on_demand"]["monthly"]
    assert rows["reserved_3yr"]["monthly"] < rows["reserved_1yr"]["monthly"]
    assert rows["reserved_1yr"]["breakeven_hours"] == pytest.approx(0.0483 / 0.0832 * 730)


def test_reserved_worse_for_part_time_servers():
    u = Usage(compute_instance_type="t3.large", compute_hours_per_instance=200, free_tier_plan="none")
    rows = {r["model"]: r for r in commitment_comparison(u, P)["rows"] if r["resource"] == "Virtual servers"}
    assert rows["reserved_1yr"]["savings_monthly"] < 0


# ---------------------------------------------------------------- budget alerts
@pytest.mark.parametrize("total,level", [(50, "good"), (79.99, "good"), (80, "warning"),
                                         (99.99, "warning"), (100, "critical"), (150, "critical")])
def test_budget_status_thresholds(total, level):
    assert budget_status(total, 100)["level"] == level


# ---------------------------------------------------------------- validation & reports
def test_rejects_bad_inputs():
    with pytest.raises(ValueError):
        build_estimate(Usage(egress_gb=-5), P)
    with pytest.raises(ValueError):
        build_estimate(Usage(compute_instance_type="z9.mega"), P)
    with pytest.raises(ValueError):
        build_estimate(Usage(compute_hours_per_instance=800), P)


def test_pricing_validation_catches_broken_tiers():
    broken = copy.deepcopy(P)
    broken["networking"]["egress_tiers"][-1]["size_gb"] = 100
    with pytest.raises(PricingError):
        validate_pricing(broken)


def test_reports_render():
    a = run_analysis(Usage(project_name="Test <script>"), P)
    html = to_html(a)
    assert "<svg" in html and "&lt;script&gt;" in html and "<script>" not in html
    assert "TOTAL" in to_csv(a)
    assert "## Recommendations" in to_markdown(a)
    assert '"monthly_total"' in to_json(a)

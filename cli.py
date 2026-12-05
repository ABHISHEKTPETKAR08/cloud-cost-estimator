"""Command-line cost estimator and budget forecaster.

Examples
    python cli.py                                                  # default inputs, today's estimate
    python cli.py --scenario scenarios/startup_new_account.json --out reports --name sample_report
    python cli.py --scenario scenarios/growth_stage.json --provider gcp --format html md
    python cli.py --no-forecast                                    # single-month estimate only
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from estimator.analysis import parse_scenario, run_analysis
from estimator.calculator import Usage
from estimator.forecast import ForecastSettings
from estimator.multicloud import translate_usage
from estimator.pricing import load_all_pricing, load_pricing
from estimator.report import (forecast_headline, money, pct, segments_sentence, to_csv, to_forecast_csv,
                              to_html, to_json, to_markdown)

WRITERS = {"html": to_html, "md": to_markdown, "csv": to_csv, "json": to_json, "forecast.csv": to_forecast_csv}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Estimate and forecast cloud costs, and write a budget report.")
    ap.add_argument("--scenario", help="JSON file of usage inputs (see scenarios/)")
    ap.add_argument("--provider", choices=["aws", "azure", "gcp"],
                    help="price the scenario on this cloud instead (services are matched automatically)")
    ap.add_argument("--pricing", help="custom pricing JSON for the scenario's provider")
    ap.add_argument("--no-forecast", action="store_true", help="skip the multi-month forecast")
    ap.add_argument("--out", help="folder to write report files into")
    ap.add_argument("--name", default="cost_report", help="base file name for reports")
    ap.add_argument("--format", nargs="+", choices=list(WRITERS), default=list(WRITERS))
    args = ap.parse_args(argv)

    pricings = load_all_pricing()
    if args.scenario:
        usage, settings = parse_scenario(json.loads(Path(args.scenario).read_text()))
    else:
        usage, settings = Usage(), None
    if args.pricing:
        pricings[usage.provider] = load_pricing(args.pricing)
    if args.provider and args.provider != usage.provider:
        usage, _ = translate_usage(usage, pricings[usage.provider], pricings[args.provider])
    if not args.no_forecast:
        settings = settings or ForecastSettings()

    try:
        a = run_analysis(usage, pricings[usage.provider], None if args.no_forecast else settings, pricings)
    except ValueError as err:
        print(f"Input error: {err}", file=sys.stderr)
        return 2

    est, meta = a.estimate, a.pricing["meta"]
    print(f"\n{usage.project_name}  ({meta['provider']} {meta['region']})")
    print("-" * 78)
    print(f"{'Item':<44}{'Usage':>12}{'Free':>10}{'Cost':>12}")
    for li in est.line_items:
        print(f"{li.item[:43]:<44}{li.quantity:>12,.0f}{li.free_applied:>10,.0f}{money(li.cost):>12}")
    print("-" * 78)
    print(f"{'Monthly total (today)':<66}{money(est.total):>12}")
    print(f"{'Saved by free tier':<66}{money(est.free_tier_savings):>12}")
    print(f"\nBudget this month: {a.status['label']} - {a.status['message']}")

    h = forecast_headline(a)
    if h:
        print(f"\nFORECAST ({h['months']} months)")
        print(f"  Chance of staying within budget every month: {pct(h['prob'])}")
        print(f"  Budget first exceeded (expected path):        {'month ' + str(h['first_over']) if h['first_over'] else 'not expected'}")
        print(f"  Expected total spend:                         {money(h['total_mean'], False)} "
              f"(likely {money(h['total_p10'], False)}-{money(h['total_p90'], False)})")
        print("  Decision timeline:")
        for ev in a.forecast.main["events"]:
            print(f"    Month {ev['month']:>2}: {ev['title']}")
        if len(a.forecast.providers) > 1:
            print(f"\n  {segments_sentence(h['segments'], h['months'])}")
            for k in a.forecast.comparison["ranking"]:
                r = a.forecast.providers[k]
                print(f"    {r['name']:<14}{money(r['totals']['mean'], False):>10} over {h['months']} months")

    print("\nTop recommendations:")
    for r in a.recommendations[:3]:
        print(f"  [{r['priority']}] {r['title']}")

    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for fmt in args.format:
            if fmt == "forecast.csv" and not a.forecast:
                continue
            path = out / f"{args.name}.{fmt}"
            path.write_text(WRITERS[fmt](a), encoding="utf-8")
            print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

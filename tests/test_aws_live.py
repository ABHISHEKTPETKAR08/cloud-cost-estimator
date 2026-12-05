"""Tests for the live AWS bill planner: price-file parsers, fetching and fallback,
the month-by-month billing rules, location defaults, and the web API.

No test touches the network. AWS's price files are replaced by small fixtures that
keep the exact shape of the real files (checked against the live files in Dec 2026).
"""
from __future__ import annotations

import urllib.error
from datetime import date

import pytest

from estimator.aws_live import feeds
from estimator.aws_live.billing import QuoteError, billing_months, build_quote, tiered_cost
from estimator.aws_live.feeds import PriceBook
from estimator.aws_live.location import country_defaults, from_timezone, locate
from estimator.aws_live.regions import haversine_km, nearest_regions

VA = "US East (N. Virginia)"
PUB = {"manifest": {"hawkFilePublicationDate": "2026-12-01T00:00:00Z"}}

EC2 = {**PUB, "regions": {VA: {
    "t3.micro Linux": {"Instance Type": "t3.micro", "price": "0.0104000000", "vCPU": "2", "Memory": "1 GiB",
                       "Instance Family": "General purpose"},
    "m7i.large Linux": {"Instance Type": "m7i.large", "price": "0.1008000000", "vCPU": "2", "Memory": "8 GiB",
                        "Instance Family": "General purpose"},
    "broken": {"Instance Type": "x9.huge", "price": "99999"},            # outside the sanity range
}}}
EBS = {**PUB, "regions": {VA: {"Storage General Purpose gp3 GB Mo": {"price": "0.08"},
                               "Storage General Purpose gp2 GB Mo": {"price": "0.10"}}}}
S3 = {**PUB, "regions": {VA: {"Standard Storage First 50 TB per GB Mo": {"price": "0.023"},
                              "Standard Storage Next 450 TB per GB Mo": {"price": "0.022"},
                              "Standard Storage Over 500 TB per GB Mo": {"price": "0.021"},
                              "Standard Infrequent Access Storage per GB-Mo": {"price": "0.0125"}}}}
LAMBDA = {**PUB, "regions": {VA: {
    "Lambda Requests": {"price": "0.0000002"},
    "Lambda Duration": {"price": "0.0000166667"},
    "Lambda Duration Tier 2": {"price": "0.0000150000"},
    "Lambda Duration-ARM": {"price": "0.0000133334"},
    "Lambda Provisioned Concurrency Duration": {"price": "0.0000041667"},   # skipped
}}}
RDS = {**PUB,
       "sets": {"Database Instance Single-AZ MySQL": ["a1"], "Database Instance Multi-AZ MySQL": ["a2"],
                "Database Instance Multi-AZ (readable standbys) MySQL": ["a3"]},
       "regions": {VA: {"a1": {"Instance Type": "db.t3.micro", "price": "0.017"},
                        "a2": {"Instance Type": "db.t3.micro", "price": "0.034"},
                        "a3": {"Instance Type": "db.t3.micro", "price": "0.051"}}}}
RDS_STORAGE = {**PUB, "regions": {VA: {
    "Database Storage Single AZ General Purpose-GP3": {"price": "0.115"},
    "Database Storage Multi AZ General Purpose-GP3": {"price": "0.23"},
    "Database Storage Single AZ General Purpose": {"price": "0.115"},
    "Database Storage Multi AZ General Purpose": {"price": "0.23"}}}}
EGRESS = {"publicationDate": "2026-12-01T00:00:00Z",
          "products": {"SKU1": {"attributes": {"transferType": "AWS Outbound", "toLocation": "External"}},
                       "SKU2": {"attributes": {"transferType": "IntraRegion", "toLocation": VA}}},
          "terms": {"OnDemand": {"SKU1": {"SKU1.T": {"priceDimensions": {
              "a": {"beginRange": "0", "endRange": "100", "pricePerUnit": {"USD": "0.0000000000"}},
              "b": {"beginRange": "100", "endRange": "10240", "pricePerUnit": {"USD": "0.0900000000"}},
              "c": {"beginRange": "10240", "endRange": "51200", "pricePerUnit": {"USD": "0.0850000000"}},
              "d": {"beginRange": "51200", "endRange": "153600", "pricePerUnit": {"USD": "0.0700000000"}},
              "e": {"beginRange": "153600", "endRange": "Inf", "pricePerUnit": {"USD": "0.0500000000"}}}}}}}}
LOCATIONS = {"US East (N. Virginia)": {"name": VA, "code": "us-east-1", "type": "AWS Region"},
             "Boston": {"name": "US East (Boston)", "code": "us-east-1-bos-1", "type": "AWS Local Zone"}}
FX = {"result": "success", "time_last_update_utc": "Fri, 04 Dec 2026 00:02:31 +0000",
      "rates": {"USD": 1, "INR": 90.0, "EUR": 0.9}}


def fake_aws(url: str):
    """Stand-in for the network: answers each AWS URL with its fixture."""
    if "locations.json" in url:
        return LOCATIONS
    if "open.er-api.com" in url:
        return FX
    if "AWSDataTransfer" in url:
        return EGRESS
    for part, data in (("ec2-ondemand", EC2), ("ebs.json", EBS), ("s3.json", S3), ("lambda.json", LAMBDA),
                       ("rds-storage", RDS_STORAGE), ("rds-mysql", RDS), ("rds-postgresql", RDS)):
        if part in url:
            return data
    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def offline(url: str):
    raise urllib.error.URLError("network unreachable")


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Each test gets an empty disk cache and no in-memory state."""
    monkeypatch.setattr(feeds, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(feeds, "_OFFLINE_UNTIL", 0.0)
    feeds._MEMORY.clear()
    feeds._BOOKS.clear()
    yield
    feeds._MEMORY.clear()
    feeds._BOOKS.clear()


# ----------------------------------------------------------------------------- parsers
class TestParsers:
    def test_ec2_keeps_sane_prices_and_specs(self):
        out = feeds.parse_ec2(EC2, VA)
        assert out["t3.micro"] == {"hourly": 0.0104, "vcpu": 2.0, "memory_gib": 1.0, "family": "General purpose"}
        assert "x9.huge" not in out
        assert feeds.parse_ec2(EC2, "Nowhere") == {}

    def test_ebs_and_s3_tiers(self):
        assert feeds.parse_ebs(EBS, VA) == {"gp3": 0.08, "gp2": 0.10}
        s3 = feeds.parse_s3(S3, VA)
        assert s3["standard"] == [[51200, 0.023], [460800, 0.022], [None, 0.021]]
        assert s3["standard_ia"] == [[None, 0.0125]]

    def test_lambda_uses_first_tier_and_skips_provisioned(self):
        out = feeds.parse_lambda(LAMBDA, VA)
        assert out == {"request": 2e-7, "gb_second_x86": 0.0000166667, "gb_second_arm": 0.0000133334}

    def test_rds_maps_sets_and_ignores_readable_standbys(self):
        assert feeds.parse_rds(RDS, VA) == {"db.t3.micro": {"single": 0.017, "multi": 0.034}}

    def test_rds_storage(self):
        out = feeds.parse_rds_storage(RDS_STORAGE, VA)
        assert out["gp3"] == {"single": 0.115, "multi": 0.23}

    def test_egress_drops_free_tier_and_sizes_tiers(self):
        assert feeds.parse_egress(EGRESS) == [[10140, 0.09], [40960, 0.085], [102400, 0.07], [None, 0.05]]
        assert feeds.parse_egress({"products": {}, "terms": {}}) is None

    def test_locations_only_regions(self):
        assert feeds.parse_locations(LOCATIONS) == {"us-east-1": VA}

    def test_publication_date(self):
        assert feeds.published(EC2) == "2026-12-01T00:00:00Z"
        assert feeds.published(EGRESS) == "2026-12-01T00:00:00Z"


# ----------------------------------------------------------------------------- fetching
class TestFetch:
    def test_live_then_memory_then_disk(self):
        calls = []

        def counting(url):
            calls.append(url)
            return {"ok": 1}

        data, info = feeds.fetch("k", "https://x/a", downloader=counting)
        assert info["status"] == "live" and data == {"ok": 1}
        _, info = feeds.fetch("k", "https://x/a", downloader=counting)
        assert info["status"] == "cached" and len(calls) == 1
        feeds._MEMORY.clear()
        _, info = feeds.fetch("k", "https://x/a", downloader=counting)
        assert info["status"] == "cached" and len(calls) == 1      # served from disk

    def test_stale_copy_when_aws_unreachable(self):
        feeds.fetch("k", "https://x/a", downloader=lambda u: {"v": 1})
        feeds._MEMORY.clear()
        data, info = feeds.fetch("k", "https://x/a", ttl=0, downloader=offline)
        assert info["status"] == "stale" and data == {"v": 1}

    def test_no_copy_raises(self):
        with pytest.raises(feeds.FeedUnavailable):
            feeds.fetch("missing", "https://x/b", downloader=offline)

    def test_force_refetches(self):
        n = []
        feeds.fetch("k", "https://x/a", downloader=lambda u: n.append(1) or {"v": len(n)})
        data, info = feeds.fetch("k", "https://x/a", force=True, downloader=lambda u: n.append(1) or {"v": len(n)})
        assert info["status"] == "live" and data == {"v": 2}


class TestPriceBook:
    def test_live_book_from_aws_files(self):
        book = feeds.get_pricebook("us-east-1", downloader=fake_aws)
        assert book.location == VA
        assert book.ec2["Linux"]["t3.micro"]["hourly"] == 0.0104
        assert book.rds["mysql"]["db.t3.micro"]["multi"] == 0.034
        assert book.egress[0] == [10140, 0.09]
        assert all(s["status"] == "live" for s in book.sources.values())
        assert book.sources["ec2:Linux"]["published"] == "2026-12-01T00:00:00Z"

    def test_offline_falls_back_to_saved_prices(self):
        book = feeds.get_pricebook("us-east-1", downloader=offline)
        assert book.ec2["Linux"]["t3.micro"]["hourly"] > 0
        assert all(s["status"] == "saved" and s["note"] == "" for s in book.sources.values())

    def test_region_without_saved_prices_is_labelled_stand_in(self):
        book = feeds.get_pricebook("eu-west-1", downloader=offline)
        assert book.ec2["Linux"]
        assert all("stand-in" in s["note"] for s in book.sources.values())

    def test_one_failing_file_only_affects_its_component(self):
        def no_lambda(url):
            if "lambda.json" in url:
                raise urllib.error.HTTPError(url, 503, "Unavailable", {}, None)
            return fake_aws(url)
        book = feeds.get_pricebook("us-east-1", downloader=no_lambda)
        assert book.sources["lambda"]["status"] == "saved"
        assert book.sources["ec2:Linux"]["status"] == "live"

    def test_exchange_rates_live_and_saved(self):
        saved = feeds.exchange_rates(downloader=offline)              # nothing fetched yet
        assert saved["status"] == "saved" and saved["rates"]["USD"] == 1
        live = feeds.exchange_rates(downloader=fake_aws)
        assert live["status"] == "live" and live["rates"]["INR"] == 90.0


# ----------------------------------------------------------------------------- billing
@pytest.fixture
def book():
    return feeds.get_pricebook("us-east-1", downloader=fake_aws)


def quote(book, items, start="2027-01-01", end="2027-01-31", **extra):
    return build_quote(dict(start=start, end=end, items=items, **extra), book, FX_RATES)


FX_RATES = {"rates": FX["rates"], "status": "live", "updated": FX["time_last_update_utc"], "provider": "test"}


class TestBilling:
    def test_months_split_by_calendar(self):
        ms = billing_months(date(2026, 12, 10), date(2027, 2, 28))
        assert [(m["label"], m["active_days"], m["days_in_month"]) for m in ms] == [
            ("Dec 2026", 22, 31), ("Jan 2027", 31, 31), ("Feb 2027", 28, 28)]

    def test_tiered_cost(self):
        assert tiered_cost(60, [[50, 1.0], [None, 0.5]]) == pytest.approx(55)
        assert tiered_cost(0, [[None, 1.0]]) == 0

    def test_always_on_server_and_disk(self, book):
        q = quote(book, [{"type": "server", "instance_type": "t3.micro", "disk_gb": 20}])
        ec2, ebs = q["months"][0]["lines"]
        assert ec2["quantity"] == 744 and ec2["cost"] == pytest.approx(744 * 0.0104)
        assert ebs["cost"] == pytest.approx(20 * 0.08)

    def test_working_hours_schedule(self, book):
        q = quote(book, [{"type": "server", "instance_type": "t3.micro", "hours_per_day": 10,
                          "days_per_week": 5, "disk_gb": 0}])
        assert q["months"][0]["lines"][0]["quantity"] == pytest.approx(10 * 31 * 5 / 7)

    def test_part_month_prorates_storage_but_counts_real_hours(self, book):
        q = quote(book, [{"type": "server", "instance_type": "t3.micro", "disk_gb": 31}],
                  start="2027-01-10", end="2027-01-20")
        ec2, ebs = q["months"][0]["lines"]
        assert ec2["quantity"] == 11 * 24
        assert ebs["quantity"] == pytest.approx(31 * 11 / 31)

    def test_database_multi_az(self, book):
        q = quote(book, [{"type": "database", "instance_type": "db.t3.micro", "multi_az": True, "storage_gb": 20}])
        rds, storage = q["months"][0]["lines"]
        assert rds["rate"] == 0.034 and storage["rate"] == 0.23

    def test_lambda_free_tier_comes_first(self, book):
        q = quote(book, [{"type": "functions", "requests_per_month": 3_000_000, "duration_ms": 100, "memory_mb": 512}])
        req, compute = q["months"][0]["lines"]
        assert req["free"] == 1_000_000 and req["cost"] == pytest.approx(2_000_000 * 2e-7)
        assert compute["quantity"] == pytest.approx(150_000)       # 3M x 0.1 s x 0.5 GB
        assert compute["cost"] == 0                                 # inside the 400,000 GB-s allowance

    def test_data_transfer_first_100_gb_free(self, book):
        small = quote(book, [{"type": "transfer", "gb_per_month": 50}])
        assert small["totals"]["total"] == 0
        big = quote(book, [{"type": "transfer", "gb_per_month": 1100}])
        assert big["totals"]["subtotal"] == pytest.approx(1000 * 0.09)

    def test_s3_volume_tiers(self, book):
        q = quote(book, [{"type": "storage", "gb": 61440}])
        assert q["totals"]["subtotal"] == pytest.approx(51200 * 0.023 + 10240 * 0.022)

    def test_credits_pay_earliest_bills_then_tax(self, book):
        items = [{"type": "server", "instance_type": "m7i.large", "disk_gb": 0}]   # ~$75 a month
        q = quote(book, items, start="2027-01-01", end="2027-03-31", tax_rate=0.18,
                  account={"new_account": True, "credits": 100})
        jan, feb, mar = q["months"]
        assert jan["credits"] == pytest.approx(jan["subtotal"]) and jan["tax"] == 0
        assert feb["credits"] == pytest.approx(100 - jan["subtotal"])
        assert feb["tax"] == pytest.approx((feb["subtotal"] - feb["credits"]) * 0.18)
        assert mar["credits"] == 0
        assert q["totals"]["credits"] == pytest.approx(100)
        assert q["totals"]["before_credits"] == pytest.approx(q["totals"]["subtotal"] * 1.18)

    def test_currency_conversion(self, book):
        q = quote(book, [{"type": "server", "instance_type": "t3.micro"}], currency="INR")
        assert q["currency"]["code"] == "INR" and q["currency"]["rate"] == 90.0

    def test_prices_overall_live(self, book):
        q = quote(book, [{"type": "server", "instance_type": "t3.micro"}])
        assert q["prices"]["overall"] == "live"

    @pytest.mark.parametrize("change, message", [
        (dict(end="2026-12-01"), "before the start"),
        (dict(items=[]), "at least one service"),
        (dict(end="2030-06-01"), "up to 3 years"),
        (dict(items=[{"type": "server", "instance_type": "z99.mega"}]), "isn't priced"),
        (dict(items=[{"type": "server", "instance_type": "t3.micro", "count": 0}]), "Number of servers"),
        (dict(account={"new_account": True, "credits": 500}), "Credits"),
        (dict(tax_rate="lots"), "Tax rate must be a number"),
    ])
    def test_friendly_errors(self, book, change, message):
        req = dict(start="2027-01-01", end="2027-01-31", items=[{"type": "server", "instance_type": "t3.micro"}])
        req.update(change)
        with pytest.raises(QuoteError, match=message):
            build_quote(req, book, FX_RATES)


# ----------------------------------------------------------------------------- location
class TestLocation:
    def test_time_zone_gives_country(self):
        assert from_timezone("Asia/Kolkata")["country"] == "IN"
        assert from_timezone("Asia/Calcutta")["country"] == "IN"      # old alias still works

    def test_country_defaults(self):
        de = country_defaults("DE")
        assert de["currency"] == "EUR" and de["tax_rate"] == 0.19
        us = country_defaults("US")
        assert us["tax_rate"] == 0 and "state" in us["tax_note"]

    def test_recommended_region_skips_opt_in(self):
        loc = locate(tz="Asia/Kolkata")
        assert loc["regions"][0]["opt_in"] is True                     # Hyderabad is closest
        assert loc["recommended_region"]["code"] == "ap-south-1"      # Mumbai needs no opt-in

    def test_browser_coordinates_win_over_time_zone(self):
        loc = locate(tz="Europe/London", lat=53.35, lon=-6.26)         # Dublin
        assert loc["recommended_region"]["code"] == "eu-west-1"

    def test_distance(self):
        assert haversine_km(0, 0, 0, 1) == pytest.approx(111.2, abs=0.5)
        assert len(nearest_regions(40.7, -74.0, limit=3)) == 3


# ----------------------------------------------------------------------------- web API
class TestApi:
    @pytest.fixture
    def client(self, monkeypatch):
        from fastapi.testclient import TestClient
        from server.main import app
        monkeypatch.setattr(feeds, "_download", fake_aws)              # "AWS" answers from fixtures
        return TestClient(app)

    def test_page_and_assets(self, client):
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200

    def test_catalog(self, client):
        cat = client.get("/api/catalog", params={"region": "us-east-1"}).json()
        assert cat["ec2"]["Linux"][0]["type"] == "t3.micro"
        assert cat["sources"]["ec2:Linux"]["status"] == "live"
        assert "INR" in cat["currencies"]

    def test_quote_with_nearby_regions(self, client):
        body = dict(region="us-east-1", start="2027-01-01", end="2027-01-31", currency="EUR", tax_rate=0,
                    lat=38.9, lon=-77.0, compare=True, items=[{"type": "server", "instance_type": "t3.micro"}])
        q = client.post("/api/quote", json=body).json()
        assert q["region"]["code"] == "us-east-1" and q["currency"]["rate"] == 0.9
        codes = [r["code"] for r in q["nearby"]]
        assert "us-east-1" in codes and len(codes) >= 4

    def test_quote_error_is_readable(self, client):
        r = client.post("/api/quote", json=dict(region="us-east-1", start="2027-01-05", end="2027-01-01",
                                                items=[{"type": "server"}]))
        assert r.status_code == 422 and r.json()["error"] == "The end date is before the start date."

    def test_unknown_region(self, client):
        assert client.get("/api/catalog", params={"region": "mars-1"}).status_code == 404


# ----------------------------------------------------------------------------- PDF report
class TestReport:
    def test_money_formats(self):
        from server.report import money
        assert money(1234567.891, "INR", 1) == "₹12,34,567.89"          # Indian digit grouping
        assert money(1234.5, "EUR", 0.9) == "€1,111.05"
        assert money(10, "JPY", 150.4) == "¥1,504"                      # no decimals
        assert money(12, "CHF", 1) == "CHF 12.00"                       # no symbol known: code
        assert money(-5, "USD", 1) == "−$5.00"

    def test_setup_is_described_in_plain_words(self):
        from server.report import describe
        assert describe({"type": "server", "instance_type": "t3.micro", "hours_per_day": 10, "days_per_week": 5}) == \
            "1 × t3.micro Linux server, working hours (10 h, Monday to Friday), 20 GB gp3 disk each"
        assert "Multi-AZ" in describe({"type": "database", "instance_type": "db.t3.micro", "multi_az": True})

    @pytest.fixture
    def client(self, monkeypatch):
        from fastapi.testclient import TestClient
        from server.main import app
        monkeypatch.setattr(feeds, "_download", fake_aws)
        return TestClient(app)

    BODY = dict(region="us-east-1", start="2026-12-10", end="2027-02-28", currency="INR", tax_rate=0.18, tax_name="GST",
                account={"new_account": True, "credits": 100}, lat=38.9, lon=-77.0, compare=True,
                items=[{"type": "server", "instance_type": "m7i.large"}, {"type": "storage", "gb": 100},
                       {"type": "functions", "requests_per_month": 2_000_000}, {"type": "transfer", "gb_per_month": 300}],
                context={"place": "Washington, United States", "timezone": "America/New_York",
                         "link": "https://bill-planner.example/#q=abc", "method": "time zone"})

    def test_pdf_download(self, client):
        r = client.post("/api/report.pdf", json=self.BODY)
        assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
        assert r.headers["content-disposition"] == \
            'attachment; filename="aws-estimate-us-east-1-2026-12-10-to-2027-02-28.pdf"'
        assert r.content.startswith(b"%PDF-") and len(r.content) > 20_000

    def test_pdf_without_location_or_credits(self, client):
        body = dict(self.BODY, currency="USD", tax_rate=0, account={}, compare=False, context={})
        assert client.post("/api/report.pdf", json=body).content.startswith(b"%PDF-")

    def test_pdf_ignores_unsafe_links(self, client):
        body = dict(self.BODY, context={"link": "javascript:alert(1)"})
        assert b"javascript" not in client.post("/api/report.pdf", json=body).content

    def test_pdf_error_is_readable(self, client):
        r = client.post("/api/report.pdf", json=dict(self.BODY, end="2026-12-01"))
        assert r.status_code == 422 and "before the start" in r.json()["error"]


class TestDeploymentConfig:
    def test_vercel_points_at_the_website(self):
        import tomllib
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        cfg = tomllib.loads((root / "pyproject.toml").read_text())
        assert cfg["tool"]["vercel"]["entrypoint"] == "server.main:app"
        deps = " ".join(cfg["project"]["dependencies"])
        assert "fastapi" in deps and "fpdf2" in deps and "streamlit" not in deps
        assert (root / "uv.lock").exists()

    def test_cache_moves_to_tmp_on_vercel(self, monkeypatch):
        import importlib
        monkeypatch.setenv("VERCEL", "1")
        monkeypatch.delenv("PRICE_CACHE_DIR", raising=False)
        fresh = importlib.reload(feeds)
        try:
            assert "aws-bill-planner-cache" in str(fresh.CACHE_DIR) and "data" not in fresh.CACHE_DIR.parts[-2:]
        finally:
            monkeypatch.delenv("VERCEL")
            importlib.reload(feeds)

    def test_read_only_disk_keeps_the_download(self, monkeypatch, tmp_path):
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("x")                      # mkdir under a file fails like a read-only disk
        monkeypatch.setattr(feeds, "CACHE_DIR", blocker / "cache")
        data, info = feeds.fetch("ro", "https://x/ro", downloader=lambda u: {"fresh": True})
        assert info["status"] == "live" and data == {"fresh": True}

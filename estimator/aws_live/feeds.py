"""Fetch current AWS prices from AWS's public price files, cache them, and fall back safely.

Sources (no AWS account needed):
  * AWS pricing-page data (the JSON files aws.amazon.com/*/pricing pages render from):
      b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/...
        ec2/.../ec2-ondemand-without-sec-sel/<Location>/<OS>/index.json   EC2 On-Demand, one region
        ec2/USD/current/ebs.json                                          EBS volumes, all regions
        s3/USD/current/s3.json                                            S3 storage, all regions
        lambda/USD/current/lambda.json                                    Lambda, all regions
        rds/USD/current/rds-<engine>-ondemand.json                        RDS instances, all regions
        rds/USD/current/rds-storage.json                                  RDS storage, all regions
  * AWS Price List Bulk API (official): AWSDataTransfer/<region>/index.json for internet egress.
  * AWS locations file: region code <-> name.
  * Exchange rates: open.er-api.com (free, no key; daily).

Every value is sanity-checked. A component that cannot be fetched or parsed falls back to
the last good copy on disk, then to the saved snapshot in data/aws_saved_prices.json, and
the quote says which source each line came from.
"""
from __future__ import annotations

import gzip
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .regions import REGIONS

ROOT = Path(__file__).resolve().parent.parent.parent
# Downloaded price files. On Vercel (and other serverless hosts) only the temp folder is writable.
CACHE_DIR = Path(os.environ.get("PRICE_CACHE_DIR")
                 or (Path(tempfile.gettempdir()) / "aws-bill-planner-cache" if os.environ.get("VERCEL")
                     else ROOT / "data" / "cache"))
SAVED = ROOT / "data" / "aws_saved_prices.json"

BASE = "https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps"
URLS = {
    "ec2": BASE + "/ec2/USD/current/ec2-ondemand-without-sec-sel/{location}/{os}/index.json",
    "ebs": BASE + "/ec2/USD/current/ebs.json",
    "s3": BASE + "/s3/USD/current/s3.json",
    "lambda": BASE + "/lambda/USD/current/lambda.json",
    "rds-mysql": BASE + "/rds/USD/current/rds-mysql-ondemand.json",
    "rds-postgresql": BASE + "/rds/USD/current/rds-postgresql-ondemand.json",
    "rds-storage": BASE + "/rds/USD/current/rds-storage.json",
    "egress": "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSDataTransfer/current/{code}/index.json",
    "locations": "https://b0.p.awsstatic.com/locations/1.0/aws/current/locations.json",
    "fx": "https://open.er-api.com/v6/latest/USD",
}
TTL_SECONDS = 12 * 3600
TIMEOUT = 25
_LOCK = threading.Lock()
_MEMORY: dict[str, tuple[float, object, dict]] = {}
_OFFLINE_UNTIL = 0.0      # after a network failure, skip downloads briefly instead of waiting on timeouts
OFFLINE_BACKOFF = 120


class FeedUnavailable(RuntimeError):
    pass


# ----------------------------------------------------------------------------- transport
def _download(url: str) -> object:
    req = urllib.request.Request(url, headers={
        "Accept-Encoding": "gzip", "User-Agent": "aws-bill-planner/1.0 (+price estimate tool)",
        "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def _cache_path(key: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in key)
    return CACHE_DIR / f"{safe}.json"


def fetch(key: str, url: str, ttl: float = TTL_SECONDS, force: bool = False,
          downloader=None) -> tuple[object, dict]:
    """Return (data, info). info.status is 'live', 'cached' (fresh disk copy) or 'stale'."""
    downloader = downloader or _download
    now = time.time()
    with _LOCK:
        hit = _MEMORY.get(key)
    if hit and not force and now - hit[0] < ttl:
        return hit[1], dict(hit[2], status="cached")
    path = _cache_path(key)
    if path.exists() and not force:
        stored = json.loads(path.read_text(encoding="utf-8"))
        if now - stored["fetched_at"] < ttl:
            info = dict(url=url, fetched_at=stored["fetched_at"], status="cached")
            with _LOCK:
                _MEMORY[key] = (stored["fetched_at"], stored["data"], info)
            return stored["data"], info
    global _OFFLINE_UNTIL
    try:
        if downloader is _download and now < _OFFLINE_UNTIL:
            raise FeedUnavailable("offline (recent network failure)")
        data = downloader(url)
        info = dict(url=url, fetched_at=now, status="live")
        try:   # the disk copy is a bonus; a read-only disk must not throw away a good download
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"fetched_at": now, "url": url, "data": data}), encoding="utf-8")
        except OSError:
            pass
        with _LOCK:
            _MEMORY[key] = (now, data, info)
        return data, info
    except Exception as err:  # network down, blocked, HTTP error, bad JSON
        if isinstance(err, urllib.error.URLError) and not isinstance(err, urllib.error.HTTPError) \
                or isinstance(err, TimeoutError):
            _OFFLINE_UNTIL = time.time() + OFFLINE_BACKOFF
        if path.exists():
            stored = json.loads(path.read_text(encoding="utf-8"))
            return stored["data"], dict(url=url, fetched_at=stored["fetched_at"], status="stale",
                                        error=str(err)[:200])
        raise FeedUnavailable(f"{key}: {err}") from err


def published(data: object) -> str | None:
    if isinstance(data, dict):
        m = data.get("manifest") or {}
        return m.get("hawkFilePublicationDate") or data.get("publicationDate")
    return None


# ----------------------------------------------------------------------------- parsers
def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _in(v: float | None, lo: float, hi: float) -> float | None:
    return v if v is not None and lo <= v <= hi else None


def _gib(text: str) -> float | None:
    try:
        return float(str(text).split()[0].replace(",", ""))
    except (ValueError, IndexError):
        return None


def parse_ec2(data: dict, location: str) -> dict:
    out = {}
    for entry in (data.get("regions", {}).get(location) or {}).values():
        itype, price = entry.get("Instance Type"), _in(_num(entry.get("price")), 0.0005, 500)
        if itype and price:
            out[itype] = dict(hourly=price, vcpu=_num(entry.get("vCPU")), memory_gib=_gib(entry.get("Memory", "")),
                              family=entry.get("Instance Family", ""))
    return out


def _region(data: dict, location: str) -> dict:
    return data.get("regions", {}).get(location) or {}


def _price(region: dict, key: str, lo: float, hi: float) -> float | None:
    return _in(_num((region.get(key) or {}).get("price")), lo, hi)


def parse_ebs(data: dict, location: str) -> dict:
    r = _region(data, location)
    out = {"gp3": _price(r, "Storage General Purpose gp3 GB Mo", 0.03, 0.5),
           "gp2": _price(r, "Storage General Purpose gp2 GB Mo", 0.03, 0.5)}
    return {k: v for k, v in out.items() if v}


def parse_s3(data: dict, location: str) -> dict:
    r = _region(data, location)
    t1 = _price(r, "Standard Storage First 50 TB per GB Mo", 0.005, 0.2)
    t2 = _price(r, "Standard Storage Next 450 TB per GB Mo", 0.005, 0.2) or t1
    t3 = _price(r, "Standard Storage Over 500 TB per GB Mo", 0.005, 0.2) or t2
    out = {}
    if t1:
        out["standard"] = [[51200, t1], [460800, t2], [None, t3]]
    ia = _price(r, "Standard Infrequent Access Storage per GB-Mo", 0.002, 0.1)
    if ia:
        out["standard_ia"] = [[None, ia]]
    return out


def _entry_text(key: str, obj: dict) -> str:
    return " ".join([key] + [str(v) for v in obj.values() if isinstance(v, str)])


def parse_lambda(data: dict, location: str) -> dict:
    r = _region(data, location)
    out = {}
    req = _price(r, "Lambda Requests", 5e-8, 2e-6)
    dur_x86, dur_arm = [], []
    skip = ("Provisioned", "Edge", "SnapStart", "Ephemeral", "Storage", "Response", "Managed", "Tenant")
    for key, obj in r.items():
        if not isinstance(obj, dict):
            continue
        text = _entry_text(key, obj)
        price = _num(obj.get("price"))
        if req is None and "Request" in text and "ARM" not in text.upper() and not any(s in text for s in skip):
            req = _in(price, 5e-8, 2e-6) or req
        if "Duration" in text and not any(s in text for s in skip):
            is_arm = "ARM" in text.upper() or "arm64" in text
            (dur_arm if is_arm else dur_x86).append(price)
    if req:
        out["request"] = req
    x86 = [p for p in dur_x86 if _in(p, 4e-6, 6e-5)]
    arm = [p for p in dur_arm if _in(p, 3e-6, 5e-5)]
    if x86:
        out["gb_second_x86"] = max(x86)   # first (highest) tier applies to normal usage
    if arm:
        out["gb_second_arm"] = max(arm)
    return out


def parse_rds(data: dict, location: str) -> dict:
    """RDS files map descriptive 'sets' to regionless ids; each region lists those ids."""
    deployment = {}
    for set_name, ids in (data.get("sets") or {}).items():
        if "Database Instance" not in set_name or "readable standbys" in set_name:
            continue
        kind = "multi" if "Multi-AZ" in set_name else "single" if "Single-AZ" in set_name else None
        if kind:
            for i in ids:
                deployment.setdefault(i, kind)
    out: dict[str, dict] = {}
    for key, entry in _region(data, location).items():
        if not isinstance(entry, dict):
            continue
        itype = entry.get("Instance Type")
        kind = deployment.get(key)
        dep = str(entry.get("Deployment Option", ""))
        if not kind and dep:
            kind = "multi" if dep == "Multi-AZ" else "single" if dep == "Single-AZ" else None
        price = _in(_num(entry.get("price")), 0.001, 500)
        if itype and kind and price:
            out.setdefault(itype, {})[kind] = price
    return out


def parse_rds_storage(data: dict, location: str) -> dict:
    r = _region(data, location)
    out = {
        "gp3": {"single": _price(r, "Database Storage Single AZ General Purpose-GP3", 0.03, 0.6),
                "multi": _price(r, "Database Storage Multi AZ General Purpose-GP3", 0.06, 1.2)},
        "gp2": {"single": _price(r, "Database Storage Single AZ General Purpose", 0.03, 0.6),
                "multi": _price(r, "Database Storage Multi AZ General Purpose", 0.06, 1.2)},
    }
    return {k: v for k, v in out.items() if v["single"] and v["multi"]}


def parse_egress(data: dict) -> list | None:
    """AWS Price List Bulk API (AWSDataTransfer, one region): tiers for data out to the internet."""
    products = data.get("products", {})
    skus = [sku for sku, p in products.items()
            if p.get("attributes", {}).get("transferType") == "AWS Outbound"
            and p.get("attributes", {}).get("toLocation") == "External"]
    for sku in skus:
        for term in (data.get("terms", {}).get("OnDemand", {}).get(sku) or {}).values():
            tiers = []
            for dim in term.get("priceDimensions", {}).values():
                begin = _num(dim.get("beginRange")) or 0.0
                end = dim.get("endRange")
                price = _num((dim.get("pricePerUnit") or {}).get("USD"))
                if price is None:
                    continue
                tiers.append((begin, None if end in (None, "Inf") else _num(end), price))
            tiers.sort()
            paid = [t for t in tiers if t[2] > 0]   # the 100 GB free allowance is applied separately
            if paid and all(_in(t[2], 0.01, 0.4) for t in paid):
                out, start = [], paid[0][0]
                for b, e, p in paid:
                    out.append([None if e is None else e - max(b, start), p])
                    start = e if e is not None else start
                out[-1][0] = None
                return out
    return None


def parse_locations(data: dict) -> dict:
    return {v["code"]: v["name"] for v in (data or {}).values()
            if isinstance(v, dict) and v.get("type") == "AWS Region" and v.get("code")}


# ----------------------------------------------------------------------------- price book
@dataclass
class PriceBook:
    region: str
    location: str
    ec2: dict = field(default_factory=dict)            # os -> {type: {...}}
    ebs: dict = field(default_factory=dict)
    s3: dict = field(default_factory=dict)
    lambda_: dict = field(default_factory=dict)
    rds: dict = field(default_factory=dict)            # engine -> {type: {single, multi}}
    rds_storage: dict = field(default_factory=dict)
    egress: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)        # component -> {status, published, url, note}

    def to_dict(self) -> dict:
        d = asdict(self)
        d["lambda"] = d.pop("lambda_")
        return d


def _saved() -> dict:
    return json.loads(SAVED.read_text(encoding="utf-8"))


def _fallback(book: PriceBook, component: str, attr: str, extra_key: str | None, reason: str) -> None:
    saved = _saved()
    reg = saved["regions"].get(book.region)
    same = reg is not None
    reg = reg or saved["regions"]["us-east-1"]
    value = reg.get(component) if extra_key is None else reg.get(component, {}).get(extra_key)
    if value is None:
        return
    target = getattr(book, attr)
    if extra_key is None:
        setattr(book, attr, value)
    else:
        target[extra_key] = value
    note = "" if same else "Saved US East (N. Virginia) price used as a stand-in for this region."
    book.sources[component if extra_key is None else f"{component}:{extra_key}"] = dict(
        status="saved", published=saved["snapshot"], url="", note=note, reason=reason)


def _record(book: PriceBook, name: str, info: dict, data: object) -> None:
    book.sources[name] = dict(status=info["status"], published=published(data), url=info["url"],
                              fetched_at=info["fetched_at"], note="")


_BOOKS: dict[tuple, tuple[float, "PriceBook"]] = {}
BOOK_TTL = 600


def get_pricebook(region: str, oses=("Linux",), engines=("mysql", "postgresql"),
                  force: bool = False, downloader=None) -> PriceBook:
    """Assemble one region's prices, component by component, each with its own source.

    Components are fetched in parallel; any that fail fall back independently.
    """
    if region not in REGIONS:
        raise ValueError(f"unknown region {region}")
    ck = (region, tuple(oses), tuple(engines))
    hit = _BOOKS.get(ck)
    if hit and not force and downloader is None and time.time() - hit[0] < BOOK_TTL:
        return hit[1]
    location = region_names(downloader=downloader).get(region, REGIONS[region][0])
    book = PriceBook(region=region, location=location)

    jobs = []   # (component, cache_key, url, parser, attr, subkey)
    for os_name in oses:   # EC2 files are per region and OS, so the cache key carries both
        jobs.append(("ec2", f"ec2-{region}-{os_name}",
                     URLS["ec2"].format(location=urllib.parse.quote(location), os=os_name),
                     lambda d: parse_ec2(d, location), "ec2", os_name))
    jobs.append(("ebs", "ebs", URLS["ebs"], lambda d: parse_ebs(d, location), "ebs", None))
    jobs.append(("s3", "s3", URLS["s3"], lambda d: parse_s3(d, location), "s3", None))
    jobs.append(("lambda", "lambda", URLS["lambda"], lambda d: parse_lambda(d, location), "lambda_", None))
    for engine in engines:
        jobs.append(("rds", f"rds-{engine}", URLS[f"rds-{engine}"], lambda d: parse_rds(d, location), "rds", engine))
    jobs.append(("rds-storage", "rds-storage", URLS["rds-storage"],
                 lambda d: parse_rds_storage(d, location), "rds_storage", None))
    jobs.append(("egress", f"egress-{region}", URLS["egress"].format(code=region), parse_egress, "egress", None))

    def run(job):
        component, cache_key, url, parse, attr, subkey = job
        try:
            data, info = fetch(cache_key, url, force=force, downloader=downloader)
            parsed = parse(data)
            if not parsed:
                raise ValueError("no usable prices for this region in the file")
            return job, parsed, info, data, None
        except Exception as err:
            return job, None, None, None, err

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, jobs))
    for (component, _, _, _, attr, subkey), parsed, info, data, err in results:
        if err is None:
            if subkey is None:
                setattr(book, attr, parsed)
            else:
                getattr(book, attr)[subkey] = parsed
            _record(book, component if subkey is None else f"{component}:{subkey}", info, data)
        else:
            _fallback(book, component, attr, subkey, str(err)[:160])
    if downloader is None:
        _BOOKS[ck] = (time.time(), book)
    return book


def region_names(downloader=None) -> dict:
    try:
        data, _ = fetch("locations", URLS["locations"], ttl=7 * 24 * 3600, downloader=downloader)
        names = parse_locations(data)
        return names or {}
    except Exception:
        return {}


# ----------------------------------------------------------------------------- exchange rates
def exchange_rates(downloader=None) -> dict:
    """USD -> currency rates. Live daily rates when reachable, otherwise the saved set."""
    try:
        data, info = fetch("fx", URLS["fx"], ttl=6 * 3600, downloader=downloader)
        if data.get("result") == "success" and data.get("rates"):
            return dict(rates=data["rates"], status=info["status"], updated=data.get("time_last_update_utc"),
                        provider="ExchangeRate-API (open.er-api.com)")
    except Exception:
        pass
    saved = _saved()["fx"]
    return dict(rates=saved["rates"], status="saved", updated=saved["updated"], provider=saved["provider"])

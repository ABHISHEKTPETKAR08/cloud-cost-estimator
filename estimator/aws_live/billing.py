"""Turn "what I'll run, and for how long" into the bills AWS would send, month by month.

AWS bills per calendar month, so a project from 10 Dec to 28 Feb produces three bills:
a part-month for December, a full January and most of February. For each month:

  servers / databases   hours = count x hours-per-day x active days x (days-per-week / 7)
  disks, DB storage     GB-months = GB x (days provisioned / days in month)   [billed even while stopped]
  S3 storage            GB-months, priced on S3's volume tiers across all buckets
  Lambda                requests and GB-seconds, after the monthly Always Free allowance
  data transfer out     GB, after the 100 GB/month Always Free allowance, on AWS's tiers

Free usage is subtracted before anything is priced. New-account credits are taken off
the earliest bills, then tax is added on what is left.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

from .feeds import PriceBook

ALWAYS_FREE = {"lambda_requests": 1_000_000, "lambda_gb_seconds": 400_000, "egress_gb": 100}
NEW_ACCOUNT = {"default_credits": 100, "max_credits": 200, "valid_months": 12}
MAX_DAYS = 3 * 366
SERVICE_NAMES = {"EC2": "Virtual servers (EC2)", "EBS": "Server disks (EBS)", "RDS": "Databases (RDS)",
                 "RDS storage": "Database storage (RDS)", "S3": "File storage (S3)",
                 "Lambda": "Functions (Lambda)", "Data transfer": "Data transfer out"}


class QuoteError(ValueError):
    """A problem with the visitor's inputs, phrased so it can be shown to them as-is."""


def tiered_cost(qty: float, tiers: list) -> float:
    cost, left = 0.0, max(qty, 0.0)
    for size, price in tiers:
        if left <= 0:
            break
        take = left if size is None else min(left, size)
        cost += take * price
        left -= take
    return cost


def billing_months(start: date, end: date) -> list[dict]:
    """Calendar months touched by [start, end] (inclusive), with active days in each."""
    out, cur = [], date(start.year, start.month, 1)
    while cur <= end:
        dim = calendar.monthrange(cur.year, cur.month)[1]
        m_end = cur + timedelta(days=dim - 1)
        a, b = max(cur, start), min(m_end, end)
        out.append(dict(label=cur.strftime("%b %Y"), start=a.isoformat(), end=b.isoformat(),
                        active_days=(b - a).days + 1, days_in_month=dim))
        cur = m_end + timedelta(days=1)
    return out


def _f(item: dict, key: str, default, lo=None, hi=None, label=None) -> float:
    v = item.get(key, default)
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise QuoteError(f"{label or key} must be a number.")
    if lo is not None and v < lo or hi is not None and v > hi:
        rng = f"between {lo:g} and {hi:g}" if hi is not None else f"at least {lo:g}"
        raise QuoteError(f"{label or key} must be {rng}.")
    return v


def _source(book: PriceBook, component: str) -> str:
    s = book.sources.get(component) or {}
    return s.get("status", "saved")


def _line(service, item, detail, qty, unit, rate, rate_unit, cost, source, free=0.0):
    return dict(service=service, item=item, detail=detail, quantity=qty, unit=unit, free=free,
                rate=rate, rate_unit=rate_unit, cost=cost, source=source)


def build_quote(req: dict, book: PriceBook, fx: dict | None = None) -> dict:
    try:
        start = date.fromisoformat(req["start"])
        end = date.fromisoformat(req["end"])
    except (KeyError, ValueError):
        raise QuoteError("Choose a start date and an end date.")
    if end < start:
        raise QuoteError("The end date is before the start date.")
    days = (end - start).days + 1
    if days > MAX_DAYS:
        raise QuoteError("Quotes can cover up to 3 years. Shorten the dates.")
    items = req.get("items") or []
    if not items:
        raise QuoteError("Add at least one service to price.")

    months = billing_months(start, end)
    for m in months:
        m["lines"] = []

    servers = [i for i in items if i.get("type") == "server"]
    databases = [i for i in items if i.get("type") == "database"]
    storages = [i for i in items if i.get("type") == "storage"]
    functions = [i for i in items if i.get("type") == "functions"]
    transfers = [i for i in items if i.get("type") == "transfer"]

    for m in months:
        frac = m["active_days"] / m["days_in_month"]
        d = m["active_days"]

        for it in servers:
            os_name = it.get("os", "Linux")
            itype = it.get("instance_type", "")
            catalog = book.ec2.get(os_name) or {}
            if itype not in catalog:
                raise QuoteError(f"{itype or 'That server size'} isn't priced for {os_name} in {book.location}. "
                                 "Pick another size or region.")
            count = int(_f(it, "count", 1, 1, 1000, "Number of servers"))
            hpd = _f(it, "hours_per_day", 24, 0, 24, "Hours per day")
            dpw = _f(it, "days_per_week", 7, 0, 7, "Days per week")
            hours = count * hpd * d * dpw / 7
            rate = catalog[itype]["hourly"]
            when = "always on" if hpd == 24 and dpw == 7 else f"{hpd:g} h/day, {dpw:g} days/week"
            m["lines"].append(_line("EC2", f"{count} × {itype} ({os_name})", when, hours, "hours",
                                    rate, "per hour", hours * rate, _source(book, f"ec2:{os_name}")))
            disk = _f(it, "disk_gb", 20, 0, 64000, "Disk size")
            if disk > 0:
                dtype = it.get("disk_type", "gp3")
                if dtype not in book.ebs:
                    raise QuoteError(f"{dtype} disks aren't priced for {book.location}.")
                gbm = disk * count * frac
                m["lines"].append(_line("EBS", f"{count} × {disk:g} GB {dtype} disk",
                                        "billed for every day it exists, even while the server is stopped",
                                        gbm, "GB-months", book.ebs[dtype], "per GB-month", gbm * book.ebs[dtype],
                                        _source(book, "ebs")))

        for it in databases:
            engine = it.get("engine", "mysql")
            itype = it.get("instance_type", "")
            catalog = book.rds.get(engine) or {}
            multi = bool(it.get("multi_az", False))
            kind = "multi" if multi else "single"
            if itype not in catalog or kind not in catalog[itype]:
                raise QuoteError(f"{itype or 'That database size'} isn't priced for "
                                 f"{'Multi-AZ ' if multi else ''}{engine} in {book.location}.")
            count = int(_f(it, "count", 1, 1, 100, "Number of databases"))
            hpd = _f(it, "hours_per_day", 24, 0, 24, "Database hours per day")
            dpw = _f(it, "days_per_week", 7, 0, 7, "Database days per week")
            hours = count * hpd * d * dpw / 7
            rate = catalog[itype][kind]
            label = "MySQL" if engine == "mysql" else "PostgreSQL"
            when = ("always on" if hpd == 24 and dpw == 7 else f"{hpd:g} h/day, {dpw:g} days/week")
            m["lines"].append(_line("RDS", f"{count} × {itype} {label}{', Multi-AZ' if multi else ''}", when,
                                    hours, "hours", rate, "per hour", hours * rate, _source(book, f"rds:{engine}")))
            gb = _f(it, "storage_gb", 20, 20, 64000, "Database storage")
            stype = it.get("storage_type", "gp3")
            srate = (book.rds_storage.get(stype) or {}).get(kind)
            if srate is None:
                raise QuoteError(f"{stype} database storage isn't priced for {book.location}.")
            gbm = gb * count * frac
            m["lines"].append(_line("RDS storage", f"{count} × {gb:g} GB {stype}{' (Multi-AZ)' if multi else ''}",
                                    "billed while the database exists", gbm, "GB-months", srate,
                                    "per GB-month", gbm * srate, _source(book, "rds-storage")))

        by_class: dict[str, float] = {}
        for it in storages:
            cls = it.get("storage_class", "standard")
            if cls not in book.s3:
                raise QuoteError(f"That S3 storage class isn't priced for {book.location}.")
            by_class[cls] = by_class.get(cls, 0.0) + _f(it, "gb", 0, 0, 10_000_000, "Storage size") * frac
        for cls, gbm in by_class.items():
            tiers = book.s3[cls]
            name = "S3 Standard" if cls == "standard" else "S3 Standard-Infrequent Access"
            m["lines"].append(_line("S3", name, "average stored this month", gbm, "GB-months", tiers[0][1],
                                    "per GB-month" + (" (lower above 50 TB)" if len(tiers) > 1 else ""),
                                    tiered_cost(gbm, tiers), _source(book, "s3")))

        if functions:
            req_total = gbs_x86 = gbs_arm = 0.0
            for it in functions:
                n = _f(it, "requests_per_month", 0, 0, 1e12, "Requests per month") * frac
                ms = _f(it, "duration_ms", 100, 1, 900_000, "Average run time")
                mb = _f(it, "memory_mb", 512, 128, 10240, "Memory")
                gbs = n * ms / 1000 * mb / 1024
                req_total += n
                if it.get("arch") == "arm":
                    gbs_arm += gbs
                else:
                    gbs_x86 += gbs
            lam = book.lambda_
            free_req = min(req_total, ALWAYS_FREE["lambda_requests"])
            m["lines"].append(_line("Lambda", "Requests", "first 1M each month are free", req_total, "requests",
                                    lam["request"], "per request", (req_total - free_req) * lam["request"],
                                    _source(book, "lambda"), free=free_req))
            free_gbs = ALWAYS_FREE["lambda_gb_seconds"]
            for arch, gbs, key in (("x86", gbs_x86, "gb_second_x86"), ("Arm", gbs_arm, "gb_second_arm")):
                if gbs <= 0:
                    continue
                used_free = min(gbs, free_gbs)
                free_gbs -= used_free
                rate = lam.get(key) or lam["gb_second_x86"]
                m["lines"].append(_line("Lambda", f"Compute time ({arch})", "first 400,000 GB-seconds each month are free",
                                        gbs, "GB-seconds", rate, "per GB-second", (gbs - used_free) * rate,
                                        _source(book, "lambda"), free=used_free))

        if transfers:
            gb = sum(_f(it, "gb_per_month", 0, 0, 1e9, "Data transfer") for it in transfers) * frac
            free = min(gb, ALWAYS_FREE["egress_gb"])
            m["lines"].append(_line("Data transfer", "Data sent out to the internet", "first 100 GB each month are free",
                                    gb, "GB", book.egress[0][1], "per GB" + (" (lower above 10 TB)" if len(book.egress) > 1 else ""),
                                    tiered_cost(gb - free, book.egress), _source(book, "egress"), free=free))

        m["subtotal"] = sum(l["cost"] for l in m["lines"])

    # New-account credits come off the earliest bills, within their validity window
    acct = req.get("account") or {}
    credits_left = 0.0
    if acct.get("new_account"):
        credits_left = _f(acct, "credits", NEW_ACCOUNT["default_credits"], 0, NEW_ACCOUNT["max_credits"], "Credits")
    tax_rate = _f(req, "tax_rate", 0, 0, 0.5, "Tax rate")
    for i, m in enumerate(months):
        use = min(credits_left, m["subtotal"]) if i < NEW_ACCOUNT["valid_months"] else 0.0
        credits_left -= use
        m["credits"] = use
        m["tax"] = (m["subtotal"] - use) * tax_rate
        m["total"] = m["subtotal"] - use + m["tax"]

    by_service: dict[str, float] = {}
    for m in months:
        for l in m["lines"]:
            by_service[SERVICE_NAMES[l["service"]]] = by_service.get(SERVICE_NAMES[l["service"]], 0.0) + l["cost"]
    totals = dict(subtotal=sum(m["subtotal"] for m in months), credits=sum(m["credits"] for m in months),
                  tax=sum(m["tax"] for m in months), total=sum(m["total"] for m in months))
    totals["per_day"] = totals["total"] / days
    totals["per_30_days"] = totals["total"] / days * 30
    # What the usage itself costs, ignoring credits: the run rate once credits are gone
    totals["before_credits"] = totals["subtotal"] * (1 + tax_rate)
    totals["usage_per_30_days"] = totals["before_credits"] / days * 30

    currency = (req.get("currency") or "USD").upper()
    rate = 1.0
    fx_note = ""
    if currency != "USD":
        rates = (fx or {}).get("rates", {})
        if currency in rates:
            rate = float(rates[currency])
        else:
            fx_note = f"No exchange rate for {currency}; showing US dollars."
            currency = "USD"

    sources = {k: v for k, v in book.sources.items()}
    statuses = {v.get("status") for v in sources.values()}
    return dict(
        region=dict(code=book.region, name=book.location),
        period=dict(start=start.isoformat(), end=end.isoformat(), days=days, months=len(months)),
        months=months, totals=totals, by_service=by_service,
        currency=dict(code=currency, rate=rate, note=fx_note,
                      updated=(fx or {}).get("updated"), provider=(fx or {}).get("provider"),
                      status=(fx or {}).get("status")),
        tax=dict(rate=tax_rate, name=req.get("tax_name") or "tax"),
        credits_unused=credits_left,
        prices=dict(sources=sources,
                    overall="live" if statuses <= {"live", "cached"} else "mixed" if statuses & {"live", "cached"} else "saved"),
    )

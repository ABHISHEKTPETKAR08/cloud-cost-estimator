"""Web server for the AWS Bill Planner.

Run:   uvicorn server.main:app --port 8000      then open http://localhost:8000
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from estimator.aws_live import feeds
from estimator.aws_live.billing import ALWAYS_FREE, NEW_ACCOUNT, QuoteError, build_quote
from estimator.aws_live.location import countries, country_defaults, locate
from estimator.aws_live.regions import REGIONS, nearest_regions, region_list
from server.report import build_pdf, filename

WEB = Path(__file__).resolve().parent.parent / "web"
OSES = ("Linux", "Windows")
POPULAR = ("t3", "t3a", "t4g", "m7i", "m7g", "m8i", "c7i", "c7g", "r7i", "r7g", "m5", "c5", "r5", "t2")

app = FastAPI(title="AWS Bill Planner", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=WEB), name="static")


def _book(region: str, force: bool = False):
    if region not in REGIONS:
        raise HTTPException(404, f"Unknown region {region}.")
    return feeds.get_pricebook(region, oses=OSES, force=force)


def _size_key(t: str) -> tuple:
    fam, _, size = t.partition(".")
    order = ["nano", "micro", "small", "medium", "large", "xlarge"]
    if size in order:
        rank = order.index(size)
    elif size.endswith("xlarge") and size[:-6].isdigit():
        rank = 5 + int(size[:-6])
    else:
        rank = 999
    popular = POPULAR.index(fam) if fam in POPULAR else len(POPULAR)
    return popular, fam, rank, size


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/locate")
def api_locate(tz: str | None = None, lat: float | None = Query(None, ge=-90, le=90),
               lon: float | None = Query(None, ge=-180, le=180), country: str | None = None):
    return locate(tz=tz, lat=lat, lon=lon, country=country)


@app.get("/api/countries")
def api_countries():
    return countries()


@app.get("/api/country/{code}")
def api_country(code: str):
    return country_defaults(code.upper())


@app.get("/api/regions")
def api_regions():
    return region_list()


@app.get("/api/catalog")
def api_catalog(region: str = "us-east-1"):
    book = _book(region)
    ec2 = {os_name: [dict(type=t, **spec) for t, spec in sorted(types.items(), key=lambda kv: _size_key(kv[0]))]
           for os_name, types in book.ec2.items()}
    rds = {eng: [dict(type=t, **p) for t, p in sorted(types.items(), key=lambda kv: _size_key(kv[0][3:]))]
           for eng, types in book.rds.items()}
    fx = feeds.exchange_rates()
    return dict(region=region, location=book.location, ec2=ec2, rds=rds,
                disk_types=sorted(book.ebs), rds_storage_types=sorted(book.rds_storage),
                storage_classes=sorted(book.s3), sources=book.sources,
                currencies=sorted(fx["rates"]), fx=dict(status=fx["status"], updated=fx["updated"],
                                                        provider=fx["provider"]),
                always_free=ALWAYS_FREE, new_account=NEW_ACCOUNT)


def _quote(req: dict) -> dict:
    """Price a request; raises QuoteError with a message meant for the visitor."""
    region = req.get("region", "us-east-1")
    book = _book(region)
    fx = feeds.exchange_rates()
    quote = build_quote(req, book, fx)

    # Same setup in the regions nearest the visitor, so they can see the trade-off
    if req.get("compare") and req.get("lat") is not None and req.get("lon") is not None:
        near = [r for r in nearest_regions(float(req["lat"]), float(req["lon"]), limit=4)]
        if region not in [r["code"] for r in near]:
            near.append(dict(code=region, name=book.location, opt_in=REGIONS[region][3], distance_km=None))

        def price(r):
            try:
                b = book if r["code"] == region else feeds.get_pricebook(r["code"], oses=OSES)
                q = build_quote(dict(req, region=r["code"]), b, fx)
                same = all(s.get("note", "") == "" for s in b.sources.values())
                return dict(r, total=q["totals"]["total"], subtotal=q["totals"]["subtotal"],
                            before_credits=q["totals"]["before_credits"],
                            prices=q["prices"]["overall"], own_prices=same)
            except Exception as err:   # e.g. a size not offered there
                return dict(r, total=None, error=str(err)[:140])

        with ThreadPoolExecutor(max_workers=4) as pool:
            quote["nearby"] = list(pool.map(price, near))
    return quote


@app.post("/api/quote")
def api_quote(req: dict = Body(...)):
    try:
        return _quote(req)
    except QuoteError as err:
        return JSONResponse({"error": str(err)}, status_code=422)


@app.post("/api/report.pdf")
def api_report(req: dict = Body(...)):
    """The same estimate as a PDF file, sent as a download."""
    try:
        quote = _quote(req)
    except QuoteError as err:
        return JSONResponse({"error": str(err)}, status_code=422)
    raw = req.get("context") or {}
    context = {k: str(raw[k])[:120] for k in ("place", "country_name", "timezone", "method") if raw.get(k)}
    link = str(raw.get("link") or "")
    if link.startswith(("https://", "http://")) and len(link) < 8000:
        context["link"] = link
    pdf = build_pdf(quote, req, context)
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{filename(quote)}"', "Cache-Control": "no-store"})


@app.post("/api/refresh")
def api_refresh(region: str = "us-east-1"):
    book = _book(region, force=True)
    return dict(region=region, sources=book.sources)


@app.get("/api/health")
def health():
    return {"ok": True}

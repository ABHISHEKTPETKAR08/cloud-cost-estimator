"""Where is the visitor? Time zone (or browser coordinates) -> country, currency, tax default, nearest region.

Nothing here identifies a person. The browser's time zone is enough for a country and a
rough location. Precise coordinates are used only if the visitor clicks "Use my exact
location" and the browser asks them first. The server does not store them.
"""
from __future__ import annotations

import json
from pathlib import Path

from .regions import nearest_regions

DATA = Path(__file__).resolve().parent.parent.parent / "data"
_TZ = json.loads((DATA / "timezones.json").read_text(encoding="utf-8"))

# Standard VAT/GST rates that AWS adds for customers billed in these countries.
# These are defaults the visitor can edit; local rules (and business tax IDs) can change them.
TAX = {
    "IN": (0.18, "GST"), "GB": (0.20, "VAT"), "DE": (0.19, "VAT"), "FR": (0.20, "VAT"),
    "IT": (0.22, "VAT"), "ES": (0.21, "VAT"), "NL": (0.21, "VAT"), "IE": (0.23, "VAT"),
    "BE": (0.21, "VAT"), "AT": (0.20, "VAT"), "PT": (0.23, "VAT"), "SE": (0.25, "VAT"),
    "DK": (0.25, "VAT"), "NO": (0.25, "VAT"), "PL": (0.23, "VAT"), "CH": (0.081, "VAT"),
    "JP": (0.10, "consumption tax"), "AU": (0.10, "GST"), "NZ": (0.15, "GST"),
    "SG": (0.09, "GST"), "ZA": (0.15, "VAT"), "AE": (0.05, "VAT"), "SA": (0.15, "VAT"),
    "KR": (0.10, "VAT"), "MX": (0.16, "IVA"), "CA": (0.05, "GST"),
}
TAX_NOTES = {
    "US": "AWS adds state sales tax in many US states. Enter your state's rate if it applies.",
    "CA": "5% GST shown. Provinces with HST or PST charge more.",
    "IN": "Accounts in India are billed by AWS India in rupees with 18% GST.",
}

CURRENCY = {
    "US": "USD", "IN": "INR", "GB": "GBP", "JP": "JPY", "AU": "AUD", "NZ": "NZD", "SG": "SGD",
    "CA": "CAD", "CH": "CHF", "SE": "SEK", "NO": "NOK", "DK": "DKK", "PL": "PLN", "CZ": "CZK",
    "HU": "HUF", "RO": "RON", "ZA": "ZAR", "AE": "AED", "SA": "SAR", "IL": "ILS", "TR": "TRY",
    "KR": "KRW", "CN": "CNY", "HK": "HKD", "TW": "TWD", "MY": "MYR", "ID": "IDR", "TH": "THB",
    "PH": "PHP", "VN": "VND", "PK": "PKR", "BD": "BDT", "LK": "LKR", "NP": "NPR", "NG": "NGN",
    "KE": "KES", "EG": "EGP", "MA": "MAD", "BR": "BRL", "MX": "MXN", "AR": "ARS", "CL": "CLP",
    "CO": "COP", "PE": "PEN",
}
EURO = {"DE", "FR", "IT", "ES", "NL", "IE", "BE", "AT", "PT", "FI", "GR", "SK", "SI", "LU",
        "LT", "LV", "EE", "MT", "CY", "HR"}


def country_name(code: str) -> str:
    return _TZ["countries"].get(code, code)


def from_timezone(tz: str | None) -> dict | None:
    if not tz:
        return None
    tz = _TZ["aliases"].get(tz, tz)
    z = _TZ["zones"].get(tz)
    return dict(timezone=tz, **z) if z else None


def country_defaults(country: str) -> dict:
    currency = "EUR" if country in EURO else CURRENCY.get(country, "USD")
    rate, name = TAX.get(country, (0.0, "tax"))
    return dict(country=country, country_name=country_name(country), currency=currency,
                tax_rate=rate, tax_name=name, tax_note=TAX_NOTES.get(country, ""))


def locate(tz: str | None = None, lat: float | None = None, lon: float | None = None,
           country: str | None = None) -> dict:
    """Best guess of where the visitor is, plus the AWS regions closest to them."""
    zone = from_timezone(tz)
    method = "default"
    if lat is not None and lon is not None:
        method = "browser location"
    elif zone:
        lat, lon, method = zone["lat"], zone["lon"], "time zone"
    else:
        lat, lon = 39.04, -77.49  # fall back to US East
    country = (country or (zone or {}).get("country") or "US").upper()
    out = country_defaults(country)
    out.update(method=method, timezone=(zone or {}).get("timezone", tz), lat=lat, lon=lon,
               place=(zone or {}).get("timezone", "").split("/")[-1].replace("_", " ") if zone else "",
               regions=nearest_regions(lat, lon, limit=4))
    out["recommended_region"] = next((r for r in out["regions"] if not r["opt_in"]), out["regions"][0])
    return out


def countries() -> list[dict]:
    return sorted(({"code": c, "name": n} for c, n in _TZ["countries"].items()), key=lambda r: r["name"])

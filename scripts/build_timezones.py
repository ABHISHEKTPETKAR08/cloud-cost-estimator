"""Build data/timezones.json from the system IANA tz database.

Each browser reports its time zone (e.g. "Asia/Kolkata") without asking permission.
This table turns that into a country and approximate coordinates, which is enough
to pick the nearest AWS region, a currency and a tax default.

Usage:  python scripts/build_timezones.py [/usr/share/zoneinfo]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ZONEINFO = Path(sys.argv[1] if len(sys.argv) > 1 else "/usr/share/zoneinfo")
OUT = Path(__file__).resolve().parent.parent / "data" / "timezones.json"


def iso6709(coord: str) -> tuple[float, float]:
    """'+1900+07250' or '+404251-0740023' -> (lat, lon) in degrees."""
    m = re.fullmatch(r"([+-])(\d{2})(\d{2})(\d{2})?([+-])(\d{3})(\d{2})(\d{2})?", coord)
    if not m:
        raise ValueError(coord)
    sa, da, ma, sa_s, so, do, mo, so_s = m.groups()
    lat = int(da) + int(ma) / 60 + (int(sa_s) / 3600 if sa_s else 0)
    lon = int(do) + int(mo) / 60 + (int(so_s) / 3600 if so_s else 0)
    return round(lat if sa == "+" else -lat, 3), round(lon if so == "+" else -lon, 3)


def main() -> None:
    countries = {}
    for line in (ZONEINFO / "iso3166.tab").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            code, name = line.split("\t")[:2]
            countries[code] = name

    zones = {}
    for line in (ZONEINFO / "zone1970.tab").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        codes, coord, tz = parts[0].split(","), parts[1], parts[2]
        lat, lon = iso6709(coord)
        zones[tz] = {"country": codes[0], "lat": lat, "lon": lon}

    # Old names that browsers still report (e.g. Chrome's "Asia/Calcutta")
    aliases = {}
    zi = ZONEINFO / "tzdata.zi"
    if zi.exists():
        for line in zi.read_text(encoding="utf-8").splitlines():
            if line.startswith("L "):
                _, target, alias = line.split()[:3]
                if target in zones:
                    aliases[alias] = target

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"countries": countries, "zones": zones, "aliases": aliases},
                              separators=(",", ":"), sort_keys=True), encoding="utf-8")
    print(f"wrote {OUT}: {len(zones)} zones, {len(aliases)} aliases, {len(countries)} countries")


if __name__ == "__main__":
    main()

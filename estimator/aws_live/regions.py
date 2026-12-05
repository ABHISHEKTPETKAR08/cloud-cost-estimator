"""AWS commercial regions: pricing location name, approximate coordinates, opt-in status.

Names match the "Location" used in AWS price files. When AWS's public locations
file can be fetched, its names take precedence (see feeds.region_names()).
Coordinates are the approximate metro area of each region, used only to find
the region nearest to the visitor.
"""
from __future__ import annotations

import math

# code: (pricing location name, lat, lon, opt_in_required)
REGIONS: dict[str, tuple[str, float, float, bool]] = {
    "us-east-1": ("US East (N. Virginia)", 39.04, -77.49, False),
    "us-east-2": ("US East (Ohio)", 39.96, -83.00, False),
    "us-west-1": ("US West (N. California)", 37.35, -121.96, False),
    "us-west-2": ("US West (Oregon)", 45.84, -119.70, False),
    "ca-central-1": ("Canada (Central)", 45.50, -73.57, False),
    "ca-west-1": ("Canada West (Calgary)", 51.05, -114.07, True),
    "mx-central-1": ("Mexico (Central)", 20.59, -100.39, True),
    "sa-east-1": ("South America (Sao Paulo)", -23.55, -46.63, False),
    "eu-west-1": ("EU (Ireland)", 53.35, -6.26, False),
    "eu-west-2": ("EU (London)", 51.51, -0.13, False),
    "eu-west-3": ("EU (Paris)", 48.86, 2.35, False),
    "eu-central-1": ("EU (Frankfurt)", 50.11, 8.68, False),
    "eu-central-2": ("EU (Zurich)", 47.37, 8.54, True),
    "eu-north-1": ("EU (Stockholm)", 59.33, 18.07, False),
    "eu-south-1": ("EU (Milan)", 45.46, 9.19, True),
    "eu-south-2": ("EU (Spain)", 41.65, -0.88, True),
    "il-central-1": ("Israel (Tel Aviv)", 32.09, 34.78, True),
    "me-south-1": ("Middle East (Bahrain)", 26.23, 50.59, True),
    "me-central-1": ("Middle East (UAE)", 24.45, 54.38, True),
    "af-south-1": ("Africa (Cape Town)", -33.92, 18.42, True),
    "ap-south-1": ("Asia Pacific (Mumbai)", 19.08, 72.88, False),
    "ap-south-2": ("Asia Pacific (Hyderabad)", 17.39, 78.49, True),
    "ap-southeast-1": ("Asia Pacific (Singapore)", 1.35, 103.82, False),
    "ap-southeast-2": ("Asia Pacific (Sydney)", -33.87, 151.21, False),
    "ap-southeast-3": ("Asia Pacific (Jakarta)", -6.21, 106.85, True),
    "ap-southeast-4": ("Asia Pacific (Melbourne)", -37.81, 144.96, True),
    "ap-southeast-5": ("Asia Pacific (Malaysia)", 3.14, 101.69, True),
    "ap-southeast-6": ("Asia Pacific (New Zealand)", -36.85, 174.76, True),
    "ap-southeast-7": ("Asia Pacific (Thailand)", 13.76, 100.50, True),
    "ap-east-1": ("Asia Pacific (Hong Kong)", 22.32, 114.17, True),
    "ap-east-2": ("Asia Pacific (Taipei)", 25.03, 121.57, True),
    "ap-northeast-1": ("Asia Pacific (Tokyo)", 35.68, 139.69, False),
    "ap-northeast-2": ("Asia Pacific (Seoul)", 37.57, 126.98, False),
    "ap-northeast-3": ("Asia Pacific (Osaka)", 34.69, 135.50, False),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def nearest_regions(lat: float, lon: float, limit: int = 4, include_opt_in: bool = True) -> list[dict]:
    rows = []
    for code, (name, rlat, rlon, opt_in) in REGIONS.items():
        if opt_in and not include_opt_in:
            continue
        rows.append(dict(code=code, name=name, opt_in=opt_in,
                         distance_km=round(haversine_km(lat, lon, rlat, rlon))))
    rows.sort(key=lambda r: r["distance_km"])
    return rows[:limit]


def region_name(code: str) -> str:
    return REGIONS[code][0]


def region_list() -> list[dict]:
    return [dict(code=c, name=v[0], opt_in=v[3]) for c, v in REGIONS.items()]

"""Load and validate the pricing configuration datasets (data/pricing/<provider>.json)."""
from __future__ import annotations

import json
from pathlib import Path

PRICING_DIR = Path(__file__).resolve().parent.parent / "data" / "pricing"
DEFAULT_PROVIDER = "aws"

REQUIRED_SECTIONS = (
    "meta", "free_tier", "compute", "block_storage",
    "object_storage", "database", "networking", "serverless",
)
ACCESS_LEVELS = ("hot", "infrequent", "cold", "archive")


class PricingError(ValueError):
    """Raised when a pricing file is missing data the calculator needs."""


def available_providers() -> dict[str, str]:
    """{key: display name} for every pricing file, in display order."""
    found = []
    for path in PRICING_DIR.glob("*.json"):
        meta = json.loads(path.read_text(encoding="utf-8"))["meta"]
        found.append((meta.get("order", 99), meta["key"], meta["provider"]))
    return {key: name for _, key, name in sorted(found)}


def load_pricing(provider_or_path: str | Path | None = None) -> dict:
    """Load one provider's pricing by key ('aws', 'azure', 'gcp') or by file path."""
    if provider_or_path is None:
        path = PRICING_DIR / f"{DEFAULT_PROVIDER}.json"
    else:
        candidate = Path(provider_or_path)
        path = candidate if candidate.suffix == ".json" else PRICING_DIR / f"{provider_or_path}.json"
    with open(path, encoding="utf-8") as fh:
        pricing = json.load(fh)
    validate_pricing(pricing)
    return pricing


def load_all_pricing() -> dict[str, dict]:
    return {key: load_pricing(key) for key in available_providers()}


def validate_pricing(pricing: dict) -> None:
    missing = [s for s in REQUIRED_SECTIONS if s not in pricing]
    if missing:
        raise PricingError(f"pricing file is missing sections: {', '.join(missing)}")
    if "key" not in pricing["meta"]:
        raise PricingError("meta.key is required (e.g. 'aws')")

    for family in ("compute", "database"):
        for name, spec in pricing[family]["instances"].items():
            if not isinstance(spec.get("on_demand"), (int, float)) or spec["on_demand"] < 0:
                raise PricingError(f"{family}.{name} needs a non-negative on_demand rate")
            if "memory_gib" not in spec:
                raise PricingError(f"{family}.{name} needs memory_gib (used to match sizes across clouds)")

    tier_lists = [pricing["networking"]["egress_tiers"]]
    for name, cls in pricing["object_storage"]["classes"].items():
        tier_lists.append(cls["tiers"])
        if cls.get("access") not in ACCESS_LEVELS:
            raise PricingError(f"object_storage.{name}.access must be one of {ACCESS_LEVELS}")
    if "standard_tier" in pricing["networking"]:
        tier_lists.append(pricing["networking"]["standard_tier"]["tiers"])
    for tiers in tier_lists:
        if not tiers or tiers[-1]["size_gb"] is not None:
            raise PricingError("every tier list must end with an open-ended tier (size_gb: null)")

    plans = pricing["free_tier"]["plans"]
    for key, plan in plans.items():
        if plan.get("then") and plan["then"] not in plans:
            raise PricingError(f"plan {key} falls back to unknown plan {plan['then']}")
    for key, allowance in pricing["free_tier"]["allowances"].items():
        unknown = set(allowance["plans"]) - set(plans)
        if unknown:
            raise PricingError(f"free_tier.allowances.{key} references unknown plans {unknown}")
    for status in ("new", "existing", "none"):
        profile = pricing["free_tier"].get("account_profiles", {}).get(status)
        if not profile or profile["plan"] not in plans:
            raise PricingError(f"free_tier.account_profiles.{status} must name a valid plan")

    fn = pricing["serverless"].get("functions", {})
    for field in ("service", "request_price_per_million", "gb_second_price"):
        if field not in fn:
            raise PricingError(f"serverless.functions.{field} is required")

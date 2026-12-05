"""Translate one workload to equivalent services on another cloud and compare monthly cost.

Matching rules (kept deliberately simple so they can be explained to anyone):
  * Servers and databases: the cheapest size with AT LEAST the same memory.
  * Storage class: same access pattern (hot / infrequent / cold / archive);
    if the cloud has no such class, the next warmer class (never a colder, riskier one).
  * Commitments: the same term if offered, otherwise the next shorter term, otherwise On-Demand.
  * Free tier: the plan in the target cloud that matches the account situation
    (no free tier / existing account / brand-new account).
"""
from __future__ import annotations

from dataclasses import replace

from .calculator import Usage, build_estimate
from .comparisons import best_available_model
from .pricing import ACCESS_LEVELS


def match_instance(src_spec: dict, dst_instances: dict) -> str:
    need = src_spec["memory_gib"]
    fits = {k: v for k, v in dst_instances.items() if v["memory_gib"] >= need - 1e-9}
    if not fits:  # nothing big enough: take the largest available
        return max(dst_instances, key=lambda k: dst_instances[k]["memory_gib"])
    smallest = min(v["memory_gib"] for v in fits.values())
    same_size = {k: v for k, v in fits.items() if v["memory_gib"] == smallest}
    return min(same_size, key=lambda k: same_size[k]["on_demand"])


def match_storage_class(src_cls: dict, dst_classes: dict) -> str:
    start = ACCESS_LEVELS.index(src_cls["access"])
    # same access level first, then warmer levels, then colder ones as a last resort
    search = [start] + list(range(start - 1, -1, -1)) + list(range(start + 1, len(ACCESS_LEVELS)))
    for idx in search:
        for key, cls in dst_classes.items():
            if cls["access"] == ACCESS_LEVELS[idx]:
                return key
    return next(iter(dst_classes))


def account_status_of(usage: Usage, pricing: dict) -> str:
    """Classify the usage's free-tier plan as 'none', 'new' (time-limited trial) or 'existing'."""
    if usage.free_tier_plan == "none":
        return "none"
    return "new" if pricing["free_tier"]["plans"][usage.free_tier_plan].get("duration_months") else "existing"


def translate_usage(usage: Usage, src: dict, dst: dict, account_status: str | None = None) -> tuple[Usage, list[str]]:
    """Return the equivalent Usage on the `dst` cloud plus human-readable mapping notes."""
    if src["meta"]["key"] == dst["meta"]["key"]:
        return usage, []
    notes = []
    c_src = src["compute"]["instances"][usage.compute_instance_type]
    c_type = match_instance(c_src, dst["compute"]["instances"])
    d_src = src["database"]["instances"][usage.db_instance_type]
    d_type = match_instance(d_src, dst["database"]["instances"])
    s_type = match_storage_class(src["object_storage"]["classes"][usage.object_storage_class],
                                 dst["object_storage"]["classes"])

    c_model = best_available_model(dst["compute"]["instances"][c_type], usage.compute_pricing_model)
    d_model = best_available_model(dst["database"]["instances"][d_type], usage.db_pricing_model)
    if c_model != usage.compute_pricing_model:
        notes.append(f"{c_type}: {usage.compute_pricing_model.replace('_', ' ')} not offered, using {c_model.replace('_', ' ')}")
    if d_model != usage.db_pricing_model:
        notes.append(f"{d_type}: {usage.db_pricing_model.replace('_', ' ')} not offered, using {d_model.replace('_', ' ')}")

    status = account_status or account_status_of(usage, src)
    plan = dst["free_tier"]["account_profiles"][status]["plan"]

    translated = replace(
        usage, provider=dst["meta"]["key"],
        compute_instance_type=c_type, compute_pricing_model=c_model,
        db_instance_type=d_type, db_pricing_model=d_model,
        object_storage_class=s_type, free_tier_plan=plan,
    )
    return translated, notes


def compare_clouds(usage: Usage, pricings: dict[str, dict], account_status: str | None = None) -> list[dict]:
    """This month's cost of the same workload on every cloud, cheapest first."""
    src = pricings[usage.provider]
    status = account_status or account_status_of(usage, src)
    out = []
    for key, dst in pricings.items():
        u2, notes = translate_usage(usage, src, dst, status) if key != usage.provider else (usage, [])
        est = build_estimate(u2, dst)
        out.append(dict(
            provider=key, name=dst["meta"]["provider"], region=dst["meta"]["region"], usage=u2,
            monthly=est.total, by_category=est.by_category(), notes=notes,
            mapping={
                "Servers": f"{u2.compute_instance_count} x {u2.compute_instance_type}",
                "Database": f"{u2.db_instance_count} x {u2.db_instance_type}",
                "Storage": dst["object_storage"]["classes"][u2.object_storage_class]["label"],
                "Serverless": dst["serverless"]["functions"]["service"],
            },
        ))
    return sorted(out, key=lambda r: r["monthly"])

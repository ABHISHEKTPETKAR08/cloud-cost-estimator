"""Core cost formulas.

Every line item follows the same three-step pipeline:

    1. usage            - what you consume this month (hours, GB, requests)
    2. free allowance   - min(usage, allowance for the chosen free-tier plan)
    3. billable usage   - usage - free allowance          <- priced from here on
       cost             - billable usage x rate (or a tiered rate schedule)

so free-tier deductions are always applied BEFORE the billed total is computed.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

PRICING_MODELS = {
    "on_demand": "On-Demand",
    "reserved_1yr": "1-yr Reserved",
    "reserved_3yr": "3-yr Reserved",
}
MAX_HOURS_IN_MONTH = 744  # 31 days x 24 h


# --------------------------------------------------------------------------- inputs
@dataclass
class Usage:
    """Everything the user types in. Defaults describe a small production web app."""

    project_name: str = "Sample web application"
    provider: str = "aws"

    # Compute (virtual servers)
    compute_instance_type: str = "t3.small"
    compute_instance_count: int = 2
    compute_hours_per_instance: float = 730.0
    compute_pricing_model: str = "on_demand"
    block_storage_gb: float = 60.0

    # Storage
    object_storage_gb: float = 500.0
    object_storage_class: str = "standard"

    # Database
    db_instance_type: str = "db.t3.micro"
    db_instance_count: int = 1
    db_hours_per_instance: float = 730.0
    db_pricing_model: str = "on_demand"
    db_multi_az: bool = False
    db_storage_gb: float = 20.0

    # Networking
    egress_gb: float = 250.0

    # Plan & budget
    free_tier_plan: str = "always_free"
    monthly_budget: float = 150.0
    credit_balance: float = 0.0

    # Serverless workload (used only for the serverless vs provisioned comparison)
    monthly_requests: int = 5_000_000
    avg_duration_ms: float = 120.0
    lambda_memory_mb: int = 512
    include_api_gateway: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "Usage":
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown usage fields: {', '.join(sorted(unknown))}")
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)

    def validate(self, pricing: dict) -> None:
        errors = []
        if self.provider != pricing["meta"]["key"]:
            errors.append(f"usage is for '{self.provider}' but pricing is for '{pricing['meta']['key']}'")
        if self.compute_instance_type not in pricing["compute"]["instances"]:
            errors.append(f"unknown compute instance type '{self.compute_instance_type}'")
        if self.db_instance_type not in pricing["database"]["instances"]:
            errors.append(f"unknown database instance type '{self.db_instance_type}'")
        if self.object_storage_class not in pricing["object_storage"]["classes"]:
            errors.append(f"unknown storage class '{self.object_storage_class}'")
        if self.free_tier_plan not in pricing["free_tier"]["plans"]:
            errors.append(f"unknown free-tier plan '{self.free_tier_plan}'")
        for name in ("compute_pricing_model", "db_pricing_model"):
            if getattr(self, name) not in PRICING_MODELS:
                errors.append(f"{name} must be one of {list(PRICING_MODELS)}")
        for name in ("compute_hours_per_instance", "db_hours_per_instance"):
            if not 0 <= getattr(self, name) <= MAX_HOURS_IN_MONTH:
                errors.append(f"{name} must be between 0 and {MAX_HOURS_IN_MONTH}")
        numeric = (
            "compute_instance_count", "block_storage_gb", "object_storage_gb",
            "db_instance_count", "db_storage_gb", "egress_gb", "monthly_budget",
            "credit_balance", "monthly_requests", "avg_duration_ms", "lambda_memory_mb",
        )
        errors += [f"{n} cannot be negative" for n in numeric if getattr(self, n) < 0]
        if errors:
            raise ValueError("; ".join(errors))


# --------------------------------------------------------------------------- outputs
@dataclass
class LineItem:
    category: str          # Compute | Storage | Database | Networking
    item: str              # human-readable resource name
    quantity: float        # usage before free tier
    unit: str
    free_applied: float    # amount covered by the free tier
    billable: float        # quantity - free_applied
    rate: str              # rate description
    cost: float            # billed cost (after free tier)
    list_cost: float       # what it would cost with no free tier
    formula: str           # plain-English working

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Estimate:
    usage: Usage
    line_items: list[LineItem] = field(default_factory=list)

    @property
    def total(self) -> float:
        return sum(li.cost for li in self.line_items)

    @property
    def list_total(self) -> float:
        return sum(li.list_cost for li in self.line_items)

    @property
    def free_tier_savings(self) -> float:
        return self.list_total - self.total

    @property
    def annual_total(self) -> float:
        return self.total * 12

    def by_category(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for li in self.line_items:
            out[li.category] = out.get(li.category, 0.0) + li.cost
        return out


# --------------------------------------------------------------------------- helpers
def free_allowance(pricing: dict, plan: str, key: str, *, instance_type: str | None = None,
                   storage_class: str | None = None, multi_az: bool = False) -> float:
    """Monthly free amount for `key` under `plan`, honouring eligibility rules."""
    allowance = pricing["free_tier"]["allowances"].get(key)
    if not allowance or plan not in allowance["plans"]:
        return 0.0
    if "eligible_types" in allowance and instance_type not in allowance["eligible_types"]:
        return 0.0
    if "eligible_classes" in allowance and storage_class not in allowance["eligible_classes"]:
        return 0.0
    if allowance.get("single_az_only") and multi_az:
        return 0.0
    return float(allowance["amount"])


def apply_free_tier(quantity: float, allowance: float) -> tuple[float, float]:
    """Return (free_applied, billable). Free usage can never exceed actual usage."""
    free_applied = min(max(quantity, 0.0), max(allowance, 0.0))
    return free_applied, max(quantity - free_applied, 0.0)


def tiered_cost(quantity: float, tiers: list[dict]) -> float:
    """Price `quantity` against a volume schedule: [{size_gb, price}, ..., {size_gb: None, price}]."""
    remaining, cost = max(quantity, 0.0), 0.0
    for tier in tiers:
        if remaining <= 0:
            break
        take = remaining if tier["size_gb"] is None else min(remaining, tier["size_gb"])
        cost += take * tier["price"]
        remaining -= take
    return cost


def sustained_use_factor(hours: float, hours_per_month: float, max_discount: float) -> float:
    """Google Cloud sustained-use discount as a price multiplier.

    Each successive quarter of the month is billed at a lower rate:
    100%, 1-(2/3)d, 1-(4/3)d, 1-2d of the base price, so running all month
    averages out to exactly (1 - d). Running under 25% of the month gets no discount.
    """
    if max_discount <= 0 or hours <= 0:
        return 1.0
    used = min(hours / hours_per_month, 1.0)
    billed = sum(min(max(used - q / 4, 0.0), 0.25) * (1 - q * (2 / 3) * max_discount) for q in range(4))
    return billed / used


def _fmt(n: float) -> str:
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}"


def _rate_label(tiers: list[dict], unit: str) -> str:
    if len(tiers) == 1:
        return f"${tiers[0]['price']}/{unit}"
    return f"tiered from ${tiers[0]['price']}/{unit}"


# --------------------------------------------------------------------------- line items
def instance_line(pricing: dict, *, family: str, instance_type: str, count: int,
                  hours_per_instance: float, model: str, plan: str,
                  multi_az: bool = False) -> LineItem:
    """EC2 or RDS instance hours. family is 'compute' or 'database'."""
    spec = pricing[family]["instances"][instance_type]
    rate = spec.get(model)
    if rate is None:
        raise ValueError(f"{PRICING_MODELS[model]} pricing is not available for {instance_type}")

    hours_per_month = pricing["meta"]["hours_per_month"]
    az_mult = pricing["database"]["multi_az_multiplier"] if (family == "database" and multi_az) else 1
    az_note = " x 2 (Multi-AZ)" if az_mult == 2 else ""
    category = "Compute" if family == "compute" else "Database"
    label = f"{instance_type}{' Multi-AZ' if az_mult == 2 else ''} ({PRICING_MODELS[model]})"

    if model == "on_demand":
        quantity = count * hours_per_instance * az_mult
        key = "compute_hours" if family == "compute" else "database_hours"
        allowance = free_allowance(pricing, plan, key, instance_type=instance_type, multi_az=multi_az)
        free_applied, billable = apply_free_tier(quantity, allowance)
        formula = (f"{count} x {_fmt(hours_per_instance)} h{az_note} = {_fmt(quantity)} h; "
                   f"- {_fmt(free_applied)} free h = {_fmt(billable)} h x ${rate}")
        sud = sustained_use_factor(hours_per_instance, hours_per_month, spec.get("sustained_use_max_discount", 0))
        if sud < 1:
            formula += f" x {sud:.2f} sustained-use discount"
            return LineItem(category, label, quantity, "instance-hours", free_applied, billable,
                            f"${rate}/h", billable * rate * sud, quantity * rate * sud, formula)
    else:
        # A reservation is a commitment: you pay for every hour of the month whether
        # the instance runs or not, and free-tier hours do not reduce it.
        quantity = count * hours_per_month * az_mult
        free_applied, billable = 0.0, quantity
        formula = (f"{count} x {hours_per_month} committed h{az_note} = {_fmt(quantity)} h "
                   f"x ${rate} effective hourly (free tier does not apply to reservations)")

    return LineItem(category, label, quantity, "instance-hours", free_applied, billable,
                    f"${rate}/h", billable * rate, quantity * rate, formula)


def build_estimate(usage: Usage, pricing: dict) -> Estimate:
    usage.validate(pricing)
    plan = usage.free_tier_plan
    items: list[LineItem] = []

    # Compute: EC2 hours + EBS block storage
    items.append(instance_line(
        pricing, family="compute", instance_type=usage.compute_instance_type,
        count=usage.compute_instance_count, hours_per_instance=usage.compute_hours_per_instance,
        model=usage.compute_pricing_model, plan=plan))

    ebs_rate = pricing["block_storage"]["price_per_gb_month"]
    free, bill = apply_free_tier(usage.block_storage_gb, free_allowance(pricing, plan, "block_storage_gb"))
    items.append(LineItem(
        "Compute", "Block storage (EBS gp3)", usage.block_storage_gb, "GB-month", free, bill,
        f"${ebs_rate}/GB-month", bill * ebs_rate, usage.block_storage_gb * ebs_rate,
        f"{_fmt(usage.block_storage_gb)} GB - {_fmt(free)} free = {_fmt(bill)} GB x ${ebs_rate}"))

    # Storage: S3 object storage (tiered)
    cls = pricing["object_storage"]["classes"][usage.object_storage_class]
    free, bill = apply_free_tier(
        usage.object_storage_gb,
        free_allowance(pricing, plan, "object_storage_gb", storage_class=usage.object_storage_class))
    items.append(LineItem(
        "Storage", cls["label"], usage.object_storage_gb, "GB-month", free, bill,
        _rate_label(cls["tiers"], "GB-month"), tiered_cost(bill, cls["tiers"]),
        tiered_cost(usage.object_storage_gb, cls["tiers"]),
        f"{_fmt(usage.object_storage_gb)} GB - {_fmt(free)} free = {_fmt(bill)} GB priced on volume tiers"))

    # Database: RDS instance hours + allocated storage
    items.append(instance_line(
        pricing, family="database", instance_type=usage.db_instance_type,
        count=usage.db_instance_count, hours_per_instance=usage.db_hours_per_instance,
        model=usage.db_pricing_model, plan=plan, multi_az=usage.db_multi_az))

    az_mult = pricing["database"]["multi_az_multiplier"] if usage.db_multi_az else 1
    db_rate = pricing["database"]["storage_price_per_gb_month"]
    db_qty = usage.db_storage_gb * usage.db_instance_count * az_mult
    free, bill = apply_free_tier(db_qty, free_allowance(pricing, plan, "database_storage_gb"))
    items.append(LineItem(
        "Database", f"Database storage{' (Multi-AZ, 2 copies)' if az_mult == 2 else ''}",
        db_qty, "GB-month", free, bill, f"${db_rate}/GB-month", bill * db_rate, db_qty * db_rate,
        f"{_fmt(usage.db_storage_gb)} GB x {usage.db_instance_count} instance(s)"
        f"{' x 2' if az_mult == 2 else ''} - {_fmt(free)} free = {_fmt(bill)} GB x ${db_rate}"))

    # Networking: egress to internet (tiered)
    tiers = pricing["networking"]["egress_tiers"]
    free, bill = apply_free_tier(usage.egress_gb, free_allowance(pricing, plan, "egress_gb"))
    list_tiers = [{"size_gb": 100, "price": tiers[0]["price"]}] + tiers  # no free tier -> first 100 GB billed too
    items.append(LineItem(
        "Networking", "Data transfer out to internet", usage.egress_gb, "GB", free, bill,
        _rate_label(tiers, "GB"), tiered_cost(bill, tiers), tiered_cost(usage.egress_gb, list_tiers),
        f"{_fmt(usage.egress_gb)} GB - {_fmt(free)} free = {_fmt(bill)} GB priced on volume tiers"))

    return Estimate(usage=usage, line_items=items)

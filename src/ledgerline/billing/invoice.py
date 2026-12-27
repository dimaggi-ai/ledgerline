"""Invoice ingestion, normalisation and pre-analysis hygiene.

Raw rows are never mutated. Each row becomes an immutable :class:`InvoiceLine`
plus a separate :class:`LineStatus` that says whether it is included and why.
Hygiene rules enforced here:

* a configurable header-alias map turns provider column names into canonical fields;
* the batch declares its row grain, and joins across different grains are refused;
* exact duplicates are excluded, near duplicates are flagged as ambiguous;
* a credit represented twice is excluded once, with the reason recorded;
* quantities in different units are never added (no implicit GB/TB conversion);
* internal quota credits are refused: they belong to the allocation ledger, not the bill;
* partial billing windows and mid-period turn-ups block naive annualisation.
"""

from __future__ import annotations

import calendar
import csv
import datetime as dt
import io
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from ledgerline.billing.money import ZERO, MoneyParseError, dec, opt_dec, usd

EVIDENCE_CLASS = "SIMULATED"

SERVICES = ("accelerator", "cpu", "storage", "egress", "managed_service", "adjustment")
PRICING_MODELS = ("committed", "on_demand", "spot", "none")
LINE_TYPES = ("charge", "adjustment")
ADJUSTMENT_KINDS = (
    "provider_one_off_credit",
    "provider_recurring_discount",
    "provider_one_off_charge",
)
INTERNAL_CREDIT_KINDS = ("internal_quota_credit", "internal_burst_credit")

CANONICAL_FIELDS = (
    "source_id",
    "invoice_id",
    "period_start",
    "period_end",
    "currency",
    "service",
    "region",
    "sku",
    "pricing_model",
    "term",
    "purchased_qty",
    "used_qty",
    "quantity_unit",
    "unit_rate",
    "gross_cost",
    "credit",
    "net_cost",
    "line_type",
    "adjustment_kind",
    "adjustment_ref",
)

DEFAULT_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "source_id": ("source_id", "line_item_id", "lineitem/lineitemid", "line_id", "row_id"),
    "invoice_id": ("invoice_id", "invoice", "invoice_number", "bill_id", "billing_document"),
    "period_start": ("period_start", "usage_start", "usage_start_time", "start_time", "lineitem/usagestartdate", "from"),
    "period_end": ("period_end", "usage_end", "usage_end_time", "end_time", "lineitem/usageenddate", "to"),
    "currency": ("currency", "currency_code", "cost_currency"),
    "service": ("service", "service_category", "resource_class", "category"),
    "region": ("region", "location", "location_region", "product/region"),
    "sku": ("sku", "sku_id", "sku_description", "product_sku", "instance_type"),
    "pricing_model": ("pricing_model", "purchase_option", "commitment_type", "pricing_term", "pricing"),
    "term": ("term", "commitment_term", "contract_term"),
    "purchased_qty": ("purchased_qty", "committed_qty", "commitment_quantity", "reserved_qty", "purchased_units"),
    "used_qty": ("used_qty", "usage_amount", "usage_quantity", "consumed_qty", "usage"),
    "quantity_unit": ("quantity_unit", "usage_unit", "unit", "pricing_unit"),
    "unit_rate": ("unit_rate", "rate", "unit_price", "effective_rate"),
    "gross_cost": ("gross_cost", "cost", "charge", "amount", "unblended_cost", "list_cost"),
    "credit": ("credit", "credits", "credit_amount"),
    "net_cost": ("net_cost", "net", "net_amount"),
    "line_type": ("line_type", "charge_type", "lineitem/lineitemtype", "record_type"),
    "adjustment_kind": ("adjustment_kind", "credit_type", "adjustment_type"),
    "adjustment_ref": ("adjustment_ref", "credit_id", "credit_ref", "promotion_id"),
}

UNIT_ALIASES: dict[str, tuple[str, ...]] = {
    "gpu_hour": ("gpu_hour", "gpu-hour", "gpu-hours", "gpu hour", "gpu hours", "gpu_hours", "gpu-h", "gpuh"),
    "vcpu_hour": ("vcpu_hour", "vcpu-hour", "vcpu-hours", "vcpu hours", "vcpu_hours", "core-hour", "core_hour"),
    "gb_month": ("gb_month", "gb-month", "gb-months", "gb-mo", "gb month"),
    "gib_month": ("gib-month", "gib-months", "gib-mo", "gib month"),
    "gb": ("gb", "gigabyte", "gigabytes"),
    "gib": ("gib", "gibibyte", "gibibytes"),
    "tb": ("tb", "terabyte", "terabytes"),
    "tib": ("tib", "tebibyte", "tebibytes"),
    "usd": ("usd", "flat", "$"),
    "request": ("request", "requests", "api_call", "api_calls"),
    "session_hour": ("session_hour", "session-hour", "sandbox_hour", "sandbox-hour"),
}

SERVICE_UNITS: dict[str, frozenset[str]] = {
    "accelerator": frozenset({"gpu_hour"}),
    "cpu": frozenset({"vcpu_hour"}),
    "storage": frozenset({"gb_month", "gib_month"}),
    "egress": frozenset({"gb", "gib", "tb", "tib"}),
    "managed_service": frozenset({"usd", "request", "session_hour"}),
    "adjustment": frozenset({"usd"}),
}

# What an export writes instead of a name. Whole phrases are compared, so "No regions" names nothing, while "Region-S"
# and "NO" (Norway) are names.
_NOUN = (r"(?:(?:region|sku|location|zone|provider|vendor|hardware|interconnect|profile|policy|tag|offer|invoice|"
         r"reference|evidence|source)s?)")
_UNKNOWN = r"unknown|unspecified|undefined|unassigned|not ?(?:yet ?)?(?:known|provided|specified|stated)"
_NOTHING = (rf"{_UNKNOWN}|n ?a|nan|nil|none|null|tba|tbc|tbd|blank|empty|missing|unavailable|unnamed|unset|"
            r"no ?(?:data|name|value)|not ?(?:yet ?)?(?:applicable|assigned|available|defined|set)|pending|"
            r"to ?be ?(?:announced|assigned|confirmed|decided|defined|determined)")
_SEVERAL = r"all|any|global|mixed|multi|multiple|others?|several|various"


def _phrase(words: str, noun: str = _NOUN) -> re.Pattern[str]:
    token = rf"(?:(?:no ?)?{noun}|{noun}?(?:{words}){noun}?)"
    return re.compile(rf"(?:{token}(?: {token})*)?")


_UNSTATED = _phrase(_NOTHING)
_UNNAMED = _phrase(f"{_NOTHING}|{_SEVERAL}")
_NO_PROVIDER = _phrase(f"{_NOTHING}|{_SEVERAL}", r"(?:(?:provider|vendor|seller)s?)")  # "Zones" can be a company
_SAYS_UNKNOWN = re.compile(_UNKNOWN)  # "unknown GPU"
_PLURAL = re.compile(r"(?:region|sku|location|zone|provider|vendor)s\b")  # "All US regions"

_CELL_ERROR = re.compile(r"#(?:n/a|name\?|null!|num!|ref!|value!|div/0!)", re.IGNORECASE)

# Floating-point noise in a net cost, as a share of its parts. It reaches one cent on a bill of ten billion dollars.
_NET_NOISE = Decimal("1e-12")

DEFAULT_GRAIN = ("invoice_id", "period_start", "period_end", "region", "sku", "pricing_model", "term")


class InvoiceError(ValueError):
    """Base class for refused billing input."""


class HeaderAliasError(InvoiceError):
    pass


class UnitMismatchError(InvoiceError):
    pass


class GrainMismatchError(InvoiceError):
    pass


class CurrencyMismatchError(InvoiceError):
    pass


class InternalCreditError(InvoiceError):
    pass


class AnnualizationBlocked(InvoiceError):
    pass


def _norm_header(name: str) -> str:
    return re.sub(r"[^a-z0-9/]+", "_", name.strip().lower()).strip("_")


def name_key(value: Any) -> str:
    """The words of a name. Names that differ only in case, spaces or separators have the same key."""
    text = unicodedata.normalize("NFKC", value).casefold() if isinstance(value, str) else ""
    # A plus sign tells products apart ("6538Y" and "6538Y+"), and so do the vowel signs (M) of some scripts.
    words = "".join(c if unicodedata.category(c)[0] in "LMN" else " + " if c == "+" else " " for c in text).split()
    return " ".join(words) if any(word != "+" for word in words) else ""


def pool_key(sku: Any, region: Any) -> tuple[str, str]:
    """Key of the SKU and region that one commitment can serve."""
    return name_key(sku), name_key(region)


def _is_empty(value: Any) -> bool:
    """Whether a cell holds no text, only the zero that fills an empty one, or a spreadsheet error."""
    return not name_key(value).strip("0 ") or bool(_CELL_ERROR.fullmatch(value.strip()))


def is_stated(value: Any) -> bool:
    """False if the text is blank or a placeholder such as "-", "N/A" or "unknown"."""
    return not (_is_empty(value) or _UNSTATED.fullmatch(name_key(value)))


def is_named(value: Any) -> bool:
    """Whether the text names one thing. "Global" and "All SKUs" do not, and neither does any placeholder."""
    key = name_key(value)
    return not (_is_empty(value) or _UNNAMED.fullmatch(key) or _SAYS_UNKNOWN.search(key) or _PLURAL.search(key))


def _norm_token(value: str) -> str:
    return re.sub(r"[\s]+", " ", value.strip().lower())


def normalize_unit(raw: str | None) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    token = _norm_token(str(raw))
    for canonical, aliases in UNIT_ALIASES.items():
        if token == canonical or token in aliases:
            return canonical
    raise UnitMismatchError(f"Unknown quantity unit {raw!r}; add it to UNIT_ALIASES explicitly.")


def build_header_map(
    headers: Sequence[str], aliases: Mapping[str, Sequence[str]] | None = None
) -> dict[str, str]:
    """Map source headers to canonical fields. Two source columns for one field is an error."""
    alias_map = {k: tuple(_norm_header(a) for a in v) for k, v in (aliases or DEFAULT_HEADER_ALIASES).items()}
    mapping: dict[str, str] = {}
    claimed: dict[str, str] = {}
    for header in headers:
        if not isinstance(header, str) or not header.strip():
            raise HeaderAliasError("Expected a non-empty column name.")
        key = _norm_header(header)
        for canonical, names in alias_map.items():
            if key == canonical or key in names:
                if header in mapping:
                    raise HeaderAliasError(f"Ambiguous or repeated source header {header!r}.")
                if canonical in claimed:
                    raise HeaderAliasError(
                        f"Columns {claimed[canonical]!r} and {header!r} both map to {canonical!r}."
                    )
                claimed[canonical] = header
                mapping[header] = canonical
    return mapping


@dataclass(frozen=True)
class SkuSpec:
    """Catalog entry: the billing SKU's service, unit and hardware profile."""

    sku: str
    service: str
    unit: str
    hardware_profile: str | None = None
    on_demand_list_rate: Decimal | None = None


@dataclass(frozen=True)
class InvoiceLine:
    row_index: int
    source_id: str
    invoice_id: str
    period_start: dt.date
    period_end: dt.date
    currency: str
    service: str
    region: str
    sku: str
    pricing_model: str
    term: str
    purchased_qty: Decimal | None
    used_qty: Decimal | None
    quantity_unit: str | None
    unit_rate: Decimal | None
    gross_cost: Decimal
    credit: Decimal
    net_cost: Decimal
    line_type: str
    adjustment_kind: str | None
    adjustment_ref: str | None
    raw: Mapping[str, str] = field(default_factory=dict, compare=False, hash=False)

    @property
    def billed_qty(self) -> Decimal | None:
        """Units charged: the purchased block for commitments, the used amount otherwise."""
        if self.pricing_model == "committed":
            return self.purchased_qty
        return self.used_qty

    def grain_key(self, grain: Sequence[str]) -> tuple[Any, ...]:
        return tuple(getattr(self, g) for g in grain)

    def content_key(self) -> tuple[Any, ...]:
        return tuple(getattr(self, f) for f in CANONICAL_FIELDS if f != "source_id")


@dataclass(frozen=True)
class LineStatus:
    include: bool
    reasons: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class InvoiceBatch:
    """One invoice (or export) with declared grain, window and per-line status."""

    invoice_id: str
    provider: str
    currency: str
    billing_period_start: dt.date
    billing_period_end: dt.date
    printed_total: Decimal | None
    grain: tuple[str, ...]
    lines: tuple[InvoiceLine, ...]
    status: Mapping[int, LineStatus]
    catalog: Mapping[str, SkuSpec]
    window_flags: tuple[str, ...] = ()
    evidence_class: str = EVIDENCE_CLASS

    def included(self) -> list[InvoiceLine]:
        return [ln for ln in self.lines if self.status[ln.row_index].include]

    def excluded(self) -> list[tuple[InvoiceLine, LineStatus]]:
        return [(ln, self.status[ln.row_index]) for ln in self.lines if not self.status[ln.row_index].include]

    def flagged(self, flag: str) -> list[InvoiceLine]:
        return [ln for ln in self.lines if flag in self.status[ln.row_index].flags]

    @property
    def is_partial_window(self) -> bool:
        return "partial_billing_window" in self.window_flags


def _parse_date(value: str, field_name: str) -> dt.date:
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise InvoiceError(f"{field_name}: cannot parse date {value!r}")


def _norm_pricing(raw: str | None, line_type: str) -> str:
    if line_type == "adjustment":
        return "none"
    token = _norm_token(raw or "")
    table = {
        "committed": "committed", "commitment": "committed", "reserved": "committed", "fixed": "committed",
        "cud": "committed", "savings plan": "committed", "take_or_pay": "committed", "fixed_take_or_pay": "committed",
        "on_demand": "on_demand", "on-demand": "on_demand", "on demand": "on_demand", "ondemand": "on_demand",
        "payg": "on_demand", "spot": "spot", "preemptible": "spot", "none": "none", "": "none",
    }
    if token not in table:
        raise InvoiceError(f"Unknown pricing model {raw!r}.")
    return table[token]


def _norm_service(raw: str | None, sku_spec: SkuSpec | None, line_type: str) -> str:
    if line_type == "adjustment":
        return "adjustment"
    if raw and raw.strip():
        token = _norm_token(raw)
        table = {
            "accelerator": "accelerator", "accelerators": "accelerator", "gpu": "accelerator", "tpu": "accelerator",
            "cpu": "cpu", "compute": "cpu", "host cpu": "cpu", "storage": "storage", "egress": "egress",
            "network egress": "egress", "network": "egress", "managed service": "managed_service",
            "managed_service": "managed_service", "managed services": "managed_service",
        }
        if token not in table:
            raise InvoiceError(f"Unknown service {raw!r}.")
        return table[token]
    if sku_spec is not None:
        return sku_spec.service
    raise InvoiceError("Service is missing and the SKU is not in the catalog.")


def normalize_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    invoice_id: str,
    provider: str,
    billing_period_start: dt.date,
    billing_period_end: dt.date,
    printed_total: Any = None,
    catalog: Mapping[str, SkuSpec] | None = None,
    header_aliases: Mapping[str, Sequence[str]] | None = None,
    grain: Sequence[str] = DEFAULT_GRAIN,
    default_currency: str | None = None,
) -> InvoiceBatch:
    """Normalise provider rows and attach hygiene status. Raw values are kept on each line."""
    catalog = dict(catalog or {})
    listed: dict[str, str] = {}
    for name, spec in catalog.items():
        first = listed.setdefault(name_key(name) or name, name)
        if replace(spec, sku="") != replace(catalog[first], sku=""):
            raise InvoiceError(f"The catalog describes {first} and {name} differently, but both name one SKU.")
    if not is_stated(invoice_id):
        raise InvoiceError("A batch needs an invoice ID.")
    invoice_id = invoice_id.strip()
    key = name_key(provider)
    if _is_empty(provider) or _NO_PROVIDER.fullmatch(key) or _SAYS_UNKNOWN.search(key):
        raise InvoiceError("A batch needs a named provider, because two providers can use the same invoice ID.")
    provider = provider.strip()
    if billing_period_end < billing_period_start:
        raise InvoiceError("billing_period_end precedes billing_period_start.")
    if not rows:
        raise InvoiceError("Invoice has no rows.")
    for g in grain:
        if g not in CANONICAL_FIELDS:
            raise GrainMismatchError(f"Grain field {g!r} is not canonical.")
    # Cache each header shape. The first row must never cause a later amount
    # or identifier to be silently ignored.
    headers = frozenset(rows[0])
    mappings = {headers: build_header_map(list(rows[0]), header_aliases)}
    expected = set(mappings[headers].values())
    lines: list[InvoiceLine] = []
    spelled: dict[tuple[str, str], str] = {}  # the first spelling stands for the others
    flags: dict[int, list[str]] = {}
    for idx, raw in enumerate(rows):
        headers = frozenset(raw)
        if headers not in mappings:
            mappings[headers] = build_header_map(list(raw), header_aliases)
            if set(mappings[headers].values()) != expected:
                raise HeaderAliasError(f"row {idx}: canonical columns differ from the first row.")
        header_map = mappings[headers]
        canon: dict[str, Any] = {}
        for src, value in raw.items():
            if src in header_map:
                canon[header_map[src]] = value if value is None else str(value)
        row_flags: list[str] = []
        source_id = (canon.get("source_id") or "").strip()
        if not source_id:
            row_flags.append("source_id_missing")
        if (canon.get("invoice_id") or invoice_id).strip() != invoice_id:
            raise InvoiceError(f"row {idx}: invoice ID differs from batch {invoice_id!r}.")
        currency = (canon.get("currency") or default_currency or "").strip().upper()
        if not currency:
            raise CurrencyMismatchError(f"row {idx}: currency is missing.")
        line_type = _norm_token(canon.get("line_type") or "charge")
        line_type = {"usage": "charge", "fee": "charge", "credit": "adjustment", "discount": "adjustment"}.get(
            line_type, line_type
        )
        if line_type not in LINE_TYPES:
            raise InvoiceError(f"row {idx}: unknown line type {canon.get('line_type')!r}")
        adj_kind = (canon.get("adjustment_kind") or "").strip().casefold() or None
        if adj_kind in INTERNAL_CREDIT_KINDS:
            raise InternalCreditError(
                f"row {idx}: {adj_kind} is an internal quota credit; record it in the allocation ledger, not the invoice."
            )
        if line_type == "adjustment" and adj_kind not in ADJUSTMENT_KINDS:
            raise InvoiceError(f"row {idx}: adjustment needs adjustment_kind in {ADJUSTMENT_KINDS}.")
        if adj_kind is not None and adj_kind not in ADJUSTMENT_KINDS:
            raise InvoiceError(f"row {idx}: unknown adjustment_kind {adj_kind!r}; map it to {ADJUSTMENT_KINDS}.")
        sku = (canon.get("sku") or ("ADJUSTMENT" if line_type == "adjustment" else "")).strip()
        if not sku:
            raise InvoiceError(f"row {idx}: SKU is missing.")
        key = name_key(sku) or sku
        sku = listed.get(key) or spelled.setdefault(("sku", key), sku)
        spec = catalog.get(sku)
        service = _norm_service(canon.get("service"), spec, line_type)
        pricing = _norm_pricing(canon.get("pricing_model"), line_type)
        unit = normalize_unit(canon.get("quantity_unit"))
        purchased = opt_dec(canon.get("purchased_qty"), field=f"row {idx} purchased_qty", currency="")
        used = opt_dec(canon.get("used_qty"), field=f"row {idx} used_qty", currency="")
        unit_rate = opt_dec(canon.get("unit_rate"), field=f"row {idx} unit_rate", currency=currency)
        if any(x is not None and x < ZERO for x in (purchased, used, unit_rate)):
            raise InvoiceError(f"row {idx}: quantities and unit rates must be nonnegative.")
        if line_type == "adjustment":
            # An adjustment is an amount of money. Its row can still show the unit of the SKU that it names.
            if unit is None or not (purchased or used):
                unit = "usd"
        elif spec is None:
            row_flags.append("unsupported_sku")
        elif unit is not None and unit != spec.unit:
            raise UnitMismatchError(f"row {idx}: SKU {sku} is billed in {spec.unit}, line says {unit}.")
        if unit is not None and unit not in SERVICE_UNITS[service]:
            raise UnitMismatchError(f"row {idx}: unit {unit} is not valid for service {service}.")
        if unit is None and (purchased is not None or used is not None):
            raise UnitMismatchError(f"row {idx}: quantity without a unit.")
        if (line_type == "charge" and spec is not None and service != spec.service
                and "accelerator" in (service, spec.service)):
            raise InvoiceError(f"row {idx}: SKU {sku} is {spec.service} in the catalog, but the row says {service}.")
        region = (canon.get("region") or "").strip() or "global"
        region = spelled.setdefault(("region", name_key(region) or region), region)
        term = (canon.get("term") or "").strip()
        term = spelled.setdefault(("term", name_key(term) or term), term)
        gross = opt_dec(canon.get("gross_cost"), field=f"row {idx} gross_cost", currency=currency)
        billed = purchased if pricing == "committed" else used
        if gross is None:
            if billed is None or unit_rate is None:
                raise InvoiceError(f"row {idx}: gross cost is missing and cannot be derived.")
            gross = billed * unit_rate
            row_flags.append("gross_derived_from_rate")
        elif billed is not None and unit_rate is not None and usd(billed * unit_rate) != usd(gross):
            row_flags.append("rate_times_quantity_mismatch")
        if line_type == "charge" and gross < ZERO:
            raise InvoiceError(f"row {idx}: negative gross charge. Record reversals as adjustments.")
        if service == "accelerator":
            # Only a row that states no hours and no cost can be ignored. A missing quantity is unknown, except
            # that a row labelled as usage without a purchased quantity has bought nothing in advance.
            nothing_bought = purchased == ZERO or (purchased is None and pricing in ("on_demand", "spot"))
            if not (nothing_bought and used == ZERO and gross == ZERO):
                # The label separates commitments from usage that could move onto them. Guessing it can hide either one.
                if pricing == "none":
                    raise InvoiceError(f"row {idx}: accelerator charge without a pricing model "
                                       "(committed, on_demand or spot).")
                # Commitments serve their own SKU and region only, so an unnamed one would hide a possible match.
                if not is_named(sku):
                    raise InvoiceError(f"row {idx}: accelerator charge without a named SKU.")
                if not is_named(canon.get("region")):
                    raise InvoiceError(f"row {idx}: accelerator charge without a named region.")
            if pricing != "committed" and (purchased or ZERO) > (used or ZERO):
                raise InvoiceError(f"row {idx}: purchased quantity above use on a row whose pricing model is "
                                   f"{pricing}, not committed.")
        credit = opt_dec(canon.get("credit"), field=f"row {idx} credit", currency=currency) or ZERO
        if credit > 0:
            credit = -credit
            row_flags.append("credit_sign_normalized")
        net = opt_dec(canon.get("net_cost"), field=f"row {idx} net_cost", currency=currency)
        exact_net = gross + credit
        if net is None:
            net = exact_net
        # The billed amount stands if it is the exact one, or that one rounded to cents or to the decimals shown.
        # Any other fraction of a cent can add up over many rows.
        elif net != usd(exact_net) and 2 * abs(net - exact_net) > Decimal(1).scaleb(min(-2, net.as_tuple().exponent)):
            nearest = min((exact_net, usd(exact_net)), key=lambda amount: abs(net - amount))
            if abs(net - nearest) <= _NET_NOISE * (abs(gross) + abs(credit)):
                net = nearest
                row_flags.append("net_noise_removed")
            else:
                row_flags.append("line_net_mismatch")
        if line_type == "charge" and net < ZERO and "line_net_mismatch" in row_flags:
            raise InvoiceError(f"row {idx}: negative net charge without a matching inline credit.")
        p_start = _parse_date(canon["period_start"], "period_start") if canon.get("period_start") else billing_period_start
        p_end = _parse_date(canon["period_end"], "period_end") if canon.get("period_end") else billing_period_end
        if p_end < p_start:
            raise InvoiceError(f"row {idx}: period_end precedes period_start.")
        lines.append(
            InvoiceLine(
                row_index=idx,
                source_id=source_id or f"row-{idx}",
                invoice_id=invoice_id,
                period_start=p_start,
                period_end=p_end,
                currency=currency,
                service=service,
                region=region,
                sku=sku,
                pricing_model=pricing,
                term=term,
                purchased_qty=purchased,
                used_qty=used,
                quantity_unit=unit,
                unit_rate=unit_rate,
                gross_cost=gross,
                credit=credit,
                net_cost=net,
                line_type=line_type,
                adjustment_kind=adj_kind,
                adjustment_ref=(canon.get("adjustment_ref") or "").strip() or None,
                raw=dict(raw),
            )
        )
        flags[idx] = row_flags

    currencies = {ln.currency for ln in lines}
    if len(currencies) != 1:
        raise CurrencyMismatchError(f"Mixed currencies {sorted(currencies)}; convert explicitly before analysis.")
    currency = currencies.pop()

    lines = _without_unclear_terms(_without_false_zeros(lines, flags), flags)
    status = _hygiene(lines, flags, tuple(grain))
    window_flags = _window_flags(lines, billing_period_start, billing_period_end)
    return InvoiceBatch(
        invoice_id=invoice_id,
        provider=provider,
        currency=currency,
        billing_period_start=billing_period_start,
        billing_period_end=billing_period_end,
        printed_total=opt_dec(printed_total, field="printed_total", currency=currency),
        grain=tuple(grain),
        lines=tuple(lines),
        status=status,
        catalog=catalog,
        window_flags=window_flags,
    )


def _without_false_zeros(lines: list[InvoiceLine], flags: dict[int, list[str]]) -> list[InvoiceLine]:
    """Make zero accelerator hours unknown where the invoice itself contradicts them.

    Zero hours cost nothing at a stated rate. And the rows of one commitment, or of the usage of one SKU and region,
    cannot all state zero hours if one of them shows a cost or a use. A fixed charge can stand next to other hours.
    """
    pools: dict[tuple[str, ...], list[InvoiceLine]] = {}
    for ln in lines:
        if ln.service == "accelerator" and ln.line_type == "charge" and ln.pricing_model != "none":
            billed = ("purchased_qty", ln.term) if ln.pricing_model == "committed" else ("used_qty", "")
            pools.setdefault((*billed, ln.sku, ln.region), []).append(ln)
    known: dict[int, InvoiceLine] = {ln.row_index: ln for ln in lines}
    for (name, *_), pool in pools.items():
        no_hours = all(getattr(ln, name) == ZERO for ln in pool)
        for ln in pool:
            if getattr(ln, name) == ZERO and (
                    ln.gross_cost and ln.unit_rate or no_hours and (ln.gross_cost or ln.used_qty)):
                known[ln.row_index] = replace(ln, **{name: None})
                flags[ln.row_index].append("zero_hours_contradicted")
    return list(known.values())


def _without_unclear_terms(lines: list[InvoiceLine], flags: dict[int, list[str]]) -> list[InvoiceLine]:
    """Make purchased hours unknown where only a missing commitment term decides how many of them are idle.

    Overuse of one commitment does not cancel idle hours of another. A row without a named term could belong to any
    commitment of its SKU and region, or be one of its own.
    """
    pools: dict[tuple[str, str], dict[str | int, list[InvoiceLine]]] = {}
    for ln in lines:
        if ln.service == "accelerator" and ln.line_type == "charge" and ln.pricing_model == "committed":
            commitment = ln.term if is_named(ln.term) else ln.row_index
            pools.setdefault((ln.sku, ln.region), {}).setdefault(commitment, []).append(ln)
    known: dict[int, InvoiceLine] = {ln.row_index: ln for ln in lines}
    for pool in pools.values():
        if any(ln.purchased_qty is None or ln.used_qty is None for rows in pool.values() for ln in rows):
            continue  # The idle hours are unknown anyway.
        if sum(any(ln.purchased_qty for ln in rows) for rows in pool.values()) < 2:
            continue  # Only one commitment can cover the use.
        spare = {key: sum((ln.purchased_qty - ln.used_qty for ln in rows), ZERO) for key, rows in pool.items()}
        for key, hours in spare.items():
            if isinstance(key, int) and any(hours * other < ZERO for other in spare.values()):
                known[key] = replace(known[key], purchased_qty=None)
                flags[key].append("commitment_term_missing")
    return list(known.values())


def _credit_pairs(inline: list[InvoiceLine], adjustments: list[InvoiceLine]) -> dict[int, int]:
    """Resolve a single promotion reference without a pairwise join.

    A provider may issue a global or non-SKU-specific adjustment. Index each
    inline credit under the (up to four) scopes it can match, then require a
    unique match in both directions. Never match on rounded amounts.
    """
    candidates: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for line in inline:
        if line.net_cost != line.gross_cost + line.credit:
            continue
        for region in {line.region, "global"}:
            for sku in {line.sku, "ADJUSTMENT"}:
                key = (line.period_start, line.period_end, line.adjustment_kind, line.credit, region, sku)
                candidates[key].append(line.row_index)
    requests = {
        adj.row_index: (adj.period_start, adj.period_end, adj.adjustment_kind, adj.net_cost, adj.region, adj.sku)
        for adj in adjustments if adj.net_cost == adj.gross_cost + adj.credit
    }
    uses: Counter[int] = Counter()
    for key, count in Counter(requests.values()).items():
        for candidate in candidates[key]:
            uses[candidate] += count
    return {
        idx: candidates[key][0] for idx, key in requests.items()
        if len(candidates[key]) == 1 and uses[candidates[key][0]] == 1
    }


def _hygiene(lines: Sequence[InvoiceLine], flags: dict[int, list[str]], grain: tuple[str, ...]) -> dict[int, LineStatus]:
    include = {ln.row_index: True for ln in lines}
    reasons: dict[int, list[str]] = {ln.row_index: [] for ln in lines}

    seen_exact: dict[tuple[Any, ...], int] = {}
    seen_grain: dict[tuple[Any, ...], int] = {}
    for ln in lines:
        # A generated display label is not evidence of duplicate source rows.
        if "source_id_missing" not in flags[ln.row_index]:
            exact = (ln.source_id,) + ln.content_key()
            if exact in seen_exact:
                include[ln.row_index] = False
                reasons[ln.row_index].append(f"exact_duplicate_of_row_{seen_exact[exact]}")
                continue
            seen_exact[exact] = ln.row_index
        if ln.line_type != "charge":
            continue
        gkey = ln.grain_key(grain)
        if gkey in seen_grain:
            first = seen_grain[gkey]
            other = lines[first]
            if usd(other.gross_cost) == usd(ln.gross_cost):
                flags[ln.row_index].append(f"ambiguous_duplicate_of_row_{first}")
            else:
                flags[ln.row_index].append(f"same_grain_as_row_{first}")
        else:
            seen_grain[gkey] = ln.row_index

    # A credit can appear inside a charge and separately as an adjustment.
    # A promotion reference alone is not an event ID. Require a unique match
    # in both directions, without rounding amounts or merging adjustments.
    by_ref: dict[str, list[InvoiceLine]] = {}
    for ln in lines:
        if include[ln.row_index] and ln.adjustment_ref is not None and (ln.line_type == "adjustment" or ln.credit != 0):
            by_ref.setdefault(ln.adjustment_ref, []).append(ln)
    for ref, group in by_ref.items():
        if len(group) < 2:
            continue
        inline = [ln for ln in group if ln.line_type == "charge"]
        adjustments = [ln for ln in group if ln.line_type == "adjustment" and ln.net_cost < ZERO
                       and ln.adjustment_kind in ("provider_one_off_credit", "provider_recurring_discount")]
        pairs = _credit_pairs(inline, adjustments)
        amounts = {c.credit for c in inline}
        for adj in adjustments:
            idx = adj.row_index
            if idx in pairs:
                include[idx] = False
                reasons[idx].append(f"credit_{ref}_already_represented_in_row_{pairs[idx]}")
            elif inline and adj.net_cost not in amounts:
                flags[idx].append(f"credit_{ref}_amount_differs_from_inline_credit")
            else:
                flags[idx].append(f"credit_{ref}_ambiguous_adjustment")
        if len(inline) > 1:
            for ln in inline:
                flags[ln.row_index].append(f"credit_ref_{ref}_shared_across_lines")

    return {
        ln.row_index: LineStatus(
            include=include[ln.row_index],
            reasons=tuple(reasons[ln.row_index]),
            flags=tuple(flags.get(ln.row_index, ())),
        )
        for ln in lines
    }


def _month_bounds(day: dt.date) -> tuple[dt.date, dt.date]:
    last = calendar.monthrange(day.year, day.month)[1]
    return day.replace(day=1), day.replace(day=last)


def _window_flags(lines: Sequence[InvoiceLine], start: dt.date, end: dt.date) -> tuple[str, ...]:
    out: list[str] = []
    m_start, m_end = _month_bounds(start)
    if (start, end) != (m_start, m_end):
        out.append("partial_billing_window")
    for ln in lines:
        if ln.line_type == "charge" and (ln.period_start > start or ln.period_end < end):
            out.append("line_coverage_shorter_than_window")
            break
    return tuple(out)


def read_csv_text(text: str) -> list[dict[str, str]]:
    """Validate column identity and width before turning rows into mappings."""
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        headers = next(reader, None)
        if headers is None:
            return []
        names = [h.strip().casefold() for h in headers]
        if not names or not all(names) or len(set(names)) != len(names):
            raise HeaderAliasError("CSV contains a repeated or missing column name.")
        rows = []
        for values in reader:
            if not values:
                continue
            if len(values) != len(headers):
                raise HeaderAliasError(f"CSV line {reader.line_num}: column count differs from header.")
            rows.append(dict(zip(headers, values)))
        return rows
    except csv.Error as exc:
        raise HeaderAliasError(f"Invalid CSV on line {reader.line_num}: {exc}") from exc


def sum_quantity(lines: Iterable[InvoiceLine], attr: str = "used_qty") -> tuple[Decimal, str] | None:
    """Sum a complete, single-unit series. Never report a partial sum as a total."""
    unit = None
    total = ZERO
    complete = True
    for ln in lines:
        value = getattr(ln, attr)
        if ln.quantity_unit is not None:
            if unit is not None and unit != ln.quantity_unit:
                pair = sorted((unit, ln.quantity_unit))
                raise UnitMismatchError(f"Refusing to add quantities in different units: {pair}.")
            unit = ln.quantity_unit
        elif value is not None:
            raise UnitMismatchError(f"row {ln.row_index}: quantity without unit")
        if value is None:
            complete = False
            continue
        total += value
    if not complete or unit is None:
        return None
    return total, unit


def require_same_grain(left: Sequence[str], right: Sequence[str]) -> None:
    """Refuse a join between record sets declared at different grains."""
    if tuple(left) != tuple(right):
        raise GrainMismatchError(f"Grain mismatch: {tuple(left)} vs {tuple(right)}.")


@dataclass(frozen=True)
class DailyUsage:
    day: dt.date
    sku: str
    region: str
    used_qty: Decimal
    unit: str


def detect_turn_up(daily: Sequence[DailyUsage], start: dt.date, end: dt.date) -> list[dict[str, Any]]:
    """Find SKU/region series that start late or step up mid-window (cluster turn-up)."""
    series: dict[tuple[str, str], list[DailyUsage]] = {}
    for d in daily:
        series.setdefault((d.sku, d.region), []).append(d)
    findings: list[dict[str, Any]] = []
    for (sku, region), rows in sorted(series.items()):
        units = {r.unit for r in rows}
        if len(units) != 1:
            raise UnitMismatchError(f"{sku}/{region}: daily usage in mixed units {sorted(units)}.")
        rows = sorted(rows, key=lambda r: r.day)
        by_day = {r.day: r.used_qty for r in rows}
        days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        values = [by_day.get(d, ZERO) for d in days]
        first_active = next((d for d, v in zip(days, values) if v > 0), None)
        half = len(values) // 2
        first_mean = sum(values[:half], ZERO) / max(half, 1)
        last_mean = sum(values[half:], ZERO) / max(len(values) - half, 1)
        late_start = first_active is not None and (first_active - start).days >= 2
        step_up = first_mean > 0 and last_mean >= first_mean * Decimal("1.5")
        if late_start or step_up or (first_mean == 0 and last_mean > 0):
            findings.append(
                {
                    "sku": sku,
                    "region": region,
                    "first_active_day": first_active.isoformat() if first_active else None,
                    "first_half_daily_mean": first_mean,
                    "second_half_daily_mean": last_mean,
                    "reason": "late_start" if late_start or first_mean == 0 else "mid_window_step_up",
                }
            )
    return findings


def annualize_run_rate(
    batch: InvoiceBatch,
    *,
    daily_usage: Sequence[DailyUsage] = (),
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Annualise underlying spend only for a full, steady window unless explicitly overridden."""
    blockers: list[str] = []
    if batch.is_partial_window:
        blockers.append("partial_billing_window")
    if "line_coverage_shorter_than_window" in batch.window_flags:
        blockers.append("line_coverage_shorter_than_window")
    ramps = detect_turn_up(daily_usage, batch.billing_period_start, batch.billing_period_end) if daily_usage else []
    if ramps:
        blockers.append("mid_window_cluster_turn_up")
    if blockers and not allow_partial:
        raise AnnualizationBlocked(
            f"Naive annualisation blocked: {blockers}. Supply a full steady window or pass allow_partial=True "
            "to get a labelled, non-decision estimate."
        )
    days = (batch.billing_period_end - batch.billing_period_start).days + 1
    charges = sum((ln.gross_cost for ln in batch.included() if ln.line_type == "charge"), ZERO)
    annual = charges / days * 365
    return {
        "annualized_charges": usd(annual),
        "window_days": days,
        "blockers_overridden": blockers,
        "label": "labelled_estimate_not_for_decisions" if blockers else "steady_full_window",
        "turn_up_findings": ramps,
    }


def with_status(batch: InvoiceBatch, row_index: int, *, include: bool, reason: str) -> InvoiceBatch:
    """Return a new batch with one line's include flag changed (raw data untouched)."""
    if row_index not in batch.status:
        raise InvoiceError(f"No row {row_index}.")
    old = batch.status[row_index]
    status = dict(batch.status)
    status[row_index] = replace(old, include=include, reasons=old.reasons + (reason,))
    return replace(batch, status=status)


__all__ = [
    "AnnualizationBlocked",
    "CurrencyMismatchError",
    "DEFAULT_GRAIN",
    "DEFAULT_HEADER_ALIASES",
    "DailyUsage",
    "GrainMismatchError",
    "HeaderAliasError",
    "InternalCreditError",
    "InvoiceBatch",
    "InvoiceError",
    "InvoiceLine",
    "LineStatus",
    "MoneyParseError",
    "SkuSpec",
    "UnitMismatchError",
    "annualize_run_rate",
    "build_header_map",
    "detect_turn_up",
    "normalize_rows",
    "normalize_unit",
    "read_csv_text",
    "require_same_grain",
    "sum_quantity",
    "with_status",
]

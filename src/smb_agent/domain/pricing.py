"""Quote arithmetic. All money math happens here, in ``Decimal``, never in a model.

VAT rules are a deliberately small, documented subset of the French rules for works on
dwellings (simplified for the demo; not tax advice):

* business customers: standard rate (20 %) on everything;
* residential customers, dwelling completed 2+ years ago: 10 % on works, 5.5 % on
  energy-efficiency works;
* residential customers, dwelling under 2 years old, or age unknown: 20 % (the reduced rates
  require the customer's attestation, so an unknown age never lowers the VAT).

Rounding: each line total is rounded half-up to the cent; VAT is computed per rate on the
sum of that rate's line totals, then rounded half-up to the cent.
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from importlib import resources

from smb_agent.domain.models import (
    CustomerType,
    PriceItem,
    QuoteLine,
    QuoteLineRequest,
    QuoteTotals,
    VatBucket,
    VatClass,
)

CENT = Decimal("0.01")
RATE_STANDARD = Decimal("0.20")
RATE_REDUCED = Decimal("0.10")
RATE_ENERGY = Decimal("0.055")
MIN_AGE_FOR_REDUCED_RATE = 2


class PricingError(ValueError):
    pass


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@lru_cache
def load_price_list() -> dict[str, PriceItem]:
    raw = json.loads(resources.files("smb_agent.data").joinpath("price_list.json").read_text("utf-8"))
    return {item["sku"]: PriceItem.model_validate(item) for item in raw["items"]}


def vat_rate(vat_class: VatClass, customer_type: CustomerType, property_age_years: int | None) -> Decimal:
    if customer_type is CustomerType.business:
        return RATE_STANDARD
    if property_age_years is None or property_age_years < MIN_AGE_FOR_REDUCED_RATE:
        return RATE_STANDARD
    return RATE_ENERGY if vat_class is VatClass.energy else RATE_REDUCED


def compute_quote(
    lines: list[QuoteLineRequest],
    customer_type: CustomerType,
    property_age_years: int | None,
    language: str = "en",
    price_list: dict[str, PriceItem] | None = None,
) -> QuoteTotals:
    if not lines:
        raise PricingError("a quote needs at least one line")
    catalog = price_list or load_price_list()
    out: list[QuoteLine] = []
    buckets: dict[Decimal, Decimal] = defaultdict(Decimal)
    for req in lines:
        item = catalog.get(req.sku)
        if item is None:
            raise PricingError(f"unknown sku {req.sku!r}; call get_price_list for valid skus")
        rate = vat_rate(item.vat_class, customer_type, property_age_years)
        total = money(req.quantity * item.unit_price)
        out.append(
            QuoteLine(
                sku=item.sku,
                label=item.label_fr if language == "fr" else item.label_en,
                unit=item.unit,
                quantity=req.quantity,
                unit_price=item.unit_price,
                vat_rate=rate,
                total_ht=total,
            )
        )
        buckets[rate] += total

    breakdown = [VatBucket(rate=r, base_ht=b, vat=money(b * r)) for r, b in sorted(buckets.items())]
    subtotal = sum((b.base_ht for b in breakdown), Decimal("0"))
    vat_total = sum((b.vat for b in breakdown), Decimal("0"))
    notes: list[str] = []
    if customer_type is CustomerType.residential and property_age_years is None:
        notes.append("Standard VAT applied: reduced rates need an attestation that the dwelling is 2+ years old.")
    return QuoteTotals(
        lines=out,
        vat_breakdown=breakdown,
        subtotal_ht=money(subtotal),
        vat_total=money(vat_total),
        total_ttc=money(subtotal + vat_total),
        notes=notes,
    )

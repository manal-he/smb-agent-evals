from decimal import Decimal

import pytest

from smb_agent.domain.models import CustomerType, QuoteLineRequest, VatClass
from smb_agent.domain.pricing import PricingError, compute_quote, load_price_list, vat_rate

R, B = CustomerType.residential, CustomerType.business


def line(sku: str, qty: str) -> QuoteLineRequest:
    return QuoteLineRequest(sku=sku, quantity=Decimal(qty))


@pytest.mark.parametrize(
    ("vat_class", "ctype", "age", "expected"),
    [
        (VatClass.standard_work, R, 10, "0.10"),
        (VatClass.energy, R, 10, "0.055"),
        (VatClass.standard_work, R, 2, "0.10"),  # boundary: 2 years qualifies
        (VatClass.standard_work, R, 1, "0.20"),
        (VatClass.energy, R, None, "0.20"),  # unknown age never lowers VAT
        (VatClass.energy, B, 50, "0.20"),
    ],
)
def test_vat_rate_rules(vat_class, ctype, age, expected):
    assert vat_rate(vat_class, ctype, age) == Decimal(expected)


def test_mixed_rates_and_half_cent_rounding():
    q = compute_quote([line("INSUL-PIPE-M", "9"), line("TAP-MIX", "1")], R, 45)
    assert [(b.rate, b.base_ht, b.vat) for b in q.vat_breakdown] == [
        (Decimal("0.055"), Decimal("112.50"), Decimal("6.19")),  # 6.1875 rounds half-up
        (Decimal("0.10"), Decimal("145.00"), Decimal("14.50")),
    ]
    assert (q.subtotal_ht, q.vat_total, q.total_ttc) == (Decimal("257.50"), Decimal("20.69"), Decimal("278.19"))


def test_vat_is_rounded_per_rate_not_per_line():
    # 3 lines of 12.50 m at 5.5 %: per-line VAT would be 3 x 0.69 = 2.07; per-rate gives 2.06.
    q = compute_quote([line("INSUL-PIPE-M", "1")] * 3, R, 10)
    assert q.vat_total == Decimal("2.06")


def test_unknown_age_adds_note_and_standard_rate():
    q = compute_quote([line("WH-200L", "1")], R, None)
    assert q.total_ttc == Decimal("1068.00")
    assert q.notes


def test_unknown_sku_and_empty_quote_rejected():
    with pytest.raises(PricingError):
        compute_quote([line("NOPE-1", "1")], R, 10)
    with pytest.raises(PricingError):
        compute_quote([], R, 10)


def test_quantity_must_be_positive():
    with pytest.raises(ValueError):
        QuoteLineRequest(sku="TAP-MIX", quantity=Decimal("0"))


def test_french_labels_and_price_list_integrity():
    q = compute_quote([line("TAP-MIX", "2")], R, 10, language="fr")
    assert q.lines[0].label.startswith("Mitigeur")
    items = load_price_list()
    assert len(items) >= 10 and all(i.unit_price > 0 for i in items.values())

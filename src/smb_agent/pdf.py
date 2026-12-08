"""Render a quote to PDF with ReportLab. Input is already-computed ``QuoteTotals``."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from smb_agent.domain.models import Customer, QuoteTotals

LABELS: dict[str, dict[str, Any]] = {
    "en": {
        "title": "Quote",
        "date": "Date",
        "valid": "Valid for 30 days",
        "customer": "Customer",
        "head": ["Item", "Qty", "Unit", "Unit price", "VAT", "Total excl. VAT"],
        "subtotal": "Subtotal excl. VAT",
        "vat": "VAT",
        "total": "Total incl. VAT",
    },
    "fr": {
        "title": "Devis",
        "date": "Date",
        "valid": "Valable 30 jours",
        "customer": "Client",
        "head": ["Désignation", "Qté", "Unité", "PU HT", "TVA", "Total HT"],
        "subtotal": "Total HT",
        "vat": "TVA",
        "total": "Total TTC",
    },
}


def _eur(value: Decimal) -> str:
    return f"{value:,.2f} EUR".replace(",", " ")


def _pct(rate: Decimal) -> str:
    return f"{(rate * 100).normalize():f} %"


def render_quote_pdf(
    path: Path,
    *,
    quote_id: str,
    company: str,
    customer: Customer,
    totals: QuoteTotals,
    issued: date,
    language: str = "en",
) -> Path:
    t = LABELS["fr" if language == "fr" else "en"]
    styles = getSampleStyleSheet()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(path), pagesize=A4, title=f"{t['title']} {quote_id}", author=company, leftMargin=18 * mm
    )
    story = [
        Paragraph(f"{company} - {t['title']} {quote_id}", styles["Title"]),
        Paragraph(f"{t['date']}: {issued.isoformat()} &middot; {t['valid']}", styles["Normal"]),
        Spacer(1, 6 * mm),
        Paragraph(f"<b>{t['customer']}</b>: {customer.name} ({customer.id})", styles["Normal"]),
        Paragraph(customer.address or "-", styles["Normal"]),
        Spacer(1, 6 * mm),
    ]
    rows: list[list[str]] = [t["head"]]
    for line in totals.lines:
        rows.append(
            [
                line.label,
                f"{line.quantity.normalize():f}",
                line.unit,
                _eur(line.unit_price),
                _pct(line.vat_rate),
                _eur(line.total_ht),
            ]
        )
    rows.append(["", "", "", "", t["subtotal"], _eur(totals.subtotal_ht)])
    for bucket in totals.vat_breakdown:
        rows.append(["", "", "", "", f"{t['vat']} {_pct(bucket.rate)}", _eur(bucket.vat)])
    rows.append(["", "", "", "", t["total"], _eur(totals.total_ttc)])
    table = Table(rows, colWidths=[70 * mm, 14 * mm, 14 * mm, 26 * mm, 26 * mm, 28 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3a5f")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
                ("LINEBELOW", (0, len(totals.lines)), (-1, len(totals.lines)), 0.5, colors.grey),
                ("FONTNAME", (4, -1), (-1, -1), "Helvetica-Bold"),
            ]
        )
    )
    story.append(table)
    for note in totals.notes:
        story += [Spacer(1, 4 * mm), Paragraph(note, styles["Italic"])]
    doc.build(story)
    return path

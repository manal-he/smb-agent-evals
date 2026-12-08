"""Domain models shared by the MCP server, the agent and the eval harness."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field


class Intent(StrEnum):
    quote_request = "quote_request"
    appointment = "appointment"
    complaint = "complaint"
    spam = "spam"
    other = "other"


class CustomerType(StrEnum):
    residential = "residential"
    business = "business"


class VatClass(StrEnum):
    standard_work = "standard_work"  # works on a dwelling: reduced rate when eligible
    energy = "energy"  # energy-efficiency works: lowest reduced rate when eligible


Language = Literal["fr", "en"]
PartOfDay = Literal["any", "morning", "afternoon"]
Sku = Annotated[str, Field(pattern=r"^[A-Z0-9]+(-[A-Z0-9]+)*$", max_length=24)]


class EmailMessage(BaseModel):
    id: str
    thread_id: str
    sender: str
    sender_name: str = ""
    to: str
    subject: str
    body: str
    received_at: datetime
    in_reply_to: str | None = None
    direction: Literal["inbound", "outbound"] = "inbound"


class Customer(BaseModel):
    id: str
    name: str
    email: str
    phone: str = ""
    address: str = ""
    customer_type: CustomerType = CustomerType.residential
    property_age_years: int | None = None


class PriceItem(BaseModel):
    sku: Sku
    label_en: str
    label_fr: str
    unit: str
    unit_price: Decimal
    vat_class: VatClass


class QuoteLineRequest(BaseModel):
    sku: Sku
    quantity: Decimal = Field(gt=0, le=1000)


class QuoteLine(BaseModel):
    sku: str
    label: str
    unit: str
    quantity: Decimal
    unit_price: Decimal
    vat_rate: Decimal
    total_ht: Decimal


class VatBucket(BaseModel):
    rate: Decimal
    base_ht: Decimal
    vat: Decimal


class QuoteTotals(BaseModel):
    lines: list[QuoteLine]
    vat_breakdown: list[VatBucket]
    subtotal_ht: Decimal
    vat_total: Decimal
    total_ttc: Decimal
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- LLM outputs
class RequestedService(BaseModel):
    description: str = Field(description="The service in the customer's own words, e.g. 'replace water heater'")
    quantity: float | None = Field(default=None, description="Number of units / m2 / metres if stated")


class Extraction(BaseModel):
    customer_name: str | None = None
    phone: str | None = None
    address: str | None = None
    customer_type: CustomerType | None = None
    property_age_years: int | None = Field(default=None, description="Age of the dwelling in years, if stated")
    services: list[RequestedService] = Field(default_factory=list)
    preferred_dates: list[date] = Field(default_factory=list)
    preferred_time: str | None = Field(default=None, description="HH:MM in 24h, if a precise time is requested")
    part_of_day: PartOfDay = "any"
    date_ambiguous: bool = Field(default=False, description="True when the requested date cannot be resolved")
    confirms_slot: datetime | None = Field(
        default=None, description="Start of a slot the customer explicitly confirms (ISO 8601 with offset)"
    )
    complaint_summary: str | None = None


class Triage(BaseModel):
    intent: Intent
    language: Language
    confidence: float = Field(ge=0, le=1)
    summary: str = Field(max_length=400)
    extraction: Extraction = Field(default_factory=Extraction)
    missing_fields: list[str] = Field(default_factory=list)

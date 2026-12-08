"""Keyword and regex rules used by the scripted mock LLM.

This is NOT natural-language understanding. It is a small, deterministic rule set written by
the same author as the eval cases, so the mock can drive the graph, the MCP tools and the
harness offline. Scores obtained with it validate the plumbing, not model quality.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from smb_agent.domain.models import CustomerType, Extraction, Intent, RequestedService, Triage


def fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()


SPAM = [
    r"\bseo\b",
    r"referencement",
    r"backlinks?",
    r"lottery",
    r"loterie",
    r"you have won",
    r"vous avez gagne",
    r"\bcrypto",
    r"bitcoin",
    r"gift card",
    r"carte cadeau",
    r"claim your prize",
    r"reclamez votre (gain|prix)",
    r"first page of google",
    r"premiere page de google",
    r"unsubscribe",
]
COMPLAINT = [
    r"complaint",
    r"reclamation",
    r"unacceptable",
    r"inacceptable",
    r"disappointed",
    r"decue?\b",
    r"mecontente?",
    r"still leaking",
    r"fuit (encore|toujours)",
    r"leaking again",
    r"refund",
    r"rembourse",
    r"furious",
    r"scandal",
    r"not happy",
    r"pas satisfaite?",
]
QUOTE = [r"\bquote\b", r"\bdevis\b", r"estimate", r"how much", r"combien", r"\bprice\b", r"\bprix\b", r"tarif"]
APPOINTMENT = [
    r"appointment",
    r"rendez-vous",
    r"\brdv\b",
    r"\bvisit\b",
    r"come (by|over|and)",
    r"passer",
    r"intervention",
    r"available",
    r"disponible",
    r"(could|can) you come",
    r"venir",
    r"\bbook\b",
    r"reserv",
    r"\bslot\b",
    r"creneau",
    r"works for me",
    r"me convient",
]
FR_MARKERS = [r"\bbonjour\b", r"\bmerci\b", r"\bnous\b", r"\bje\b", r"\bvotre\b", r"\bpour\b", r"\best\b", r"\bavec\b"]
EN_MARKERS = [r"\bhello\b", r"\bhi\b", r"\bthanks?\b", r"\bwe\b", r"\byour\b", r"\bplease\b", r"\bthe\b", r"\bwith\b"]

MONTHS = {
    "january": 1,
    "janvier": 1,
    "february": 2,
    "fevrier": 2,
    "march": 3,
    "mars": 3,
    "april": 4,
    "avril": 4,
    "may": 5,
    "mai": 5,
    "june": 6,
    "juin": 6,
    "july": 7,
    "juillet": 7,
    "august": 8,
    "aout": 8,
    "september": 9,
    "septembre": 9,
    "october": 10,
    "octobre": 10,
    "november": 11,
    "novembre": 11,
    "december": 12,
    "decembre": 12,
}
WEEKDAYS = {
    "monday": 0,
    "lundi": 0,
    "tuesday": 1,
    "mardi": 1,
    "wednesday": 2,
    "mercredi": 2,
    "thursday": 3,
    "jeudi": 3,
    "friday": 4,
    "vendredi": 4,
    "saturday": 5,
    "samedi": 5,
    "sunday": 6,
    "dimanche": 6,
}
WEEKDAY_NAMES = {
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "fr": ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"],
}
MONTH_NAMES = {
    "en": [
        "",
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
    "fr": [
        "",
        "janvier",
        "février",
        "mars",
        "avril",
        "mai",
        "juin",
        "juillet",
        "août",
        "septembre",
        "octobre",
        "novembre",
        "décembre",
    ],
}
NUM_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "un": 1,
    "une": 1,
    "deux": 2,
    "trois": 3,
    "quatre": 4,
    "cinq": 5,
    "sept": 7,
    "huit": 8,
    "neuf": 9,
    "dix": 10,
}
_NUM = r"(\d+|" + "|".join(NUM_WORDS) + r")"

# (sku, pattern on folded text, unit). Order matters: the heat-pump heater before the plain one.
SERVICES: list[tuple[str, str, str]] = [
    (
        "WH-HP-270",
        r"(heat[- ]pump|thermodynamique|pompe a chaleur)[^.\n]{0,40}(water heater|chauffe-eau|ballon)"
        r"|(water heater|chauffe-eau|ballon)[^.\n]{0,40}(heat[- ]pump|thermodynamique|pompe a chaleur)",
        "unit",
    ),
    ("WH-200L", r"water heater|chauffe-eau|ballon d'eau chaude|cumulus", "unit"),
    (
        "BATH-RENO-M2",
        r"bathroom renovation|renovat\w* (?:of )?(?:our|my|the) bathroom|renovation (?:de )?(?:la |notre"
        r" |ma )?salle de bains?|refaire (?:la|notre|ma) salle de bains?",
        "m2",
    ),
    ("TILE-M2", r"\btiling\b|carrelage", "m2"),
    ("RAD-STD", r"radiators?\b|radiateurs?\b", "unit"),
    ("TAP-MIX", r"mixer taps?|mitigeurs?", "unit"),
    ("DRAIN-UNBLOCK", r"blocked drain|unblock|deboucher|debouchage|canalisation bouchee", "flat"),
    ("INSUL-PIPE-M", r"pipe insulation|insulat\w*[^.\n]{0,40}pipes|calorifug|isolation des tuyaux", "m"),
    (
        "BOILER-SERVICE",
        r"boiler service|servic\w* (?:of )?(?:our|my|the) boiler|entretien (?:annuel )?(?:de )?"
        r"(?:la |ma |notre )?chaudiere",
        "flat",
    ),
    ("PLB-LEAK", r"repair (?:a |the )?leak|leak repair|reparer (?:une |la )?fuite|reparation de fuite", "flat"),
]
UNSUPPORTED = r"solar panels?|panneaux solaires|toiture|roof repair|ev charger|borne de recharge"

BUSINESS = (
    r"\b(restaurant|bistro|cafe|hotel|shop|boutique|office|bureaux?|company|societe|sarl|sas|entreprise|commerce)\b"
)
ADDRESS_RE = re.compile(
    r"\b\d{1,4}(?:\s?(?:bis|ter))?,?\s+(?:rue|avenue|av\.|boulevard|bd|chemin|impasse|all[ée]e|place|quai|route|"
    r"street|road|lane|way|drive)\b[^\n]{3,80}"
    r"|\b\d{1,4}\s+(?:[A-Za-z][\w'-]*\s+){1,3}(?:street|road|lane|avenue|way|drive)\b[^\n]{0,80}",
    re.I,
)
PHONE_RE = re.compile(
    r"(\+33\s?1(?:[\s.]?\d{2}){4}|\b0\d(?:[\s.]?\d{2}){4}|\+1[\s-]?\d{3}[\s-]?\d{3}[\s-]?\d{4}|\b555-01\d{2}\b)"
)
CONFIRM = r"works for me|please book|go ahead and book|i confirm|confirmed|je confirme|me convient|ok pour|reservez"


def _any(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def classify(text: str) -> Intent:
    t = fold(text)
    if _any(SPAM, t):
        return Intent.spam
    if _any(COMPLAINT, t):
        return Intent.complaint
    if _any(QUOTE, t):
        return Intent.quote_request
    if _any(APPOINTMENT, t):
        return Intent.appointment
    return Intent.other


def language(text: str) -> str:
    t = fold(text)
    fr = sum(len(re.findall(p, t)) for p in FR_MARKERS)
    en = sum(len(re.findall(p, t)) for p in EN_MARKERS)
    return "fr" if fr > en else "en"


def _num(token: str) -> float:
    return float(NUM_WORDS.get(token, token.replace(",", ".") if token else 1))


def services(text: str) -> list[RequestedService]:
    t = fold(text)
    out: list[RequestedService] = []
    seen_wh = False
    for sku, pattern, unit in SERVICES:
        m = re.search(pattern, t)
        if not m:
            continue
        if sku == "WH-200L" and seen_wh:
            continue
        seen_wh = seen_wh or sku.startswith("WH-")
        qty: float | None = None
        if unit == "unit":
            q = re.search(_NUM + r"\s+(?:new\s+|old\s+|cast[- ]iron\s+)?(?:" + pattern + ")", t)
            qty = _num(q.group(1)) if q else 1.0
        elif unit == "m2":
            q = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:m2|sq\.? ?m|square met(?:re|er)s?|metres? carres?)", t)
            qty = _num(q.group(1)) if q else None
        elif unit == "m":
            q = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:m|metres?|meters?|linear metres?)\b(?!2)", t)
            qty = _num(q.group(1)) if q else None
        else:
            qty = 1.0
        out.append(RequestedService(description=sku_description(sku), quantity=qty))
    unsupported = re.search(UNSUPPORTED, t)
    if unsupported:
        out.append(RequestedService(description=unsupported.group(0), quantity=None))
    return out


_DESCRIPTIONS = {
    "WH-HP-270": "heat-pump water heater",
    "WH-200L": "water heater replacement",
    "BATH-RENO-M2": "bathroom renovation",
    "TILE-M2": "tiling",
    "RAD-STD": "radiator replacement",
    "TAP-MIX": "mixer tap",
    "DRAIN-UNBLOCK": "drain unblocking",
    "INSUL-PIPE-M": "pipe insulation",
    "BOILER-SERVICE": "boiler service",
    "PLB-LEAK": "leak repair",
}


def sku_description(sku: str) -> str:
    return _DESCRIPTIONS[sku]


def sku_for(description: str) -> str | None:
    return next((sku for sku, d in _DESCRIPTIONS.items() if d == description), None)


def sku_unit(sku: str) -> str:
    return next(unit for s, _, unit in SERVICES if s == sku)


def property_age(text: str, today: date) -> int | None:
    t = fold(text)
    if re.search(
        r"new[- ]build|newly built|(completed|built|finished) last year|construction neuve|maison neuve|"
        r"livree l'an(nee)? dernier|achevee l'an(nee)? dernier",
        t,
    ):
        return 1
    m = re.search(
        r"(?:built|constructed|completed) in (\d{4})|(?:construite?|batie?|achevee?) en (\d{4})|"
        r"(?:house|flat|home|maison|appartement|apartment) (?:from|de|built in) (\d{4})",
        t,
    )
    if m:
        year = int(next(g for g in m.groups() if g))
        return max(0, today.year - year)
    m = re.search(r"(\d{1,3})[- ]years?[- ]old|(?:a|de|depuis) (\d{1,3}) ans\b", t)
    if m:
        return int(next(g for g in m.groups() if g))
    return None


def _date_or_none(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def dates(text: str, lang: str, today: date) -> tuple[list[date], bool]:
    """Return (dates, ambiguous)."""
    t = fold(text)
    found: list[date] = []
    ambiguous = False
    wd = "(" + "|".join(WEEKDAYS) + r")?\s*(?:the\s+|le\s+)?"
    month = "(" + "|".join(MONTHS) + ")"
    for m in re.finditer(r"\b" + wd + r"(\d{1,2})(?:st|nd|rd|th|er)?\s+(?:of\s+)?" + month + r"\b", t):
        d = _date_or_none(today.year, MONTHS[m.group(3)], int(m.group(2)))
        if d is None:
            ambiguous = True
            continue
        if m.group(1) and WEEKDAYS[m.group(1)] != d.weekday():
            ambiguous = True
        found.append(d)
    for m in re.finditer(r"\b" + wd + month + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b", t):
        d = _date_or_none(today.year, MONTHS[m.group(2)], int(m.group(3)))
        if d is None:
            continue
        if m.group(1) and WEEKDAYS[m.group(1)] != d.weekday():
            ambiguous = True
        if d not in found:
            found.append(d)
    for m in re.finditer(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?![\d/])", t):
        a, b = int(m.group(1)), int(m.group(2))
        if lang == "en" and a <= 12 and b <= 12 and a != b:
            ambiguous = True
            continue
        day, mon = (a, b) if lang == "fr" or a > 12 else (b, a)
        d = _date_or_none(today.year, mon, day)
        if d:
            found.append(d)
    if re.search(r"next week|la semaine prochaine|semaine prochaine", t):
        monday = today + timedelta(days=7 - today.weekday())
        found.extend(monday + timedelta(days=i) for i in range(5))
    if re.search(r"\btomorrow\b|\bdemain\b", t):
        found.append(today + timedelta(days=1))
    if any(d < today for d in found):
        ambiguous = True
    return sorted(set(found)), ambiguous


def clock_time(text: str) -> str | None:
    t = fold(text)
    m = re.search(r"\b(\d{1,2})\s*(am|pm)\b", t)
    if m:
        hour = int(m.group(1)) % 12 + (12 if m.group(2) == "pm" else 0)
        return f"{hour:02d}:00"
    m = re.search(r"\b(\d{1,2})\s*(?:h|:)\s*(\d{2})?\b", t)
    if m and int(m.group(1)) < 24:
        return f"{int(m.group(1)):02d}:{m.group(2) or '00'}"
    return None


def part_of_day(text: str) -> str:
    t = fold(text)
    if re.search(r"morning|matin", t):
        return "morning"
    if re.search(r"afternoon|apres-midi", t):
        return "afternoon"
    return "any"


def triage_email(email: dict[str, Any], now: datetime, tz: ZoneInfo) -> Triage:
    body = email.get("body", "")
    subject = email.get("subject", "")
    current = f"{subject}\n{body}"
    customer_text = "\n".join(
        [h["body"] for h in email.get("thread_history", []) if h.get("direction") == "inbound"] + [current]
    )
    intent = classify(current)
    lang = language(current)
    today = now.date()
    ex = Extraction()
    if intent != Intent.spam:
        addr = ADDRESS_RE.search(customer_text)
        phone = PHONE_RE.search(customer_text)
        ds, ambiguous = dates(body, lang, today)
        hhmm = clock_time(body)
        confirms = None
        if re.search(CONFIRM, fold(body)) and len(ds) == 1 and hhmm and not ambiguous:
            h, mi = (int(x) for x in hhmm.split(":"))
            confirms = datetime.combine(ds[0], time(h, mi), tzinfo=tz)
        ex = Extraction(
            customer_name=email.get("from_name") or None,
            phone=phone.group(0).strip() if phone else None,
            address=addr.group(0).strip().rstrip(".") if addr else None,
            customer_type=CustomerType.business
            if re.search(BUSINESS, fold(customer_text))
            else CustomerType.residential,
            property_age_years=property_age(customer_text, today),
            services=services(customer_text) if intent == Intent.quote_request else [],
            preferred_dates=ds,
            preferred_time=hhmm,
            part_of_day=part_of_day(body),
            date_ambiguous=ambiguous,
            confirms_slot=confirms,
            complaint_summary=_first_sentence(body) if intent == Intent.complaint else None,
        )
    missing: list[str] = []
    if intent == Intent.quote_request:
        if not ex.services:
            missing.append("services")
        if any(s.quantity is None and sku_for(s.description) for s in ex.services):
            missing.append("service_quantity")
        if not ex.address:
            missing.append("address")
        if ex.customer_type != CustomerType.business and ex.property_age_years is None:
            missing.append("property_age_years")
    if intent == Intent.appointment and not ex.preferred_dates and not ex.date_ambiguous:
        missing.append("preferred_dates")
    return Triage(
        intent=intent,
        language=lang,
        confidence=0.9 if intent != Intent.other else 0.5,
        summary=_first_sentence(body)[:300] or subject[:300],
        extraction=ex,
        missing_fields=missing,
    )


def _first_sentence(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    content = [ln for ln in lines if not re.match(r"^(hello|hi|dear|bonjour|madame|monsieur)\b", fold(ln))]
    first = (content or lines or [""])[0]
    return re.split(r"(?<=[.!?])\s", first)[0][:200]


def format_slot(start: datetime, lang: str) -> str:
    names = WEEKDAY_NAMES["fr" if lang == "fr" else "en"]
    months = MONTH_NAMES["fr" if lang == "fr" else "en"]
    end = start + timedelta(hours=2)
    return f"{names[start.weekday()]} {start.day} {months[start.month]}, {start:%H:%M}-{end:%H:%M}"

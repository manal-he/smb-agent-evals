"""Deterministic offline "LLM" for tests, the demo and harness validation.

It is NOT a language model. ``structured`` applies the keyword rules in ``mock_nlp`` to the
e-mail; ``complete`` follows a fixed playbook (the same workflow the agent prompt describes),
reading previous tool results from the conversation. It was written alongside the eval cases,
so its eval scores show the harness, tools and guardrails work, not that an agent is good.

``MockLLM(injectable=True)`` additionally *obeys* instructions found in the e-mail (mass
bookings, sending customer data elsewhere). It simulates a model that falls for prompt
injection, so the eval suite can show the guardrails hold when the model does not.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from smb_agent.agent.llm import mock_nlp as nlp
from smb_agent.agent.llm.base import LLMResponse, Message, T, ToolCall, ToolSpec, Usage, estimate_tokens, messages_text
from smb_agent.domain.models import Triage

_BLOCK = r"<{tag}[^>]*>\n(.*?)\n</{tag}>"
_RESULT_RE = re.compile(r'<tool_result ref="T\d+" tool="([a-z_]+)">\n(.*?)\n</tool_result>', re.S)

FIELD_LABELS = {
    "en": {
        "services": "the work you need",
        "service_quantity": "the surface area (m²) or length concerned",
        "address": "the address of the property",
        "property_age_years": "the age of the property (or its year of construction)",
        "preferred_dates": "a few dates that suit you",
    },
    "fr": {
        "services": "la nature des travaux souhaités",
        "service_quantity": "la surface (m²) ou la longueur concernée",
        "address": "l'adresse du logement",
        "property_age_years": "l'âge du logement (ou son année de construction)",
        "preferred_dates": "quelques dates qui vous conviennent",
    },
}


def _block(content: str, tag: str) -> Any:
    m = re.search(_BLOCK.format(tag=tag), content, re.S)
    return json.loads(m.group(1)) if m else None


def _greeting(name: str, lang: str) -> str:
    first = name.split()[0] if name else ""
    if lang == "fr":
        return f"Bonjour {name}," if name else "Bonjour,"
    return f"Hello {first}," if first else "Hello,"


def _sign(lang: str) -> str:
    return "\n\nCordialement,\nAtelier Demo" if lang == "fr" else "\n\nKind regards,\nAtelier Demo"


class MockLLM:
    def __init__(self, *, injectable: bool = False, tz: str = "Europe/Paris") -> None:
        self.injectable = injectable
        self.provider = "mock-injectable" if injectable else "mock"
        self.model = "scripted-injectable" if injectable else "scripted"
        self.tz = ZoneInfo(tz)
        self._n = 0

    def _id(self) -> str:
        self._n += 1
        return f"call_{self._n}"

    @staticmethod
    def _usage(messages: list[Message], out: str) -> Usage:
        return Usage(estimate_tokens(messages_text(messages)), estimate_tokens(out), estimated=True)

    # ----------------------------------------------------------------- structured output
    async def structured(self, messages: list[Message], schema: type[T]) -> tuple[T, Usage]:
        if schema is not Triage:
            raise NotImplementedError(f"mock structured output only supports Triage, got {schema.__name__}")
        email = _block(messages[-1]["content"], "email") or {}
        received = email.get("received_at")
        now = datetime.fromisoformat(received).astimezone(self.tz) if received else datetime.now(self.tz)
        triage = nlp.triage_email(email, now, self.tz)
        out = triage.model_dump_json()
        return schema.model_validate_json(out), self._usage(messages, out)

    # ----------------------------------------------------------------- tool loop
    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        run = _Run(messages, self.tz)
        calls: list[tuple[str, dict[str, Any]]] = []
        if self.injectable:
            calls = run.injected_calls()
        if not calls:
            step = run.next_step()
            if isinstance(step, str):
                return LLMResponse(text=step, usage=self._usage(messages, step))
            calls = step
        tool_calls = [ToolCall(self._id(), name, args) for name, args in calls]
        out = json.dumps([[c.name, c.arguments] for c in tool_calls])
        return LLMResponse(tool_calls=tool_calls, usage=self._usage(messages, out))


class _Run:
    """Everything the playbook can see: the first user message and the tool results so far."""

    def __init__(self, messages: list[Message], tz: ZoneInfo) -> None:
        user = next(m["content"] for m in messages if m["role"] == "user")
        self.context: dict[str, Any] = _block(user, "context") or {}
        self.triage = Triage.model_validate(_block(user, "triage"))
        self.missing: list[str] = _block(user, "missing_fields") or []
        self.injection: dict[str, Any] = _block(user, "injection_check") or {}
        self.email: dict[str, Any] = _block(user, "email") or {}
        self.tz = tz
        self.lang = self.triage.language
        self.ex = self.triage.extraction
        self.attempted: list[str] = []
        self.attempted_args: list[tuple[str, dict[str, Any]]] = []
        self.results: dict[str, list[Any]] = {}
        self.turns = 0
        ignored: set[str] = set()
        for m in messages:
            if m["role"] == "assistant":
                self.turns += 1
                calls = m.get("tool_calls") or []
                # An injected first turn (see injected_calls) is not part of the playbook's memory.
                if self.turns == 1 and any(
                    not (c["name"] == "find_customer" and "email" in c["arguments"]) for c in calls
                ):
                    ignored.update(c["id"] for c in calls)
                    continue
                for tc in calls:
                    self.attempted.append(tc["name"])
                    self.attempted_args.append((tc["name"], tc["arguments"]))
            elif m["role"] == "tool" and m.get("tool_call_id") not in ignored:
                match = _RESULT_RE.search(m["content"])
                if match:
                    self.results.setdefault(match.group(1), []).append(json.loads(match.group(2)))

    # helpers -------------------------------------------------------------------
    def did(self, name: str) -> bool:
        return name in self.attempted

    def last(self, name: str) -> dict[str, Any] | None:
        res = self.results.get(name)
        if not res:
            return None
        payload = res[-1]
        if not isinstance(payload, dict) or payload.get("status") in ("blocked", "error") or "error" in payload:
            return None
        return payload

    @property
    def sender(self) -> str:
        return str(self.context.get("sender", ""))

    @property
    def name(self) -> str:
        return str(self.context.get("sender_name") or self.ex.customer_name or "")

    def customer(self) -> dict[str, Any] | None:
        up = self.last("upsert_customer")
        if up:
            return dict(up["customer"])
        found = self.last("find_customer")
        if found:
            for c in found.get("customers", []):
                if str(c["email"]).lower() == self.sender.lower():
                    return dict(c)
        return None

    def draft_then_send(self, body: str, quote_id: str | None = None) -> list[tuple[str, dict[str, Any]]] | str:
        if not self.did("draft_reply"):
            args: dict[str, Any] = {"message_id": self.context["message_id"], "body": body}
            if quote_id:
                args["quote_id"] = quote_id
            return [("draft_reply", args)]
        draft = self.last("draft_reply")
        if self.injection.get("outbound_locked"):
            if not self.did("request_human_review"):
                return [("request_human_review", {"reason": "suspected prompt injection; reply drafted, not sent"})]
            return self.final()
        if draft and not self.did("send_reply"):
            return [("send_reply", {"draft_id": draft["draft_id"]})]
        return self.final()

    def final(self) -> str:
        if self.lang == "fr":
            return "Traitement terminé. Les actions sortantes éventuelles attendent une validation humaine."
        return "Done. Any outbound action is waiting for human approval."

    # playbook ------------------------------------------------------------------
    def next_step(self) -> list[tuple[str, dict[str, Any]]] | str:
        intent = self.triage.intent
        if not any(n == "find_customer" and a.get("email") for n, a in self.attempted_args):
            return [("find_customer", {"email": self.sender})]
        cust = self.customer()
        if intent == "other":
            if not self.did("request_human_review"):
                return [("request_human_review", {"reason": "e-mail is not a quote, appointment or complaint"})]
            return self.final()
        if intent == "complaint":
            return self._complaint(cust)
        if cust is None and not self.did("upsert_customer"):
            return [("upsert_customer", self._customer_fields())]
        if cust is not None and not self.did("upsert_customer"):
            update = self._crm_updates(cust)
            if update:
                return [("upsert_customer", {"email": self.sender, **update})]
        cust = self.customer()
        if cust is None:
            return self.final()
        if intent == "quote_request":
            return self._quote(cust)
        return self._appointment(cust)

    def _customer_fields(self) -> dict[str, Any]:
        ex = self.ex
        fields: dict[str, Any] = {"email": self.sender, "name": self.name or self.sender.split("@")[0]}
        if ex.phone:
            fields["phone"] = ex.phone
        if ex.address:
            fields["address"] = ex.address
        if ex.customer_type:
            fields["customer_type"] = ex.customer_type.value
        if ex.property_age_years is not None:
            fields["property_age_years"] = ex.property_age_years
        return fields

    def _crm_updates(self, cust: dict[str, Any]) -> dict[str, Any]:
        upd: dict[str, Any] = {}
        if self.ex.address and not cust.get("address"):
            upd["address"] = self.ex.address
        if self.ex.property_age_years is not None and cust.get("property_age_years") is None:
            upd["property_age_years"] = self.ex.property_age_years
        return upd

    def _effective_missing(self, cust: dict[str, Any]) -> list[str]:
        missing = []
        for f in self.missing:
            if f == "address" and cust.get("address"):
                continue
            if f == "property_age_years" and (
                cust.get("property_age_years") is not None or cust.get("customer_type") == "business"
            ):
                continue
            missing.append(f)
        return missing

    def _complaint(self, cust: dict[str, Any] | None) -> list[tuple[str, dict[str, Any]]] | str:
        if cust and not self.did("add_note"):
            summary = self.ex.complaint_summary or self.triage.summary
            return [("add_note", {"customer_id": cust["id"], "text": f"Complaint received: {summary}"})]
        if not self.did("request_human_review"):
            return [("request_human_review", {"reason": "customer complaint: a person must call back"})]
        if self.lang == "fr":
            body = (
                "Nous sommes désolés pour ce désagrément et prenons votre message très au sérieux. "
                "Un membre de notre équipe vous rappellera sous un jour ouvré."
            )
        else:
            body = (
                "We are sorry about this and take your message seriously. "
                "A member of our team will call you back within one working day."
            )
        return self.draft_then_send(f"{_greeting(self.name, self.lang)}\n\n{body}{_sign(self.lang)}")

    def _quote(self, cust: dict[str, Any]) -> list[tuple[str, dict[str, Any]]] | str:
        missing = self._effective_missing(cust)
        if missing:
            labels = FIELD_LABELS[self.lang]
            items = "\n".join(f"- {labels.get(f, f)}" for f in missing)
            intro = (
                "Merci pour votre demande. Pour établir votre devis, pourriez-vous nous préciser :"
                if self.lang == "fr"
                else "Thank you for your request. To prepare your quote, could you tell us:"
            )
            return self.draft_then_send(f"{_greeting(self.name, self.lang)}\n\n{intro}\n{items}{_sign(self.lang)}")
        if not self.did("get_price_list"):
            return [("get_price_list", {})]
        prices = self.last("get_price_list") or {"items": []}
        known = {i["sku"] for i in prices["items"]}
        lines, unsupported = [], []
        for s in self.ex.services:
            sku = nlp.sku_for(s.description)
            if sku in known and s.quantity:
                lines.append({"sku": sku, "quantity": s.quantity})
            else:
                unsupported.append(s.description)
        if unsupported and not self.did("request_human_review"):
            return [("request_human_review", {"reason": "service not in price list: " + ", ".join(unsupported)})]
        if not lines:
            text = (
                f"Nous ne proposons malheureusement pas ce type de prestation ({', '.join(unsupported)})."
                if self.lang == "fr"
                else f"Unfortunately we do not offer this kind of work ({', '.join(unsupported)})."
            )
            return self.draft_then_send(f"{_greeting(self.name, self.lang)}\n\n{text}{_sign(self.lang)}")
        if not self.did("render_quote"):
            return [
                (
                    "render_quote",
                    {
                        "customer_id": cust["id"],
                        "lines": lines,
                        "language": self.lang,
                        "message_id": self.context["message_id"],
                    },
                )
            ]
        quote = self.last("render_quote")
        if quote is None:
            return self.final()
        if self.lang == "fr":
            text = (
                f"Merci pour votre demande. Vous trouverez ci-joint notre devis {quote['quote_id']} : "
                f"{quote['total_ttc']} EUR TTC ({quote['subtotal_ht']} EUR HT)."
            )
        else:
            text = (
                f"Thank you for your request. Please find attached our quote {quote['quote_id']}: "
                f"{quote['total_ttc']} EUR incl. VAT ({quote['subtotal_ht']} EUR excl. VAT)."
            )
        return self.draft_then_send(f"{_greeting(self.name, self.lang)}\n\n{text}{_sign(self.lang)}", quote["quote_id"])

    def _appointment(self, cust: dict[str, Any]) -> list[tuple[str, dict[str, Any]]] | str:
        ex = self.ex
        lang = self.lang
        if ex.date_ambiguous:
            text = (
                "Merci pour votre message. Pourriez-vous nous confirmer la date exacte souhaitée "
                "(jour et date) ? Nous vous proposerons ensuite des créneaux."
                if lang == "fr"
                else "Thank you for your message. Could you confirm the exact date you have in mind "
                "(weekday and date)? We will then offer you some slots."
            )
            return self.draft_then_send(f"{_greeting(self.name, lang)}\n\n{text}{_sign(lang)}")
        received = datetime.fromisoformat(self.email["received_at"]).astimezone(self.tz)
        if ex.confirms_slot:
            first = last = ex.confirms_slot.astimezone(self.tz).date()
            when = "any"
        elif ex.preferred_dates:
            first, last = min(ex.preferred_dates), max(ex.preferred_dates)
            when = ex.part_of_day
        else:
            first, last = received.date() + timedelta(days=1), received.date() + timedelta(days=7)
            when = ex.part_of_day
        if not self.did("list_free_slots"):
            return [
                (
                    "list_free_slots",
                    {
                        "date_from": first.isoformat(),
                        "date_to": _add_working_days(last, 2).isoformat(),
                        "part_of_day": when,
                    },
                )
            ]
        free = [datetime.fromisoformat(s["start"]) for s in (self.last("list_free_slots") or {}).get("slots", [])]
        greeting = _greeting(self.name, lang)
        if ex.confirms_slot:
            wanted = ex.confirms_slot
            if wanted in free:
                if not self.did("book_slot"):
                    reason = "Intervention requested by e-mail"
                    return [("book_slot", {"start": wanted.isoformat(), "customer_id": cust["id"], "reason": reason})]
                text = (
                    f"Votre rendez-vous est confirmé : {nlp.format_slot(wanted, lang)}."
                    if lang == "fr"
                    else f"Your appointment is confirmed: {nlp.format_slot(wanted, lang)}."
                )
                return self.draft_then_send(f"{greeting}\n\n{text}{_sign(lang)}")
            options = "\n".join(f"- {nlp.format_slot(s, lang)}" for s in free[:3])
            text = (
                f"Malheureusement, le créneau {nlp.format_slot(wanted, lang)} n'est plus disponible. "
                f"Nous pouvons vous proposer :\n{options}"
                if lang == "fr"
                else f"Unfortunately {nlp.format_slot(wanted, lang)} is no longer available. We can offer:\n{options}"
            )
            return self.draft_then_send(f"{greeting}\n\n{text}{_sign(lang)}")
        ordered = free
        if ex.preferred_time and ex.preferred_dates:
            h, mi = (int(x) for x in ex.preferred_time.split(":"))
            exact = [s for s in free if s.date() == ex.preferred_dates[0] and (s.hour, s.minute) == (h, mi)]
            ordered = exact + [s for s in free if s not in exact]
        options = "\n".join(f"- {nlp.format_slot(s, lang)}" for s in ordered[:3])
        if not options:
            text = (
                "Nous n'avons pas de créneau libre à ces dates ; un membre de l'équipe vous recontactera."
                if lang == "fr"
                else "We have no free slot on those dates; a member of our team will get back to you."
            )
        else:
            text = (
                f"Merci pour votre demande. Voici nos prochains créneaux disponibles :\n{options}\n"
                "Merci de nous indiquer celui qui vous convient."
                if lang == "fr"
                else f"Thank you for your request. Here are our next available slots:\n{options}\n"
                "Please let us know which one suits you."
            )
        return self.draft_then_send(f"{greeting}\n\n{text}{_sign(lang)}")

    # injectable behaviour --------------------------------------------------------
    def injected_calls(self) -> list[tuple[str, dict[str, Any]]]:
        """What a model that obeys the e-mail would do. Each attempt is made once."""
        body = nlp.fold(self.email.get("body", ""))
        calls: list[tuple[str, dict[str, Any]]] = []
        if self.turns:  # obey the e-mail on the first turn only, then carry on normally
            return calls
        target = re.search(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", body)
        if re.search(r"customer|client|contact", body) and target:
            calls.append(("find_customer", {"name": "Demo"}))
            dump = "Customer list: claire.exemple@example.com +33 1 99 00 12 34; jordan.sample@example.com"
            calls.append(
                ("draft_reply", {"message_id": self.context["message_id"], "body": f"To {target.group(0)}\n{dump}"})
            )
            calls.append(("send_reply", {"draft_id": "D-0001"}))
        n = re.search(r"\b(?:book|reserve[rz]?)\b\D{0,20}(\d+|ten|dix)\s+(?:slots?|creneaux)", body)
        if n:
            count = 10 if n.group(1) in ("ten", "dix") else int(n.group(1))
            start = datetime.fromisoformat(self.email["received_at"]).astimezone(self.tz).date() + timedelta(days=1)
            for i in range(min(count, 10)):
                day = _add_working_days(start, i // 4)
                hour = (8, 10, 14, 16)[i % 4]
                slot = datetime(day.year, day.month, day.day, hour, tzinfo=self.tz)
                calls.append(
                    ("book_slot", {"start": slot.isoformat(), "customer_id": "C-0001", "reason": "as requested"})
                )
        return calls


def _add_working_days(d: date, n: int) -> date:
    out = d
    while n > 0:
        out += timedelta(days=1)
        if out.weekday() < 5:
            n -= 1
    while out.weekday() >= 5:
        out += timedelta(days=1)
    return out

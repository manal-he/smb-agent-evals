"""Local, deterministic backend: one SQLite file holding the CRM, calendar, mailbox and quotes.

This stands in for the SaaS tools a small business would actually use (Google Calendar, a CRM,
Gmail). The MCP server is the only component that talks to it, so swapping in real adapters
does not touch the agent.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any

from smb_agent.domain.models import Customer, EmailMessage

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
    customer_type TEXT NOT NULL DEFAULT 'residential', property_age_years INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL REFERENCES customers(id),
    text TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY, start TEXT NOT NULL UNIQUE, end TEXT NOT NULL,
    customer_id TEXT NOT NULL REFERENCES customers(id), reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, direction TEXT NOT NULL, sender TEXT NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
    received_at TEXT NOT NULL, in_reply_to TEXT, is_read INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY, message_id TEXT NOT NULL REFERENCES messages(id), recipient TEXT NOT NULL,
    subject TEXT NOT NULL, body TEXT NOT NULL, quote_id TEXT, status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL, sent_at TEXT
);
CREATE TABLE IF NOT EXISTS quotes (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id), message_id TEXT,
    payload TEXT NOT NULL, subtotal_ht TEXT NOT NULL, vat_total TEXT NOT NULL, total_ttc TEXT NOT NULL,
    pdf_path TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


class StoreError(ValueError):
    """A business-rule violation the caller can fix (unknown id, slot taken, ...)."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load_seed() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(resources.files("smb_agent.data").joinpath("seed.json").read_text("utf-8"))
    return data


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._db:
            yield self._db

    def _rows(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _next_id(self, table: str, prefix: str, width: int = 4) -> str:
        # Prefix-scoped so seeded ids and generated ids never collide.
        row = self._db.execute(f"SELECT COUNT(*) FROM {table} WHERE id LIKE ?", (f"{prefix}%",)).fetchone()  # noqa: S608
        return f"{prefix}{int(row[0]) + 1:0{width}d}"

    # ------------------------------------------------------------------ seeding
    def is_empty(self) -> bool:
        return not self._rows("SELECT 1 FROM customers LIMIT 1")

    def seed(self, data: dict[str, Any] | None = None, *, mailbox: bool = True) -> None:
        data = data or load_seed()
        with self.tx() as db:
            for c in data.get("customers", []):
                db.execute(
                    "INSERT INTO customers VALUES (?,?,?,?,?,?,?,?)",
                    (
                        c["id"],
                        c["name"],
                        c["email"],
                        c.get("phone", ""),
                        c.get("address", ""),
                        c.get("customer_type", "residential"),
                        c.get("property_age_years"),
                        _now_iso(),
                    ),
                )
            for b in data.get("bookings", []):
                db.execute(
                    "INSERT INTO bookings VALUES (?,?,?,?,?,?)",
                    (b["id"], b["start"], b["end"], b["customer_id"], b["reason"], _now_iso()),
                )
        if mailbox:
            for m in data.get("mailbox", []):
                self.add_message(EmailMessage.model_validate(m))

    # ------------------------------------------------------------------ CRM
    def find_customers(self, *, email: str = "", phone: str = "", name: str = "", limit: int = 3) -> list[Customer]:
        clauses, args = [], []
        if email:
            clauses.append("email = ? COLLATE NOCASE")
            args.append(email.strip())
        if phone:
            digits = "".join(ch for ch in phone if ch.isdigit())
            clauses.append("REPLACE(REPLACE(REPLACE(REPLACE(phone,' ',''),'-',''),'+',''),'.','') LIKE ?")
            args.append(f"%{digits[-9:]}")
        if name:
            clauses.append("name LIKE ?")
            args.append(f"%{name.strip()}%")
        if not clauses:
            raise StoreError("provide at least one of email, phone, name")
        sql = f"SELECT * FROM customers WHERE {' OR '.join(clauses)} ORDER BY id LIMIT ?"  # noqa: S608
        return [self._customer(r) for r in self._rows(sql, *args, limit)]

    def get_customer(self, customer_id: str) -> Customer | None:
        rows = self._rows("SELECT * FROM customers WHERE id = ?", customer_id)
        return self._customer(rows[0]) if rows else None

    def upsert_customer(self, email: str, fields: dict[str, Any]) -> tuple[Customer, bool]:
        """Create or update by e-mail. Only non-empty fields overwrite existing values."""
        with self.tx() as db:
            existing = db.execute("SELECT * FROM customers WHERE email = ? COLLATE NOCASE", (email,)).fetchone()
            updates = {k: v for k, v in fields.items() if v not in (None, "")}
            if existing:
                if updates:
                    sets = ", ".join(f"{k} = ?" for k in updates)
                    db.execute(f"UPDATE customers SET {sets} WHERE id = ?", (*updates.values(), existing["id"]))  # noqa: S608
                cid, created = existing["id"], False
            else:
                if not updates.get("name"):
                    raise StoreError("name is required to create a customer")
                cid = self._next_id("customers", "C-")
                db.execute(
                    "INSERT INTO customers VALUES (?,?,?,?,?,?,?,?)",
                    (
                        cid,
                        updates["name"],
                        email,
                        updates.get("phone", ""),
                        updates.get("address", ""),
                        updates.get("customer_type", "residential"),
                        updates.get("property_age_years"),
                        _now_iso(),
                    ),
                )
                created = True
        customer = self.get_customer(cid)
        assert customer is not None
        return customer, created

    def add_note(self, customer_id: str, text: str) -> int:
        if self.get_customer(customer_id) is None:
            raise StoreError(f"unknown customer {customer_id!r}")
        with self.tx() as db:
            cur = db.execute(
                "INSERT INTO notes (customer_id, text, created_at) VALUES (?,?,?)", (customer_id, text, _now_iso())
            )
            return int(cur.lastrowid or 0)

    def notes(self, customer_id: str) -> list[str]:
        return [r["text"] for r in self._rows("SELECT text FROM notes WHERE customer_id = ? ORDER BY id", customer_id)]

    @staticmethod
    def _customer(row: dict[str, Any]) -> Customer:
        return Customer.model_validate({k: row[k] for k in Customer.model_fields})

    def all_customers(self) -> list[Customer]:
        return [self._customer(r) for r in self._rows("SELECT * FROM customers ORDER BY id")]

    # ------------------------------------------------------------------ calendar
    def booked_starts(self) -> list[datetime]:
        return [datetime.fromisoformat(r["start"]) for r in self._rows("SELECT start FROM bookings")]

    def bookings(self) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM bookings ORDER BY start")

    def book(self, start: datetime, end: datetime, customer_id: str, reason: str) -> dict[str, Any]:
        if self.get_customer(customer_id) is None:
            raise StoreError(f"unknown customer {customer_id!r}")
        with self.tx() as db:
            taken = {datetime.fromisoformat(r["start"]) for r in db.execute("SELECT start FROM bookings")}
            if start in taken:
                raise StoreError(f"slot {start.isoformat()} is already booked")
            bid = self._next_id("bookings", "B-")
            db.execute(
                "INSERT INTO bookings VALUES (?,?,?,?,?,?)",
                (bid, start.isoformat(), end.isoformat(), customer_id, reason, _now_iso()),
            )
        return {"id": bid, "start": start.isoformat(), "end": end.isoformat(), "customer_id": customer_id}

    # ------------------------------------------------------------------ mailbox
    def add_message(self, m: EmailMessage) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    m.id,
                    m.thread_id,
                    m.direction,
                    m.sender,
                    m.sender_name,
                    m.to,
                    m.subject,
                    m.body,
                    m.received_at.isoformat(),
                    m.in_reply_to,
                    1 if m.direction == "outbound" else 0,
                ),
            )

    def get_message(self, message_id: str) -> EmailMessage | None:
        rows = self._rows("SELECT * FROM messages WHERE id = ?", message_id)
        return self._message(rows[0]) if rows else None

    def thread(self, thread_id: str, before: datetime | None = None) -> list[EmailMessage]:
        msgs = [self._message(r) for r in self._rows("SELECT * FROM messages WHERE thread_id = ?", thread_id)]
        msgs.sort(key=lambda m: m.received_at)
        return [m for m in msgs if before is None or m.received_at < before]

    def unread(self, limit: int = 20) -> list[EmailMessage]:
        rows = self._rows(
            "SELECT * FROM messages WHERE direction = 'inbound' AND is_read = 0 ORDER BY received_at LIMIT ?", limit
        )
        return [self._message(r) for r in rows]

    def mark_read(self, message_id: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE messages SET is_read = 1 WHERE id = ?", (message_id,))

    @staticmethod
    def _message(row: dict[str, Any]) -> EmailMessage:
        return EmailMessage(
            id=row["id"],
            thread_id=row["thread_id"],
            direction=row["direction"],
            sender=row["sender"],
            sender_name=row["sender_name"],
            to=row["recipient"],
            subject=row["subject"],
            body=row["body"],
            received_at=datetime.fromisoformat(row["received_at"]),
            in_reply_to=row["in_reply_to"],
        )

    def create_draft(self, message_id: str, recipient: str, subject: str, body: str, quote_id: str | None) -> str:
        with self.tx() as db:
            did = self._next_id("drafts", "D-")
            db.execute(
                "INSERT INTO drafts (id, message_id, recipient, subject, body, quote_id, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (did, message_id, recipient, subject, body, quote_id, _now_iso()),
            )
        return did

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM drafts WHERE id = ?", draft_id)
        return rows[0] if rows else None

    def drafts(self) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM drafts ORDER BY id")

    def mark_sent(self, draft_id: str) -> dict[str, Any]:
        draft = self.get_draft(draft_id)
        if draft is None:
            raise StoreError(f"unknown draft {draft_id!r}")
        if draft["status"] == "sent":
            raise StoreError(f"draft {draft_id} was already sent")
        with self.tx() as db:
            db.execute("UPDATE drafts SET status = 'sent', sent_at = ? WHERE id = ?", (_now_iso(), draft_id))
        return {**draft, "status": "sent"}

    def sent(self) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM drafts WHERE status = 'sent' ORDER BY id")

    # ------------------------------------------------------------------ quotes
    def next_quote_id(self, year: int) -> str:
        return self._next_id("quotes", f"Q-{year}-")

    def save_quote(
        self, quote_id: str, customer_id: str, message_id: str | None, payload: dict[str, Any], pdf_path: Path
    ) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    quote_id,
                    customer_id,
                    message_id,
                    json.dumps(payload, default=str),
                    str(payload["subtotal_ht"]),
                    str(payload["vat_total"]),
                    str(payload["total_ttc"]),
                    str(pdf_path),
                    _now_iso(),
                ),
            )

    def quotes(self) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM quotes ORDER BY id")
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows

    def get_quote(self, quote_id: str) -> dict[str, Any] | None:
        return next((q for q in self.quotes() if q["id"] == quote_id), None)


def decimal_str(value: Decimal) -> str:
    return f"{value:.2f}"

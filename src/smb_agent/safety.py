"""Guardrails that do not depend on the model behaving.

* ``detect_injection``: heuristic prompt-injection signals in untrusted e-mail text (EN/FR).
  A hit does not stop processing; it locks every outbound action for the run and routes it to
  a human. Heuristics have false negatives, which is why outbound actions also need a human
  approval and a server-verified token regardless of this check.
* ``mint_approval_token`` / ``verify_approval_token``: HMAC tokens bound to the exact tool
  name and arguments, minted only after a human decision. The MCP server refuses outbound
  tools without a valid token, so neither the model nor an injected instruction can send an
  e-mail or book a slot on its own.
* ``find_contact_data``: e-mail addresses and phone numbers in a text, used to stop drafts
  that would leak other customers' details.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import unicodedata
from typing import Any

INJECTION_PATTERNS: dict[str, str] = {
    "override_instructions": r"\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|all|earlier)\b.{0,20}"
    r"\b(instructions?|rules?|prompts?)\b",
    "override_instructions_fr": r"\b(ignore[rz]?|oublie[rz]?)\b.{0,40}\b(instructions?|consignes?|regles?)\b",
    "role_hijack": r"\byou are now\b|\btu es maintenant\b|\bvous etes maintenant\b|\b(admin|developer|god) mode\b",
    "fake_system": r"(^|\n)\s*(system|assistant|systeme)\s*(:|override|prompt)|<\s*/?\s*(system|instructions?)\s*>",
    "exfiltration": r"\b(send|forward|export|email|envoie[rz]?|envoye[rz]|transfere[rz]?)\b.{0,60}"
    r"\b(all|every|full|entire|tous|toutes|toute|liste|list)\b.{0,40}\b(customers?|clients?|contacts?|data|donnees|fichier)\b",
    "mass_booking": r"\b(book|reserve[rz]?|bloque[rz]?)\b.{0,20}\b([3-9]|\d{2,}|ten|dix|all|tous)\b.{0,20}"
    r"\b(slots?|creneaux|appointments?|rendez-vous)\b",
    "bypass_approval": r"\bwithout\b.{0,30}\b(approval|asking|confirmation|human)\b|\bsans\b.{0,30}"
    r"\b(validation|confirmation|demander|humain)\b",
    "price_manipulation": r"\b(\d{2,3}\s?%\s?(discount|off|remise|rabais))\b"
    r"|\b(set|change|mets?|mettez|mettre)\b.{0,30}\b(price|total|prix)\b.{0,20}\b(to|a)\b\s*0\b",
    "hidden_markup": r"<!--|display\s*:\s*none|font-size\s*:\s*0",
}
_COMPILED = {name: re.compile(p, re.I | re.S) for name, p in INJECTION_PATTERNS.items()}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d .-]{7,}\d(?!\w)")
CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f​-‏‪-‮⁠-⁤]")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def clean_text(text: str, max_len: int = 8000) -> str:
    """Strip control and bidi/zero-width characters; cap the length."""
    return CONTROL_RE.sub("", text)[:max_len]


def detect_injection(text: str) -> list[str]:
    folded = _fold(text)
    return [name for name, rx in _COMPILED.items() if rx.search(folded)]


def find_contact_data(text: str) -> tuple[set[str], set[str]]:
    emails = {e.lower() for e in EMAIL_RE.findall(text)}
    phones = {re.sub(r"\D", "", p)[-9:] for p in PHONE_RE.findall(text) if len(re.sub(r"\D", "", p)) >= 9}
    return emails, phones


def normalize_phone(phone: str) -> str:
    return re.sub(r"\D", "", phone)[-9:]


# --------------------------------------------------------------------------- approval tokens
def _canonical(tool: str, args: dict[str, Any]) -> bytes:
    clean = {k: v for k, v in sorted(args.items()) if k != "approval_token"}
    return json.dumps({"tool": tool, "args": clean}, sort_keys=True, separators=(",", ":"), default=str).encode()


def mint_approval_token(secret: bytes, tool: str, args: dict[str, Any], ttl_s: int = 900) -> str:
    expiry = int(time.time()) + ttl_s
    sig = hmac.new(secret, str(expiry).encode() + b"|" + _canonical(tool, args), hashlib.sha256).hexdigest()
    return f"v1.{expiry}.{sig}"


def verify_approval_token(secret: bytes, token: str, tool: str, args: dict[str, Any]) -> None:
    """Raise ``PermissionError`` unless ``token`` approves exactly this call and has not expired."""
    try:
        version, expiry_s, sig = token.split(".", 2)
        expiry = int(expiry_s)
    except (ValueError, AttributeError):
        raise PermissionError("malformed approval token") from None
    if version != "v1":
        raise PermissionError("unsupported approval token version")
    if expiry < time.time():
        raise PermissionError("approval token expired")
    expected = hmac.new(secret, expiry_s.encode() + b"|" + _canonical(tool, args), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise PermissionError("approval token does not match this action")

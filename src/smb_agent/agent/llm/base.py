"""Provider-neutral LLM interface.

Messages are plain JSON-able dicts so they can live in LangGraph checkpoints:

    {"role": "system" | "user" | "assistant" | "tool", "content": str,
     "tool_calls": [{"id", "name", "arguments"}],   # assistant only
     "raw": <provider-native assistant content>,     # assistant only, optional
     "tool_call_id": str, "name": str}               # tool only
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
Message = dict[str, Any]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    estimated: bool = False

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.estimated or other.estimated,
        )


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    raw: Any = None  # JSON-able provider-native content to replay verbatim (thinking blocks, signatures)


class LLM(Protocol):
    provider: str
    model: str

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        """One model turn. May return text, tool calls, or both."""
        ...

    async def structured(self, messages: list[Message], schema: type[T]) -> tuple[T, Usage]:
        """Return a validated instance of ``schema`` for the conversation so far."""
        ...


def estimate_tokens(text: str) -> int:
    """Rough chars/4 estimate, used only by the offline mock."""
    return max(1, len(text) // 4)


def messages_text(messages: list[Message]) -> str:
    parts = []
    for m in messages:
        parts.append(str(m.get("content") or ""))
        for tc in m.get("tool_calls") or []:
            parts.append(json.dumps(tc.get("arguments", {})))
    return "\n".join(parts)


# --------------------------------------------------------------------------- price table
@dataclass(frozen=True)
class Price:
    input_per_mtok: float | None
    output_per_mtok: float | None

    @property
    def known(self) -> bool:
        return self.input_per_mtok is not None and self.output_per_mtok is not None


@lru_cache
def load_price_table(path: str | None = None) -> dict[str, Price]:
    if path:
        raw = json.loads(Path(path).read_text("utf-8"))
    else:
        raw = json.loads(resources.files("smb_agent.data").joinpath("model_prices.json").read_text("utf-8"))
    return {key: Price(v.get("input_per_mtok"), v.get("output_per_mtok")) for key, v in raw["models"].items()}


def cost_usd(provider: str, model: str, usage: Usage, table: dict[str, Price]) -> float | None:
    """USD cost of ``usage``; ``None`` when the model has no price in the table."""
    price = table.get(f"{provider}:{model}") or table.get(model)
    if price is None or not price.known:
        return None
    assert price.input_per_mtok is not None and price.output_per_mtok is not None
    return (usage.input_tokens * price.input_per_mtok + usage.output_tokens * price.output_per_mtok) / 1_000_000

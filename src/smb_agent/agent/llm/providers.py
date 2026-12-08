"""Real LLM providers behind the ``LLM`` protocol. SDKs are imported lazily (optional extras).

* ``openai``: OpenAI Chat Completions (``pip install -e ".[openai]"``).
* ``mistral``: Mistral's OpenAI-compatible endpoint, same client (``.[openai]``).
* ``anthropic``: Anthropic Messages API (``.[anthropic]``).
* ``gemini`` / ``vertex``: Google Gen AI SDK, Gemini API key or Vertex AI with ADC (``.[gemini]``).

Structured output uses a forced tool call (``submit_<schema>``) on every provider: it is the
one mechanism all four support, and the result is validated with pydantic either way.
"""

from __future__ import annotations

import json
import os
from typing import Any

from smb_agent.agent.llm.base import LLMResponse, Message, T, ToolCall, ToolSpec, Usage

MAX_OUTPUT_TOKENS = 2048


def _submit_tool(schema: type[T]) -> ToolSpec:
    return ToolSpec(
        name=f"submit_{schema.__name__.lower()}",
        description=f"Return the {schema.__name__} result.",
        parameters=schema.model_json_schema(),
    )


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"_unparseable_arguments": str(raw)[:500]}
    return value if isinstance(value, dict) else {"value": value}


# --------------------------------------------------------------------------- OpenAI-compatible
def to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.get("content") or None}
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])},
                    }
                    for tc in m["tool_calls"]
                ]
            out.append(msg)
        elif m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def to_openai_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in tools
    ]


class OpenAICompatibleLLM:
    def __init__(
        self,
        provider: str,
        model: str,
        api_key: str,
        base_url: str | None = None,
        temperature: float = 0.0,
        force_tool_choice: str = "named",
    ) -> None:
        from openai import AsyncOpenAI

        self.provider = provider
        self.model = model
        self.temperature = temperature
        self.force_tool_choice = force_tool_choice
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    async def _create(self, messages: list[Message], tools: list[ToolSpec], tool_choice: Any = None) -> Any:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages),
            "temperature": self.temperature,
            "max_tokens": MAX_OUTPUT_TOKENS,
        }
        if tools:
            kwargs["tools"] = to_openai_tools(tools)
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
        return await self.client.chat.completions.create(**kwargs)

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        resp = await self._create(messages, tools)
        msg = resp.choices[0].message
        calls = [ToolCall(tc.id, tc.function.name, _parse_args(tc.function.arguments)) for tc in msg.tool_calls or []]
        usage = Usage(resp.usage.prompt_tokens, resp.usage.completion_tokens) if resp.usage else Usage()
        return LLMResponse(text=msg.content or "", tool_calls=calls, usage=usage)

    async def structured(self, messages: list[Message], schema: type[T]) -> tuple[T, Usage]:
        tool = _submit_tool(schema)
        choice: Any = (
            {"type": "function", "function": {"name": tool.name}} if self.force_tool_choice == "named" else "any"
        )
        resp = await self._create(messages, [tool], tool_choice=choice)
        msg = resp.choices[0].message
        if not msg.tool_calls:
            raise ValueError(f"{self.provider} returned no structured output")
        usage = Usage(resp.usage.prompt_tokens, resp.usage.completion_tokens) if resp.usage else Usage()
        return schema.model_validate(_parse_args(msg.tool_calls[0].function.arguments)), usage


# --------------------------------------------------------------------------- Anthropic
def to_anthropic(messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "system":
            continue
        if m["role"] == "assistant":
            if m.get("raw"):
                content = m["raw"]  # replay thinking / tool_use blocks verbatim
            else:
                content = ([{"type": "text", "text": m["content"]}] if m.get("content") else []) + [
                    {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]}
                    for tc in m.get("tool_calls") or []
                ]
            out.append({"role": "assistant", "content": content})
        elif m["role"] == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)  # consecutive results share one user turn
            else:
                out.append({"role": "user", "content": [block]})
        else:
            out.append({"role": "user", "content": m["content"]})
    return system, out


class AnthropicLLM:
    provider = "anthropic"

    def __init__(self, model: str, api_key: str, temperature: float = 0.0) -> None:
        from anthropic import AsyncAnthropic

        self.model = model
        self.temperature = temperature
        self.client = AsyncAnthropic(api_key=api_key or None)

    async def _create(self, messages: list[Message], tools: list[ToolSpec], tool_choice: Any = None) -> Any:
        system, msgs = to_anthropic(messages)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": system,
            "messages": msgs,
            "temperature": self.temperature,
        }
        if tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        return await self.client.messages.create(**kwargs)

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        resp = await self._create(messages, tools)
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        raw = [b.model_dump(mode="json", exclude_none=True) for b in resp.content]
        return LLMResponse(text, calls, Usage(resp.usage.input_tokens, resp.usage.output_tokens), raw=raw)

    async def structured(self, messages: list[Message], schema: type[T]) -> tuple[T, Usage]:
        tool = _submit_tool(schema)
        resp = await self._create(messages, [tool], tool_choice={"type": "tool", "name": tool.name})
        block = next((b for b in resp.content if b.type == "tool_use"), None)
        if block is None:
            raise ValueError("anthropic returned no structured output")
        return schema.model_validate(block.input), Usage(resp.usage.input_tokens, resp.usage.output_tokens)


# --------------------------------------------------------------------------- Gemini / Vertex
class GeminiLLM:
    def __init__(
        self, provider: str, model: str, api_key: str, project: str, location: str, temperature: float
    ) -> None:
        from google import genai

        self.provider = provider
        self.model = model
        self.temperature = temperature
        if provider == "vertex":
            self.client = genai.Client(vertexai=True, project=project or None, location=location)
        else:
            self.client = genai.Client(api_key=api_key or None)

    def _contents(self, messages: list[Message]) -> tuple[str, list[Any]]:
        from google.genai import types

        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        contents: list[Any] = []
        for m in messages:
            if m["role"] == "system":
                continue
            if m["role"] == "assistant":
                if m.get("raw"):
                    contents.append(types.Content.model_validate(m["raw"]))  # keeps thought signatures
                    continue
                parts = [types.Part(text=m["content"])] if m.get("content") else []
                parts += [
                    types.Part(function_call=types.FunctionCall(id=tc["id"], name=tc["name"], args=tc["arguments"]))
                    for tc in m.get("tool_calls") or []
                ]
                contents.append(types.Content(role="model", parts=parts))
            elif m["role"] == "tool":
                part = types.Part.from_function_response(name=m["name"], response={"result": m["content"]})
                if contents and contents[-1].role == "user" and contents[-1].parts[0].function_response:
                    contents[-1].parts.append(part)
                else:
                    contents.append(types.Content(role="user", parts=[part]))
            else:
                contents.append(types.Content(role="user", parts=[types.Part(text=m["content"])]))
        return system, contents

    def _config(self, system: str, tools: list[ToolSpec], force: str | None = None) -> Any:
        from google.genai import types

        cfg: dict[str, Any] = {
            "system_instruction": system or None,
            "temperature": self.temperature,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if tools:
            cfg["tools"] = [
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name, description=t.description, parameters_json_schema=t.parameters
                        )
                        for t in tools
                    ]
                )
            ]
        if force:
            cfg["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="ANY", allowed_function_names=[force])
            )
        return types.GenerateContentConfig(**cfg)

    @staticmethod
    def _usage(resp: Any) -> Usage:
        um = resp.usage_metadata
        if um is None:
            return Usage()
        return Usage(um.prompt_token_count or 0, (um.candidates_token_count or 0) + (um.thoughts_token_count or 0))

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        system, contents = self._contents(messages)
        resp = await self.client.aio.models.generate_content(
            model=self.model, contents=contents, config=self._config(system, tools)
        )
        content = resp.candidates[0].content if resp.candidates else None
        calls = [
            ToolCall(fc.id or f"{fc.name}_{i}", fc.name, dict(fc.args or {}))
            for i, fc in enumerate(resp.function_calls or [])
        ]
        text = "".join(p.text for p in (content.parts or []) if p.text and not p.thought) if content else ""
        raw = content.model_dump(mode="json", exclude_none=True) if content else None
        return LLMResponse(text, calls, self._usage(resp), raw=raw)

    async def structured(self, messages: list[Message], schema: type[T]) -> tuple[T, Usage]:
        tool = _submit_tool(schema)
        system, contents = self._contents(messages)
        resp = await self.client.aio.models.generate_content(
            model=self.model, contents=contents, config=self._config(system, [tool], force=tool.name)
        )
        calls = resp.function_calls or []
        if not calls:
            raise ValueError("gemini returned no structured output")
        return schema.model_validate(dict(calls[0].args or {})), self._usage(resp)


DEFAULT_MODELS = {
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-sonnet-4-5",
    "gemini": "gemini-2.5-flash",
    "vertex": "gemini-2.5-flash",
    "mistral": "mistral-small-latest",
}
KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GOOGLE_API_KEY",
    "mistral": "MISTRAL_API_KEY",
}


def make_provider(provider: str, model: str, api_key: str, *, project: str, location: str, temperature: float) -> Any:
    model = model or DEFAULT_MODELS[provider]
    key = api_key or os.environ.get(KEY_ENV.get(provider, ""), "")
    if provider == "openai":
        return OpenAICompatibleLLM("openai", model, key, temperature=temperature)
    if provider == "mistral":
        return OpenAICompatibleLLM(
            "mistral",
            model,
            key,
            base_url="https://api.mistral.ai/v1",
            temperature=temperature,
            force_tool_choice="any",
        )
    if provider == "anthropic":
        return AnthropicLLM(model, key, temperature)
    if provider in ("gemini", "vertex"):
        return GeminiLLM(provider, model, key, project, location, temperature)
    raise ValueError(f"unknown LLM provider {provider!r}")

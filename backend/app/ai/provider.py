"""One small interface over two model providers: Claude (Anthropic API) and Gemini (Google GenAI).

The rest of the AI code never touches an SDK directly. It needs two things:

* ``generate_json``: one request whose answer must match a JSON schema (call reviews).
* ``step``: one turn of a tool-using conversation (the copilot). Conversation history is kept in the
  provider's own message format, so provider-specific content (Claude thinking blocks, Gemini thought
  signatures) is passed back unchanged on the next turn, as both APIs require.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import Settings
from app.utils.logging import get_logger

log = get_logger("app.ai.provider")


class AIError(Exception):
    """A model request failed. ``str(exc)`` is safe to show to an operator (no keys, no raw payloads)."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    # Write actions pause the conversation until an operator approves them.
    requires_approval: bool = False


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolOutcome:
    call: ToolCall
    content: str
    is_error: bool = False


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    native: Any = None  # the provider's own assistant message, appended to the history as is


class LLMProvider(Protocol):
    name: str
    model: str

    async def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]: ...

    async def step(self, *, system: str, history: list[Any], tools: list[ToolSpec]) -> AssistantTurn: ...

    def user_message(self, text: str) -> Any: ...

    def tool_results_message(self, outcomes: list[ToolOutcome]) -> Any: ...


# --------------------------------------------------------------------------- Claude

CLAUDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeProvider:
    """Claude through the official ``anthropic`` SDK (async client, Messages API)."""

    name = "claude"

    def __init__(self, api_key: str, model: str) -> None:
        import anthropic

        self._anthropic = anthropic
        self.model = model
        # The SDK retries connection errors, 429 and 5xx by itself (max_retries).
        self._client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=2, timeout=90.0)

    async def _create(self, **params: Any) -> Any:
        anthropic = self._anthropic
        try:
            # Server-side fallback: if a safety classifier declines, the API retries on a fallback model.
            response = await self._client.beta.messages.create(
                model=self.model, betas=[CLAUDE_FALLBACK_BETA], fallbacks="default", **params
            )
        except anthropic.AuthenticationError as exc:
            raise AIError("The Anthropic API key was rejected. Check ANTHROPIC_API_KEY.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise AIError("The Anthropic API key is not allowed to use this model.") from exc
        except anthropic.NotFoundError as exc:
            raise AIError(f"The Claude model {self.model} was not found. Check CLAUDE_MODEL.") from exc
        except anthropic.RateLimitError as exc:
            raise AIError("Claude is rate limited or out of credit right now. Try again shortly.") from exc
        except anthropic.APIStatusError as exc:
            log.warning("ai.claude_error", status=exc.status_code, request_id=getattr(exc, "request_id", None))
            raise AIError(f"Claude returned an error ({exc.status_code}).") from exc
        except anthropic.APIConnectionError as exc:
            raise AIError("Could not reach the Anthropic API.") from exc
        if response.stop_reason == "refusal":
            raise AIError("Claude declined this request.")
        if response.stop_reason == "max_tokens":
            raise AIError("The answer was too long and was cut off.")
        return response

    async def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        response = await self._create(
            max_tokens=8000,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise AIError("Claude returned malformed JSON.") from exc

    async def step(self, *, system: str, history: list[Any], tools: list[ToolSpec]) -> AssistantTurn:
        response = await self._create(
            max_tokens=16000,
            # The system prompt and tool list never change, so they are cached across turns.
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            tools=[
                {"name": t.name, "description": t.description, "input_schema": t.input_schema, "strict": True}
                for t in tools
            ],
            messages=history,
            output_config={"effort": "medium"},
        )
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        calls = [
            ToolCall(id=b.id, name=b.name, input=dict(b.input or {})) for b in response.content if b.type == "tool_use"
        ]
        # Every block (thinking included) goes back unchanged on the next request.
        native = {"role": "assistant", "content": [b.to_dict() for b in response.content]}
        return AssistantTurn(text=text, tool_calls=calls, native=native)

    def user_message(self, text: str) -> Any:
        return {"role": "user", "content": text}

    def tool_results_message(self, outcomes: list[ToolOutcome]) -> Any:
        return {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": o.call.id, "content": o.content, "is_error": o.is_error}
                for o in outcomes
            ],
        }


# --------------------------------------------------------------------------- Gemini


class GeminiProvider:
    """Gemini through the ``google-genai`` SDK (the same SDK the voice agent uses)."""

    name = "gemini"

    def __init__(self, api_key: str, model: str) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self.model = model
        self._client = genai.Client(api_key=api_key)

    async def _generate(self, contents: Any, config: Any) -> Any:
        from google.genai import errors

        try:
            return await self._client.aio.models.generate_content(model=self.model, contents=contents, config=config)
        except errors.APIError as exc:
            log.warning("ai.gemini_error", status=exc.code)
            if exc.code == 429:
                raise AIError("Gemini is rate limited or over its spending cap (ai.studio/spend).") from exc
            if exc.code in (401, 403):
                raise AIError("The Google API key was rejected. Check GOOGLE_API_KEY.") from exc
            if exc.code == 404:
                raise AIError(
                    f"The Gemini model {self.model} is not available to this key. Set GEMINI_TEXT_MODEL."
                ) from exc
            raise AIError(f"Gemini returned an error ({exc.code}).") from exc
        except OSError as exc:
            raise AIError("Could not reach the Gemini API.") from exc

    async def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        types = self._types
        response = await self._generate(
            prompt,
            types.GenerateContentConfig(
                system_instruction=system, response_mime_type="application/json", response_json_schema=schema
            ),
        )
        try:
            return json.loads(response.text or "")
        except json.JSONDecodeError as exc:
            raise AIError("Gemini returned malformed JSON.") from exc

    async def step(self, *, system: str, history: list[Any], tools: list[ToolSpec]) -> AssistantTurn:
        types = self._types
        declarations = [
            types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.input_schema)
            for t in tools
        ]
        response = await self._generate(
            history,
            types.GenerateContentConfig(
                system_instruction=system,
                tools=[types.Tool(function_declarations=declarations)],
                # We run the tools ourselves (some need an operator's approval first).
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        if not response.candidates or response.candidates[0].content is None:
            raise AIError("Gemini returned no answer.")
        content = response.candidates[0].content
        parts = content.parts or []
        text = "".join(p.text for p in parts if p.text and not p.thought).strip()
        calls = [
            ToolCall(
                id=p.function_call.id or f"call_{i}", name=p.function_call.name or "", input=p.function_call.args or {}
            )
            for i, p in enumerate(parts)
            if p.function_call is not None
        ]
        return AssistantTurn(text=text, tool_calls=calls, native=content)

    def user_message(self, text: str) -> Any:
        types = self._types
        return types.Content(role="user", parts=[types.Part.from_text(text=text)])

    def tool_results_message(self, outcomes: list[ToolOutcome]) -> Any:
        types = self._types
        parts = [
            types.Part(
                function_response=types.FunctionResponse(
                    id=None if o.call.id.startswith("call_") else o.call.id,
                    name=o.call.name,
                    response={"error": o.content} if o.is_error else {"result": o.content},
                )
            )
            for o in outcomes
        ]
        return types.Content(role="user", parts=parts)


def build_provider(settings: Settings) -> LLMProvider | None:
    """The configured provider, or None when no AI key is set (the features then report themselves off)."""
    choice = settings.text_ai_provider
    if choice == "claude" and settings.anthropic_api_key is not None:
        return ClaudeProvider(settings.anthropic_api_key.get_secret_value(), settings.claude_model)
    if choice == "gemini" and settings.google_api_key is not None:
        return GeminiProvider(settings.google_api_key.get_secret_value(), settings.gemini_text_model)
    return None

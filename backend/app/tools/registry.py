"""The central tool registry: names, descriptions, argument schemas, handlers, policies.

Only tools registered here can run. Argument schemas come from Pydantic
models, so the schema Gemini sees and the validation the backend applies can
never drift apart.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from google.genai import types
from pydantic import BaseModel, ConfigDict

from app.agent.workflow import Precondition

if TYPE_CHECKING:
    from app.tools.context import ToolContext


class ToolArgs(BaseModel):
    """Base for tool arguments: unknown fields are rejected, strings trimmed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoArgs(ToolArgs):
    pass


class ToolError(Exception):
    """A handled failure with a code and a message the agent can act on."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


Handler = Callable[[Any, "ToolContext"], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[ToolArgs]
    handler: Handler
    side_effect: bool = False  # creates or changes something outside the call state
    precondition: Precondition | None = None
    timeout_s: float | None = None  # None: the configured default


def _inline_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema with ``$ref``s inlined and titles removed (smaller, and portable to Gemini)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                target = copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]])
                rest = {k: v for k, v in node.items() if k != "$ref"}
                return resolve({**target, **rest})
            options = node.get("anyOf")
            if isinstance(options, list) and {"type": "null"} in options and len(options) == 2:
                # Optional[X]: not listed in "required" already; describe it as plain X.
                other = next(o for o in options if o != {"type": "null"})
                rest = {k: v for k, v in node.items() if k not in ("anyOf", "default")}
                return resolve({**other, **rest})
            return {k: resolve(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    resolved = resolve(schema)
    resolved.setdefault("properties", {})
    resolved.pop("additionalProperties", None)
    return resolved


class ToolRegistry:
    def __init__(self, specs: Iterable[ToolSpec]) -> None:
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs:
            if spec.name in self._specs:
                raise ValueError(f"duplicate tool {spec.name}")
            self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    @property
    def names(self) -> list[str]:
        return list(self._specs)

    def gemini_tools(self) -> list[types.Tool]:
        declarations = [
            types.FunctionDeclaration(
                name=spec.name,
                description=spec.description,
                parameters_json_schema=_inline_schema(spec.args_model),
                # The conversation waits for the result: the agent must not talk past an unknown outcome.
                behavior=types.Behavior.BLOCKING,
            )
            for spec in self._specs.values()
        ]
        return [types.Tool(function_declarations=declarations)]

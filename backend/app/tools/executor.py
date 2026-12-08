"""Runs one Gemini function call safely and returns the matching function response.

Order of checks: registered tool → valid arguments (Pydantic) → workflow
precondition → duplicate side effect → handler under a timeout. Every outcome,
including failures, becomes a structured response addressed to the original
function-call ID, so the model always learns what really happened.

Side-effecting handlers are shielded from cancellation and timeouts: once a
booking is being written it finishes, and the state records the outcome even
if the caller interrupted or the response could not be delivered.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

from google.genai import types
from pydantic import ValidationError

from app.agent.workflow import derive_stage, next_step
from app.tools.context import ToolContext
from app.tools.registry import ToolError, ToolRegistry, ToolSpec
from app.utils.logging import get_logger

log = get_logger("app.tools")


@dataclass
class ToolOutcome:
    response: types.FunctionResponse
    status: str  # ok | error | invalid_arguments | not_allowed | unknown_tool | timeout | duplicate
    duration_ms: float
    side_effect: bool


def _response(call_id: str | None, name: str, body: dict[str, Any]) -> types.FunctionResponse:
    return types.FunctionResponse(id=call_id, name=name, response=body)


class ToolExecutor:
    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    async def execute(self, call: types.FunctionCall, ctx: ToolContext) -> ToolOutcome:
        started = time.perf_counter()
        name = call.name or ""
        spec = self.registry.get(name)
        status, body = await self._run(spec, call, ctx) if spec else ("unknown_tool", self._unknown(name))
        if spec is not None:
            ctx.state.stage = derive_stage(ctx.state)
        body["next_step"] = next_step(ctx.state)
        if ctx.settings.demo_mode:
            body["simulated"] = True
        duration = round((time.perf_counter() - started) * 1000, 1)
        log.info(
            "tool.executed",
            tool=name,
            status=status,
            duration_ms=duration,
            stage=ctx.state.stage.value,
            arg_names=sorted((call.args or {}).keys()),  # names only: values may hold personal data
        )
        return ToolOutcome(_response(call.id, name, body), status, duration, bool(spec and spec.side_effect))

    def _unknown(self, name: str) -> dict[str, Any]:
        log.warning("tool.unknown", tool=name[:64])
        return {"ok": False, "error": {"code": "unknown_tool", "message": "No such tool."}}

    async def _run(self, spec: ToolSpec, call: types.FunctionCall, ctx: ToolContext) -> tuple[str, dict[str, Any]]:
        try:
            args = spec.args_model.model_validate(call.args or {})
        except ValidationError as exc:
            problems = [
                {"field": ".".join(str(p) for p in e["loc"]) or "(arguments)", "problem": e["msg"]}
                for e in exc.errors(include_input=False, include_url=False)
            ]
            return "invalid_arguments", {
                "ok": False,
                "error": {"code": "invalid_arguments", "message": "Arguments were not valid.", "problems": problems},
            }

        if spec.precondition is not None:
            reason = spec.precondition(ctx.state)
            if reason:
                return "not_allowed", {"ok": False, "error": {"code": "not_allowed_now", "message": reason}}

        idempotency_key = f"{spec.name}:{json.dumps(args.model_dump(mode='json'), sort_keys=True)}"
        if spec.side_effect and idempotency_key in ctx.completed_side_effects:
            return "duplicate", {**ctx.completed_side_effects[idempotency_key], "duplicate_request": True}

        timeout = spec.timeout_s or ctx.settings.tool_timeout_seconds
        work = asyncio.ensure_future(spec.handler(args, ctx))
        try:
            if spec.side_effect:
                # Never abandon a side effect half-way: shield it from timeouts and cancellation.
                result = await asyncio.wait_for(asyncio.shield(work), timeout)
            else:
                result = await asyncio.wait_for(work, timeout)
        except TimeoutError:
            if spec.side_effect:
                work.add_done_callback(lambda _: None)  # it completes in the background; state records it
                return "timeout", {
                    "ok": False,
                    "error": {
                        "code": "still_processing",
                        "message": "This is taking longer than expected. Do not repeat it; check the status shortly.",
                    },
                }
            return "timeout", {"ok": False, "error": {"code": "timeout", "message": "The lookup took too long."}}
        except ToolError as exc:
            return "error", {"ok": False, "error": {"code": exc.code, "message": exc.message, **exc.details}}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("tool.failed", tool=spec.name, error_type=type(exc).__name__)
            return "error", {"ok": False, "error": {"code": "internal_error", "message": "The tool failed."}}

        performed = result.pop("performed", True)
        body = {"ok": True, "result": result}
        if spec.side_effect and performed:
            ctx.completed_side_effects[idempotency_key] = body
        return "ok", body

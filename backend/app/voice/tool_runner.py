"""Runs Gemini tool calls for one phone call, off the audio path.

* Tool calls run in a background task, so the bridge keeps streaming audio and
  noticing barge-ins while a tool works.
* Calls for one phone call run one at a time (a lock), in the order Gemini sent
  them, so handlers never race on the call state.
* When Gemini cancels calls (the caller spoke over a pending tool call), their
  responses are not sent. A cancelled call that already *changed* something
  (booking, cancellation, transfer) is reported to Gemini as a system note, so
  the agent never believes an action did not happen when it did.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable

from google.genai import types

from app.agent.state import CallStateStore
from app.tools.context import ToolContext
from app.tools.executor import ToolExecutor
from app.utils.logging import get_logger
from app.voice.call_lifecycle import CallLifecycleStore

log = get_logger("app.voice.tools")

SendResponses = Callable[[list[types.FunctionResponse]], Awaitable[None]]
SendNote = Callable[[str], Awaitable[None]]
# (tool name, "running" or the outcome status, workflow stage): for live progress on browser calls.
OnProgress = Callable[[str, str, str], Awaitable[None]]


class ToolRunner:
    def __init__(
        self,
        *,
        executor: ToolExecutor,
        ctx: ToolContext,
        send_responses: SendResponses,
        send_note: SendNote,
        state_store: CallStateStore | None,
        calls: CallLifecycleStore | None,
        on_progress: OnProgress | None = None,
    ) -> None:
        self._executor = executor
        self.ctx = ctx
        self._send_responses = send_responses
        self._send_note = send_note
        self._state_store = state_store
        self._calls = calls
        self._on_progress = on_progress
        self._lock = asyncio.Lock()
        self._cancelled: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self.executed = 0

    @property
    def busy(self) -> bool:
        return any(not t.done() for t in self._tasks)

    def submit(self, calls: tuple[types.FunctionCall, ...]) -> None:
        task = asyncio.create_task(self._run_batch(calls), name="tool_batch")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def cancel(self, ids: tuple[str, ...]) -> None:
        self._cancelled.update(ids)
        log.info("tools.cancelled_by_gemini", ids=list(ids))

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def wait_idle(self) -> None:
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _run_batch(self, calls: tuple[types.FunctionCall, ...]) -> None:
        responses: list[types.FunctionResponse] = []
        async with self._lock:
            for call in calls:
                if call.id in self._cancelled:
                    continue
                await self._progress(call.name or "", "running")
                outcome = await self._executor.execute(call, self.ctx)
                self.executed += 1
                await self._persist(call, outcome.status, outcome.duration_ms)
                await self._progress(call.name or "", outcome.status)
                if call.id in self._cancelled:
                    # Cancelled while running: say nothing unless something changed.
                    if outcome.side_effect and outcome.status in ("ok", "timeout"):
                        await self._note_after_cancel(call.name or "", outcome.response.response or {})
                    continue
                responses.append(outcome.response)
        if responses:
            try:
                await self._send_responses(responses)
            except Exception as exc:  # noqa: BLE001 - the session may have just closed
                log.warning("tools.response_not_delivered", error_type=type(exc).__name__)

    async def _progress(self, name: str, status: str) -> None:
        if self._on_progress is None:
            return
        try:
            await self._on_progress(name, status, self.ctx.state.stage.value)
        except Exception as exc:  # noqa: BLE001 - progress display must never affect the call
            log.debug("tools.progress_failed", error_type=type(exc).__name__)

    async def _note_after_cancel(self, name: str, body: dict) -> None:
        note = (
            f"[System note] An action you requested finished even though the caller spoke over it: {name} "
            f"returned {json.dumps(body.get('result') or body.get('error'))}. Take this into account."
        )
        try:
            await self._send_note(note)
        except Exception as exc:  # noqa: BLE001
            log.warning("tools.note_not_delivered", error_type=type(exc).__name__)

    async def _persist(self, call: types.FunctionCall, status: str, duration_ms: float) -> None:
        try:
            if self._state_store is not None:
                await self._state_store.save(self.ctx.state)
            if self._calls is not None:
                await self._calls.append_tool_log(
                    self.ctx.state.call_sid,
                    {"tool": call.name, "status": status, "duration_ms": duration_ms, "stage": self.ctx.state.stage},
                )
                await self._calls.set_fields(self.ctx.state.call_sid, workflow_stage=self.ctx.state.stage.value)
            events = self.ctx.services.events
            if events is not None:
                await events.publish(
                    "call.tool",
                    call_sid=self.ctx.state.call_sid,
                    tool=call.name,
                    status=status,
                    duration_ms=duration_ms,
                    stage=self.ctx.state.stage.value,
                )
        except Exception as exc:  # noqa: BLE001 - storage problems must not break the call
            log.warning("tools.persist_failed", error_type=type(exc).__name__)

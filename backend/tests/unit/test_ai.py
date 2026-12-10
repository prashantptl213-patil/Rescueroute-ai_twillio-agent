"""AI features without a real model: provider selection, review validation, and the copilot's agent loop."""

from __future__ import annotations

from typing import Any

import pytest

from app.ai.copilot import TOOLS, Copilot, PendingApprovalError
from app.ai.provider import AIError, AssistantTurn, ToolCall, ToolOutcome, ToolSpec
from app.ai.review import REVIEW_SCHEMA, ReviewResult
from app.services.bookings import InvalidTransitionError
from tests.conftest import make_settings


class ScriptedProvider:
    """Plays back prepared assistant turns and records every request, like a model would receive it."""

    name = "fake"
    model = "fake-model"

    def __init__(self, turns: list[AssistantTurn | Exception] | None = None, review: dict | None = None) -> None:
        self.turns = list(turns or [])
        self.review = review
        self.requests: list[list[Any]] = []

    async def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompt = prompt
        if self.review is None:
            raise AIError("no review scripted")
        return self.review

    async def step(self, *, system: str, history: list[Any], tools: list[ToolSpec]) -> AssistantTurn:
        self.requests.append(list(history))
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        turn.native = {"role": "assistant", "text": turn.text, "calls": [c.name for c in turn.tool_calls]}
        return turn

    def user_message(self, text: str) -> Any:
        return {"role": "user", "text": text}

    def tool_results_message(self, outcomes: list[ToolOutcome]) -> Any:
        return {"role": "tool", "results": [(o.call.name, o.is_error, o.content) for o in outcomes]}


def call(name: str, **args: Any) -> ToolCall:
    return ToolCall(id=f"id-{name}", name=name, input=args)


def turn(text: str = "", *calls: ToolCall) -> AssistantTurn:
    return AssistantTurn(text=text, tool_calls=list(calls))


class FakeTools:
    """Stands in for the database tools."""

    def __init__(self) -> None:
        self.status = "CONFIRMED"
        self.ran: list[tuple[str, dict, str]] = []

    async def run(self, name: str, args: dict[str, Any], *, actor: str) -> Any:
        self.ran.append((name, args, actor))
        if name == "get_booking":
            if args["reference"] != "RR-AAAAAA":
                raise LookupError("No booking")
            return {"reference": "RR-AAAAAA", "status": self.status}
        if name == "update_booking_status":
            previous, self.status = self.status, args["status"]
            return {"reference": args["reference"], "previous": previous, "status": self.status, "done": True}
        return []

    async def check_status_change(self, args: dict[str, Any]) -> str:
        if args["status"] not in {"ASSIGNED", "CANCELLED"}:
            raise InvalidTransitionError(f"RR-AAAAAA is {self.status}; allowed next statuses: ASSIGNED, CANCELLED")
        return f"Change booking {args['reference']} from {self.status} to {args['status']}"


# --------------------------------------------------------------------------- provider selection


def test_provider_choice_follows_the_keys() -> None:
    google = "AIza" + "k" * 35
    assert make_settings().text_ai_provider is None
    assert make_settings(google_api_key=google).text_ai_provider == "gemini"
    assert make_settings(google_api_key=google, anthropic_api_key="sk-ant-x").text_ai_provider == "claude"
    assert make_settings(
        google_api_key=google, anthropic_api_key="sk-ant-x", ai_provider="gemini"
    ).text_ai_provider == ("gemini")
    assert make_settings(google_api_key=google, ai_provider="claude").text_ai_provider is None  # no Anthropic key
    assert make_settings(anthropic_api_key="sk-ant-x", ai_provider="off").text_ai_provider is None
    assert make_settings(anthropic_api_key="  ").text_ai_provider is None  # blank means unset
    report = make_settings(anthropic_api_key="sk-ant-x").feature_report()["ai"]
    assert report["configured"] is True and "sk-ant-x" not in str(report)


def test_tool_schemas_are_strict() -> None:
    """Strict tool use needs closed objects with every property required (optional ones accept null)."""
    for spec in TOOLS:
        schema = spec.input_schema
        assert schema["additionalProperties"] is False, spec.name
        assert set(schema["required"]) == set(schema["properties"]), spec.name
    assert [t.name for t in TOOLS if t.requires_approval] == ["update_booking_status"]
    assert REVIEW_SCHEMA["additionalProperties"] is False
    assert set(REVIEW_SCHEMA["required"]) == set(REVIEW_SCHEMA["properties"])


def test_review_result_is_validated_and_clamped() -> None:
    raw = {
        "summary": " Caller with a dead battery was booked. ",
        "caller_need": "dead battery",
        "outcome": "booked",
        "sentiment": "neutral",
        "sentiment_reason": "calm",
        "quality_score": 140,
        "checks": {"asked_about_safety_first": "yes"},
        "issues": [f"issue {i}" for i in range(9)],
        "follow_up": "",
    }
    result = ReviewResult.model_validate(raw)
    assert result.quality_score == 100 and len(result.issues) == 5 and result.summary.startswith("Caller")
    with pytest.raises(ValueError):
        ReviewResult.model_validate({**raw, "outcome": "made_up"})


# --------------------------------------------------------------------------- the copilot loop


async def test_read_tools_run_and_the_answer_comes_back() -> None:
    provider = ScriptedProvider([turn("", call("get_booking", reference="RR-AAAAAA")), turn("It is CONFIRMED.")])
    tools = FakeTools()
    copilot = Copilot(provider, tools)  # type: ignore[arg-type]
    conversation = copilot.conversation(None)
    reply = await copilot.send(conversation, "Status of RR-AAAAAA?", actor="operator:dashboard")
    assert reply["reply"] == "It is CONFIRMED." and reply["pending_action"] is None and reply["error"] is None
    assert reply["steps"] == [
        {"tool": "get_booking", "input": {"reference": "RR-AAAAAA"}, "status": "ok", "summary": "RR-AAAAAA"}
    ]
    # The second request carried the tool result back to the model.
    assert provider.requests[1][-1]["results"][0][0] == "get_booking"
    assert tools.ran[0][2] == "copilot:dashboard"  # audited as the copilot acting for this operator


async def test_changes_wait_for_approval() -> None:
    provider = ScriptedProvider(
        [
            turn("I'll assign it.", call("update_booking_status", reference="RR-AAAAAA", status="ASSIGNED", note=None)),
            turn("Done: RR-AAAAAA is now ASSIGNED."),
        ]
    )
    tools = FakeTools()
    copilot = Copilot(provider, tools)  # type: ignore[arg-type]
    conversation = copilot.conversation(None)

    first = await copilot.send(conversation, "Assign RR-AAAAAA", actor="operator:dashboard")
    pending = first["pending_action"]
    assert pending["description"] == "Change booking RR-AAAAAA from CONFIRMED to ASSIGNED"
    assert tools.status == "CONFIRMED" and tools.ran == []  # nothing happened yet
    with pytest.raises(PendingApprovalError):
        await copilot.send(conversation, "hello?", actor="operator:dashboard")
    with pytest.raises(LookupError):
        await copilot.decide(conversation, "wrong-id", True, actor="operator:dashboard")

    second = await copilot.decide(conversation, pending["id"], True, actor="operator:dashboard")
    assert tools.status == "ASSIGNED" and second["reply"].startswith("Done")
    assert second["steps"][0]["status"] == "approved" and second["pending_action"] is None


async def test_rejected_changes_are_not_made() -> None:
    provider = ScriptedProvider(
        [
            turn("", call("update_booking_status", reference="RR-AAAAAA", status="CANCELLED", note="duplicate")),
            turn("OK, I left it unchanged."),
        ]
    )
    tools = FakeTools()
    copilot = Copilot(provider, tools)  # type: ignore[arg-type]
    conversation = copilot.conversation(None)
    pending = (await copilot.send(conversation, "Cancel it", actor="operator:dashboard"))["pending_action"]
    reply = await copilot.decide(conversation, pending["id"], False, actor="operator:dashboard")
    assert tools.status == "CONFIRMED" and reply["steps"][0]["status"] == "rejected"
    assert "rejected" in provider.requests[-1][-1]["results"][0][2]


async def test_invalid_changes_are_refused_before_asking() -> None:
    provider = ScriptedProvider(
        [
            turn("", call("update_booking_status", reference="RR-AAAAAA", status="COMPLETED", note=None)),
            turn("That move is not allowed from CONFIRMED."),
        ]
    )
    copilot = Copilot(provider, FakeTools())  # type: ignore[arg-type]
    reply = await copilot.send(copilot.conversation(None), "Complete it", actor="operator:dashboard")
    assert reply["pending_action"] is None and reply["steps"][0]["status"] == "error"
    assert provider.requests[1][-1]["results"][0][1] is True  # sent back as an error result


async def test_provider_errors_leave_a_usable_conversation() -> None:
    provider = ScriptedProvider([AIError("Claude is rate limited."), turn("Hello again.")])
    copilot = Copilot(provider, FakeTools())  # type: ignore[arg-type]
    conversation = copilot.conversation(None)
    failed = await copilot.send(conversation, "first", actor="operator:dashboard")
    assert failed["error"] == "Claude is rate limited." and conversation.history == []
    ok = await copilot.send(conversation, "second", actor="operator:dashboard")
    assert ok["reply"] == "Hello again." and provider.requests[-1] == [{"role": "user", "text": "second"}]


async def test_runaway_loops_stop() -> None:
    provider = ScriptedProvider([turn("", call("search_bookings", status=None, limit=None)) for _ in range(3)])
    copilot = Copilot(provider, FakeTools(), max_steps=3)  # type: ignore[arg-type]
    conversation = copilot.conversation(None)
    reply = await copilot.send(conversation, "loop", actor="operator:dashboard")
    assert "stopped after 3 steps" in reply["reply"] and conversation.history == []

"""Operator API for the AI features: the copilot conversation and AI call reviews."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Request, status
from pydantic import BaseModel, Field

from app.ai.copilot import Copilot, PendingApprovalError
from app.ai.provider import AIError
from app.ai.review import review_call
from app.api.auth import Operator

router = APIRouter(prefix="/api", tags=["ai"])
CallSid = Annotated[str, Path(pattern=r"^CA[A-Za-z0-9]{32}$")]
ConversationId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{8,32}$")]


class CopilotMessage(BaseModel):
    conversation_id: str | None = Field(default=None, max_length=32)
    message: str = Field(min_length=1, max_length=2000)


class CopilotDecision(BaseModel):
    conversation_id: str = Field(max_length=32)
    approve: bool


def _copilot(request: Request) -> Copilot:
    copilot = getattr(request.app.state, "copilot", None)
    if copilot is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The copilot is not configured: set ANTHROPIC_API_KEY or GOOGLE_API_KEY (and ENABLE_COPILOT=true).",
        )
    return copilot


@router.get("/ai/status")
async def ai_status(request: Request, _: Operator) -> dict[str, Any]:
    settings = request.app.state.settings
    provider = getattr(request.app.state, "ai_provider", None)
    return {
        "provider": provider.name if provider else None,
        "model": provider.model if provider else None,
        "copilot": getattr(request.app.state, "copilot", None) is not None,
        "call_review": getattr(request.app.state, "call_reviewer", None) is not None,
        "setting": settings.ai_provider,
    }


@router.post("/copilot/messages")
async def copilot_message(body: CopilotMessage, request: Request, actor: Operator) -> dict[str, Any]:
    copilot = _copilot(request)
    conversation = copilot.conversation(body.conversation_id)
    try:
        return await copilot.send(conversation, body.message.strip(), actor=actor)
    except PendingApprovalError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/copilot/actions/{action_id}")
async def copilot_decision(
    action_id: ConversationId, body: CopilotDecision, request: Request, actor: Operator
) -> dict[str, Any]:
    copilot = _copilot(request)
    conversation = copilot.get(body.conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found or expired")
    try:
        return await copilot.decide(conversation, action_id, body.approve, actor=actor)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such pending action") from exc


@router.delete("/copilot/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def copilot_forget(conversation_id: ConversationId, request: Request, _: Operator) -> None:
    _copilot(request).forget(conversation_id)


@router.post("/calls/{call_sid}/review")
async def rerun_review(call_sid: CallSid, request: Request, _: Operator) -> dict[str, Any]:
    reviewer = getattr(request.app.state, "call_reviewer", None)
    if reviewer is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "AI call review is not configured: set ANTHROPIC_API_KEY or GOOGLE_API_KEY.",
        )
    try:
        review = await review_call(reviewer.provider, request.app.state.database.sessionmaker, call_sid, force=True)
    except AIError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    if review is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No archived call with caller speech to review")
    return review

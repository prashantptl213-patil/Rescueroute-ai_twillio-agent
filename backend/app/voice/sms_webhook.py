"""``POST /sms/status``: Twilio Messaging delivery status callbacks (signed)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request, Response, status

from app.utils.logging import get_logger
from app.voice.twilio_signature import TwilioForm

router = APIRouter(prefix="/sms", tags=["sms"])
log = get_logger("app.sms.webhook")

_MESSAGE_SID = re.compile(r"^(SM|MM)[0-9a-f]{32}$")


@router.post("/status", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def sms_status(form: TwilioForm, request: Request) -> Response:
    sid = str(form.get("MessageSid") or "")
    message_status = str(form.get("MessageStatus") or form.get("SmsStatus") or "")
    error_code = str(form.get("ErrorCode") or "") or None
    if not _MESSAGE_SID.match(sid) or not message_status:
        log.warning("sms.status.invalid_params")
        return Response(status_code=status.HTTP_204_NO_CONTENT)  # retrying cannot fix it
    notifications = getattr(request.app.state, "notifications", None)
    if notifications is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    try:
        await notifications.record_status(sid, message_status, error_code)
    except Exception as exc:  # noqa: BLE001
        log.error("sms.status.store_failed", error_type=type(exc).__name__)
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)  # Twilio retries
    return Response(status_code=status.HTTP_204_NO_CONTENT)

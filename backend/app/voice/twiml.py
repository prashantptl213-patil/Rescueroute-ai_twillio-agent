"""TwiML documents returned to Twilio or pushed onto live calls."""

from __future__ import annotations

from twilio.twiml.voice_response import Connect, Stream, VoiceResponse

LANGUAGE = "en-US"
MEDIA_STREAM_PATH = "/ws/media"

GREETING = (
    "Hello, you have reached RescueRoute, an A.I. roadside assistance agent. "
    "This is a hackathon demonstration. Service providers are simulated, and no real vehicle will be sent."
)
SAFETY_NOTICE = "If you or anyone else is in danger, please hang up and call your local emergency number now."
PHASE1_TEST_MESSAGE = "Your call reached our server successfully. The voice assistant is not switched on yet. Goodbye."
FAILURE_MESSAGE = (
    "Sorry, RescueRoute is having a technical problem and cannot take your call right now. "
    "If you are in danger, please hang up and call your local emergency number."
)
BUSY_MESSAGE = (
    "Sorry, all RescueRoute lines are busy right now. Please try again in a few minutes. "
    "If you are in danger, please hang up and call your local emergency number."
)
DROPPED_MESSAGE = (
    "Sorry, we lost the connection to the RescueRoute assistant and have to end this call. "
    "Please call again. If you are in danger, please call your local emergency number."
)
TIME_LIMIT_MESSAGE = "This call has reached its time limit. Thank you for calling RescueRoute. Goodbye."


def _say_and_hang_up(*messages: str) -> VoiceResponse:
    response = VoiceResponse()
    for message in messages:
        response.say(message, language=LANGUAGE)
    response.hangup()
    return response


def greeting_twiml() -> VoiceResponse:
    """Phase 1 connectivity test: disclose, give the safety notice, confirm, hang up."""
    response = VoiceResponse()
    response.say(GREETING, language=LANGUAGE)
    response.pause(length=1)
    response.say(SAFETY_NOTICE, language=LANGUAGE)
    response.pause(length=1)
    response.say(PHASE1_TEST_MESSAGE, language=LANGUAGE)
    response.hangup()
    return response


def media_stream_twiml(ws_origin: str, stream_token: str) -> VoiceResponse:
    """Bridge the call to ``/ws/media``.

    The single-use token travels as a ``<Parameter>`` (Stream URLs may not
    carry query strings) and arrives in the ``start`` message. When the
    server closes the WebSocket, Twilio continues with the TwiML after
    ``<Connect>``: here, a hang-up.
    """
    response = VoiceResponse()
    connect = Connect()
    stream = Stream(url=ws_origin + MEDIA_STREAM_PATH)
    stream.parameter(name="token", value=stream_token)
    connect.append(stream)
    response.append(connect)
    response.hangup()
    return response


def failure_twiml() -> VoiceResponse:
    return _say_and_hang_up(FAILURE_MESSAGE)


def busy_twiml() -> VoiceResponse:
    return _say_and_hang_up(BUSY_MESSAGE)


def dropped_twiml() -> VoiceResponse:
    return _say_and_hang_up(DROPPED_MESSAGE)


HANDOFF_FAILED_MESSAGE = (
    "Sorry, we could not reach a person right now. Please call back, and in an emergency call your local "
    "emergency number. Goodbye."
)


def handoff_twiml(number: str, caller_id: str | None = None, whisper_url: str | None = None) -> VoiceResponse:
    """Transfer the caller to a human; if nobody answers, say so instead of dropping the call.

    ``whisper_url`` is played to the person answering (a call summary) before the caller is connected.
    """
    response = VoiceResponse()
    response.say("Connecting you to a member of our team now. Please stay on the line.", language=LANGUAGE)
    dial = response.dial(caller_id=caller_id, timeout=25)
    dial.number(number, url=whisper_url) if whisper_url else dial.number(number)
    response.say(HANDOFF_FAILED_MESSAGE, language=LANGUAGE)
    response.hangup()
    return response


def rate_limited_twiml(emergency_number: str) -> VoiceResponse:
    return _say_and_hang_up(
        "We have received several calls from this number in a short time. Please wait a few minutes and call "
        f"again. If this is an emergency, hang up and call {emergency_number}. Goodbye."
    )


def time_limit_twiml() -> VoiceResponse:
    return _say_and_hang_up(TIME_LIMIT_MESSAGE)

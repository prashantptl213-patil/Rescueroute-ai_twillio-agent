"""Top-level API router. Later phases register their routers here."""

from fastapi import APIRouter

from app.api import ai, bookings, dashboard, health, location, outbound
from app.voice import handoff, sms_webhook, twilio_stream, twilio_webhook, web_call

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(location.router)
api_router.include_router(bookings.router)
api_router.include_router(dashboard.router)
api_router.include_router(outbound.router)
api_router.include_router(twilio_webhook.router)
api_router.include_router(twilio_stream.router)
api_router.include_router(sms_webhook.router)
api_router.include_router(handoff.router)
api_router.include_router(web_call.router)
api_router.include_router(ai.router)

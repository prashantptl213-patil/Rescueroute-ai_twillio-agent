"""Top-level API router. Later phases register their routers here."""

from fastapi import APIRouter

from app.api import bookings, health, location
from app.voice import twilio_stream, twilio_webhook

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(location.router)
api_router.include_router(bookings.router)
api_router.include_router(twilio_webhook.router)
api_router.include_router(twilio_stream.router)

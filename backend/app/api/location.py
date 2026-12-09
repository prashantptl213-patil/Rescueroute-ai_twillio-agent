"""The page a caller opens from the location-sharing text message.

``GET /l/{token}`` shows what will be shared and a Share button. Nothing is
read until the caller taps it, and then the browser asks for permission too.
``POST /l/{token}`` stores the position for the call (single use). The page
uses a strict Content-Security-Policy with a per-response nonce and loads
nothing from third parties.
"""

from __future__ import annotations

import html
import re
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from app.services.location_link import InvalidSharedLocationError, LocationLinks
from app.utils.logging import get_logger

log = get_logger("app.api.location")

router = APIRouter(tags=["location"])

_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")


class SharedPosition(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy: float = Field(gt=0, le=100_000)


def _links(request: Request) -> LocationLinks | None:
    tools = getattr(request.app.state, "tools", None)
    return getattr(getattr(tools, "services", None), "links", None)


def _page(body: str, nonce: str, status: int = 200) -> HTMLResponse:
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>RescueRoute: share your location</title>
<style nonce="{nonce}">
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:32rem;margin:2rem auto;padding:0 1rem;
line-height:1.5;color:#111}}
button{{font-size:1.15rem;padding:.9rem 1.4rem;border-radius:.6rem;border:0;background:#0b5fff;color:#fff;width:100%}}
button:disabled{{background:#888}} .note{{color:#555;font-size:.9rem}} #status{{margin-top:1rem;font-weight:600}}
</style></head><body>{body}</body></html>"""
    headers = {
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Permissions-Policy": "geolocation=(self)",
    }
    return HTMLResponse(document, status_code=status, headers=headers)


SCRIPT = """
const statusEl = document.getElementById("status");
const button = document.getElementById("share");
const say = (text) => { statusEl.textContent = text; };
const fallback = "Please tell the agent where you are.";
button.addEventListener("click", () => {
  if (!navigator.geolocation) { say("This browser cannot share a location. " + fallback); return; }
  button.disabled = true;
  say("Finding your position...");
  navigator.geolocation.getCurrentPosition(async (pos) => {
    const c = pos.coords;
    try {
      const r = await fetch(button.dataset.post, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({latitude: c.latitude, longitude: c.longitude, accuracy: c.accuracy}),
      });
      say(r.ok ? "Location sent. You can return to the call." : "This link has expired. " + fallback);
    } catch (e) { say("Could not send. " + fallback); button.disabled = false; }
  }, () => {
    say("Location permission was not given. You can tell the agent where you are instead.");
    button.disabled = false;
  }, {enableHighAccuracy: true, timeout: 20000, maximumAge: 30000});
});
"""

EXPIRED = """<h1>This link has expired</h1>
<p>Location links work once and only for a short time. If you are still on the call, tell the agent where you are,
or ask for a new link.</p>"""


@router.get("/l/{token}", include_in_schema=False)
async def location_page(token: str, request: Request) -> HTMLResponse:
    nonce = secrets.token_urlsafe(16)
    links = _links(request)
    if links is None or not _valid_token(token) or await links.call_for(token) is None:
        return _page(EXPIRED, nonce, status=404)
    post_url = html.escape(f"/l/{token}", quote=True)
    body = f"""<h1>Share your location with RescueRoute</h1>
<p>Tap the button to send your phone's current position <strong>once</strong> to the roadside assistance call you
are on. Your browser will ask for permission. Nothing is shared unless you allow it.</p>
<p class="note">Hackathon demonstration: providers and dispatch are simulated.</p>
<button id="share" data-post="{post_url}">Share my location</button>
<p id="status" role="status" aria-live="polite"></p>
<script nonce="{nonce}">{SCRIPT}</script>"""
    return _page(body, nonce)


def _valid_token(token: str) -> bool:
    return _TOKEN.fullmatch(token) is not None


@router.post("/l/{token}", include_in_schema=False)
async def receive_location(token: str, position: SharedPosition, request: Request) -> Response:
    links = _links(request)
    if links is None or not _valid_token(token):
        return JSONResponse({"error": "link_not_valid"}, status_code=404)
    try:
        call_sid = await links.submit(token, position.latitude, position.longitude, position.accuracy)
    except InvalidSharedLocationError:
        return JSONResponse({"error": "position_not_usable"}, status_code=422)
    if call_sid is None:
        return JSONResponse({"error": "link_not_valid"}, status_code=404)
    log.info("location.shared", call_sid=call_sid, accuracy_m=round(position.accuracy))
    events = getattr(request.app.state, "events", None)
    if events is not None:
        await events.publish("location.shared", call_sid=call_sid, accuracy_m=round(position.accuracy))
    return Response(status_code=204)

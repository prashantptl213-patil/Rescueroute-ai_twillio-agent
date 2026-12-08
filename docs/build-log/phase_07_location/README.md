# Phase 7 — Location intelligence and provider matching

**Status: complete (2026-12-08).** Verified with live checks against the real Nominatim and OSRM servers and a live simulated call. The GPS link has been tested over HTTP, but not yet on a real phone.

## 1. Objective
Find out where the caller is and match suitable providers. Distances and arrival times come from a road route, with an honest fallback when no route is available.

## 2. Why this phase is necessary
Before this phase, arrival times came from a straight-line distance × 1.3, and the ranking weights were fixed in code. Places hundreds of kilometres outside the demo area were accepted. A town or ZIP code was treated as an exact spot. A caller who could not describe their location had no other way to share it.

## 3. Architecture
```text
caller speech ─► Gemini ─► resolve_location(description)
                              │  ZIP code → structured Nominatim query (postalcode=…), else free text
                              ▼
                 Nominatim candidates ─► drop invalid coordinates ─► distance from region centre
                              ─► drop places outside DEMO_REGION_RADIUS_KM + SERVICE_AREA_MARGIN_KM
                              ─► precision: exact · street · area (town/ZIP → ask for street or landmark)
                              ▼
                 agent reads back ─► caller confirms ─► confirm_location (source geocoded | gps_link)

no description? ─► send_location_link (caller's own "yes" required) ─► SMS with /l/{token}
                   └► phone browser: page (strict CSP) ─► caller taps Share ─► POST /l/{token} (single use)
                   ─► check_shared_location (waits ≤ 20 s) ─► reverse geocode ─► read back ─► confirm

find_available_providers:
  catalog filter (service, available, open now, free capacity, valid coordinates, inside provider radius)
  ─► nearest ROUTING_CANDIDATES by Haversine ─► ONE OSRM table request (cached; 60 s cool-down on failure)
  ─► per provider: route (road km, drive time + 10 min dispatch) or labelled straight-line estimate
  ─► components normalised against fixed bounds ─► weighted score (configurable, normalised weights)
```

## 4. Dependencies
None new. httpx, already installed, is used for OSRM.

## 5. Files
| File | Purpose |
|---|---|
| `backend/app/services/routing.py` | `OsrmRouter`: table requests, cache, cool-down, coordinate validation |
| `backend/app/services/matching.py` | `ProviderMatcher`, `RankingWeights`, fixed-bound normalisation, route-or-estimate |
| `backend/app/services/providers.py` | `ProviderCatalog.candidates()` (eligibility + Haversine); ranking moved out |
| `backend/app/services/geocoding.py` | ZIP structured search, precision, invalid-coordinate filter, distance from region, `reverse()` |
| `backend/app/services/location_link.py` | Single-use, call-bound, expiring tokens; shared position in Redis |
| `backend/app/services/sms.py` | Twilio Messaging sender. The caller's number is read from Twilio's call record and never stored. |
| `backend/app/api/location.py` | `GET/POST /l/{token}`: the sharing page and endpoint |
| `backend/app/tools/definitions.py` | Service-area check, `send_location_link`, `check_shared_location`, routed `calculate_route`/`calculate_eta` |
| `backend/app/main.py`, `voice/twilio_stream.py` | Router injection. Shutdown now waits for call archiving. |
| `docs/build-log/phase_07_location/location_check.py` | Live check against Nominatim, OSRM and the running backend |
| `backend/tests/unit/test_location_matching.py`, `tests/integration/test_location.py` | 14 new tests |

## 6. Configuration
| Variable | Default | Purpose |
|---|---|---|
| `SERVICE_AREA_MARGIN_KM` | `25` | Places farther than region radius + margin from the centre are outside the service area |
| `ROUTING_BASE_URL` | public OSRM demo | Any OSRM-compatible server; self-host for anything beyond a demo |
| `ROUTING_TIMEOUT_SECONDS` | `4` | After a timeout, routing is skipped for 60 s and estimates are used |
| `ROUTING_CANDIDATES` | `10` | Nearest eligible providers that get a road route and are ranked |
| `RANKING_WEIGHT_ETA`, `_DISTANCE`, `_RATING`, `_AFFORDABILITY` | `0.40`, `0.25`, `0.20`, `0.15` | Any non-negative numbers (at least one > 0), normalised to sum to 1 |
| `LOCATION_LINK_TTL_SECONDS` | `900` | How long a location link works |

## 7. Ranking
`score = w_eta·S_eta + w_distance·S_distance + w_rating·S_rating + w_affordability·S_affordability`. Each component is in [0, 1], where 1 is best. Each is normalised against **fixed bounds**, so a provider's score never depends on which other providers are eligible:

| Component | 1.0 at | 0.0 at |
|---|---|---|
| ETA | 10 min (dispatch only) | ≥ 90 min |
| Distance | 0 km | ≥ 60 km |
| Rating | 5 stars | 1 star |
| Affordability | ≤ 0.5 × service base price | ≥ 2.5 × base price |

The search result exposes the component scores for transparency (the dashboard shows them in Phase 10).

## 8. Honesty rules
- Arrival times are always reported with `eta_is_estimate: true`. The basis is either "road route without live traffic, plus dispatch time" or "straight-line estimate (routing unavailable)".
- Every provider is labelled simulated. OpenStreetMap supplies map data, not provider availability or dispatch.
- No coordinates are invented. Invalid geocoder output is dropped. Places outside the service area are never offered for confirmation.
- A GPS link is sent only after the caller's own transcribed "yes". The result says `delivery_confirmed: false`, and the agent is told not to claim delivery.

## 9–10. Run
```bash
docker compose up -d --build backend
backend/.venv/Scripts/python docs/build-log/phase_07_location/location_check.py
backend/.venv/Scripts/python docs/build-log/phase_05_agent_tools/booking_sim.py   # full call, OSRM routing in the container
```
Sending the location link by SMS needs `ENABLE_SMS=true` and a Twilio number that can send SMS (Phase 9). With SMS disabled, the agent is told the link is not available and asks for a landmark instead.

## 11. Testing
`cd backend && .venv/Scripts/python -m pytest -q`. OSRM and Nominatim are replaced by `httpx.MockTransport` in the unit tests. The integration tests use real Redis and the real HTTP page.

## 12. Expected output (actual run, 2026-12-08)
```text
1. Location resolution (real Nominatim)
   street address   single_match         exact  1600, Main Street, Downtown Springfield …
   landmark         multiple_matches     exact  Holyoke Mall, Ingleside, Brightside, Holyoke …
   city and state   single_match         area   Westfield, Hampden County, Massachusetts …
   ZIP code         single_match         area   01089, West Springfield, Hampden County …
   invalid          no_match
   outside area     outside_service_area
2. Provider matching (real OSRM)
   PRV-0076 Liberty Auto Rescue (simulated)  route 16.0 km ETA 31 min $125 score 0.7455
   PRV-0062 Riverside Towing (simulated)     route 11.4 km ETA 25 min $115 score 0.7385
   PRV-0095 Pine Ridge Recovery (simulated)  route 14.0 km ETA 28 min $150 score 0.7268
   routing + ranking took 1316 ms (1 OSRM request, 0 failed)
   routing server down: ['estimate', 'estimate', 'estimate'] in 1242 ms
3. GPS location link (running backend)
   GET page: 200 (strict CSP)   POST: 204   reuse: 404   stored: 42.17, -72.64 ±18 m
9 of 9 PASS
```

## 13. Common errors
| Symptom | Cause | Fix |
|---|---|---|
| All ETAs say "straight-line estimate" | OSRM unreachable or slow. Routing stays off for 60 s after a failure. | Check `routing.failed` in the logs; use a self-hosted OSRM |
| `outside_service_area` for a real local place | Region centre or radius set wrongly | Adjust `DEMO_REGION_*` or `SERVICE_AREA_MARGIN_KM` |
| Location page shows "expired" | Link already used, older than `LOCATION_LINK_TTL_SECONDS`, or a mistyped token | Ask the agent for a new link |
| Browser never asks for location | The page must be served over HTTPS | Use `PUBLIC_BASE_URL` (ngrok or your domain); browsers block geolocation on plain HTTP |
| Settings error "At least one RANKING_WEIGHT_*" | All weights set to 0 | Give at least one weight a positive value |

## 14. Debugging
- Look for `routing.table` (sources, routed, duration_ms) and `routing.failed` (error_type, cool_down_s) in the logs.
- `geocoding.search results=N` logs only the result count, never the query text.
- `redis-cli GET rr:call:<CallSid>:shared_location` shows the stored shared position.

## 15. Acceptance criteria
| Criterion | Result |
|---|---|
| Valid locations resolve correctly (address, landmark, city/state, ZIP) | ✅ live |
| Ambiguous locations require confirmation | ✅ multiple matches returned, and every match must be confirmed. Area-level matches also ask for detail. |
| Invalid locations do not produce invented coordinates | ✅ live `no_match`; invalid coordinates dropped (test); out-of-area matches never offered |
| Provider matching returns eligible candidates | ✅ live and in tests |
| Unavailable providers are excluded | ✅ test covers unavailable, wrong service, full, closed, out of radius, NaN and out-of-range coordinates |
| Route and ETA failures have transparent fallbacks | ✅ live (routing server down → labelled estimates in 1.2 s) and in tests (cool-down, unroutable pairs) |
| Ranking weights configurable, scores normalised consistently | ✅ fixed-bound normalisation; tests show different weights give different rankings |
| ≥ 100 synthetic providers with all spec fields, labelled simulated | ✅ 120 (Phase 5/6) |
| Consented GPS sharing link | ✅ token, page, endpoint, tools, tests, live HTTP. Not yet tested by SMS on a real phone. |

## 16. Actual test results (2026-12-08)
- `pytest`: **199 passed**, 0 failed, 0 skipped (53 s). `ruff check` and `ruff format --check` are clean.
- `location_check.py`: 9 of 9 PASS (output above).
- `booking_sim.py` against the rebuilt container: **10 of 10 PASS**. Booking RR-VYC4XQ; `find_available_providers` took 1,232 ms, with 10 providers routed by OSRM in one request.

## 17. Remaining limitations
- The public OSRM server has no uptime guarantee and no live traffic. Provider search with routing takes about 1.2 s, which the agent covers by saying "one moment".
- Only the nearest `ROUTING_CANDIDATES` eligible providers are ranked. A highly rated provider farther away is not considered.
- Sending the location link needs SMS (Phase 9) and a phone that can open links. It has not yet been tested end to end on a real phone.
- Nominatim's public server allows about 1 request/s. Many simultaneous calls need a hosted geocoder.

## 18. Next phase
Phase 8 — booking and dispatch management: the dispatch status lifecycle (assigned → en route → arrived → completed), operator actions, and simulated dispatch progress.

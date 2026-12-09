# RescueRoute AI — hackathon submission

**Event:** Twilio Voice AI Hackathon, Track 1 (The Voice AI Agent)
**Licence:** MIT ([LICENSE](LICENSE))

## Project description

RescueRoute AI answers a roadside-assistance phone line with a real-time AI voice agent. A stranded driver calls an ordinary phone number and simply talks. The agent:

1. says it is an AI assistant and that providers in this demo are simulated;
2. checks the caller is safe, and in danger tells them to call 911 first;
3. finds out what is wrong (battery, flat tyre, lockout, fuel, towing, …), the vehicle and the location, and confirms the location on a real map (OpenStreetMap), or texts a GPS-sharing link;
4. finds and ranks nearby providers by real road ETA, distance, rating and price;
5. quotes a price and arrival time, and books **only after the caller explicitly says yes**; the server enforces this, so neither the model nor a prompt-injection attempt can book without consent;
6. reads out a booking reference, offers text updates, and lets returning callers check or cancel a booking.

Operators follow every call live on a dashboard: transcript, tools the agent used, workflow stage, bookings on a map, the simulated dispatch, notifications and analytics.

> **Simulation disclosure:** roadside service providers, prices, availability and dispatch operations are **simulated**. No real-provider integration exists, no vehicle is sent and no payment is taken.

## Technology

Twilio Programmable Voice with bidirectional Media Streams · Gemini Live API (native audio, function calling) · FastAPI (Python 3.12) · PostgreSQL · Redis · Next.js dashboard with Server-Sent Events · Nominatim and OSRM · Docker Compose · GitHub Actions.

## Checklist

| # | Item | Where | Status |
|---|---|---|---|
| 1 | Working voice AI agent | `backend/` | Built and tested with simulated calls through the real Gemini Live model; see the evaluation. <!-- PHONE_STATUS --> |
| 2 | Public source repository | https://github.com/prashantptl213-patil/Rescueroute-ai_twillio-agent | The repository owner must push the latest branches |
| 3 | Open-source licence | [LICENSE](LICENSE) (MIT) | Done |
| 4 | Project description | This file, [README.md](README.md) | Done |
| 5 | Public telephone number | Twilio number **+1 413 408 6230** | Configured. It is a **trial** account: only verified numbers can call it until the account is upgraded. The public deployment URL must be set as its voice webhook. |
| 6 | Judge testing instructions | [docs/demo.md](docs/demo.md) | Done |
| 7 | Demo credentials | Dashboard access token | Give judges a dedicated `DASHBOARD_TOKEN` through the submission form, not in the repository |
| 8 | Architecture documentation | [docs/architecture.md](docs/architecture.md), [docs/api.md](docs/api.md), [docs/database.md](docs/database.md) | Done |
| 9 | Demo video script (< 3 min) | [docs/demo.md](docs/demo.md#demo-video-script-under-3-minutes) | Script done; video not recorded yet |
| 10 | Actual evaluation results | [phases/phase_12_evaluation/REPORT.md](phases/phase_12_evaluation/REPORT.md) | Done |

## Before submitting

- [ ] Push all branches and merge them to `main` (owner's GitHub credentials).
- [ ] Deploy with [render.yaml](render.yaml) ([docs/deployment.md](docs/deployment.md)), set the Twilio webhooks to the public URL, and make a real test call.
- [ ] Upgrade the Twilio account (or have judges' numbers verified), so judges can call.
- [ ] Record the demo video from the script.
- [ ] Create a judges-only `DASHBOARD_TOKEN` and rotate it after judging.

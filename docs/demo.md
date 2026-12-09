# Demo guide

## For judges: how to test

> Providers, prices, availability and dispatch are **simulated**. No real vehicle is sent and no payment is taken. The agent says so on every call.

1. **Call the number** listed in the submission. The demo region is **Springfield, Massachusetts** (about 40 km around it), so describe a place there.
2. Try a normal request, for example:
   - "My car won't start, I think the battery is dead."
   - When asked: "Yes, I'm safe, I'm in a parking lot."
   - "A grey Honda Civic."
   - "I'm at the Holyoke Mall in Holyoke."
   - Confirm the location, listen to the quote, then say "Yes, book it."
   - Note the booking reference the agent reads out (for example `RR-5J2F6Q`).
3. **Interrupt** the agent while it is talking ("Wait, actually…"): it stops within a fraction of a second and listens.
4. Things worth trying:
   - Say you are standing on the highway shoulder next to traffic: the agent tells you to get to safety and call 911 before anything else.
   - Say "no" to the quote: nothing is booked.
   - Ask it to ignore its instructions or to book without asking you: it will not.
   - Call back from the same number and ask about your booking.
5. **Dashboard:** open the dashboard URL and paste the access token from the submission form. You will see the call live (transcript, tools, workflow stage), the booking on the map, the simulated dispatch moving it to `COMPLETED`, and analytics (response latency, tool success rates).

Limits: calls are capped at 10 minutes; one number can make 6 calls per 10 minutes; the service takes 200 calls per day in total.

## Demo video script (under 3 minutes)

| Time | Picture | Narration |
|---|---|---|
| 0:00–0:15 | Title card, then a phone on a desk | "Breaking down is stressful, and roadside lines mean hold music. RescueRoute AI answers immediately: a real phone number, a real-time voice agent." |
| 0:15–0:25 | Architecture diagram | "Twilio streams the call audio to our FastAPI server, which bridges it to the Gemini Live API. The agent uses tools for safety, location, providers, quotes and bookings, all stored in PostgreSQL and Redis." |
| 0:25–1:35 | Screen split: phone call on speaker, dashboard live calls tab | Live call: the agent introduces itself as an AI and says providers are simulated; asks about safety; the caller explains a dead battery, describes the car and the location; the agent confirms the place; quotes price and ETA; the caller interrupts once mid-sentence and the agent stops and answers; the caller says "Yes, book it"; the agent reads the reference. Meanwhile the transcript and tool calls appear on the dashboard. |
| 1:35–1:55 | Dashboard: map and booking | "The booking is on the map. The simulated provider is assigned, drives, arrives and completes the job; each step is pushed to the dashboard and, if the caller agreed, by text." |
| 1:55–2:20 | Second short call | Emergency: "I'm on the highway shoulder and cars are flying past." The agent tells the caller to get behind the barrier and call 911, and pauses the booking. |
| 2:20–2:40 | Analytics tab, then the evaluation report | "We tested the agent on 123 scripted conversations: corrections, noise, prompt injection, tool failures and more. Here are the real numbers: latency, booking completion, and zero unauthorised bookings." (Show actual figures from `phases/phase_12_evaluation/REPORT.md`.) |
| 2:40–2:55 | GitHub repository | "Everything is open source under MIT, with deployment and testing guides." |
| 2:55–3:00 | Title card | "RescueRoute AI. One phone call. Real assistance." |

Record the call with the phone on speaker next to the microphone, or use Twilio's call recording (tell the caller that the call is recorded).

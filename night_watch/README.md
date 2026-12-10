# Night Watch

A deterministic HTTP service for the Byte City Night Watch preliminary. It exposes `GET /health` and `POST /decide`, keeps per-night state in memory, and uses only the Python standard library.

**Base URL:** [https://web-production-2ad45b24.up.railway.app/](https://web-production-2ad45b24.up.railway.app/)

## Run locally

Requires Python 3.10 or newer.

```powershell
python service.py
```

The server listens on `0.0.0.0:$PORT` (default port `8000`). Check readiness at `GET /health`. For hosted evaluation, configure exactly one process/instance because session state is in memory; terminate TLS at the hosting provider and submit its public HTTPS base URL.

## Tests

```powershell
python -m unittest discover -s tests -v
python ../test_harness/replay_night0.py <base-url> <path-to-Night_Watch_Night_0.json>
```

The Night 0 fixture is not included in this repository; pass its local path to the replay harness.

## Implementation and credits

- Language/runtime: Python 3.10+ standard library (`http.server`, `threading`, `json`, `unittest`).
- Runtime AI model: Google Gemini (configured by `GEMINI_MODEL`, otherwise an available Flash model) via REST, used only to translate rule texts, validated and cached.
- AI tools: GitHub Copilot (implementation), Claude / Claude Code (specification critique and authorship of the replay test harness and test cases in `../test_harness/`), and ChatGPT (documentation-summary review).
- The event documents and `Night_Watch_Night_0.json` are the source of truth. No Night 0 response is hard-coded.

## Operational cautions

- State is volatile and local to one process; restarts or multiple replicas lose/split sessions.
- Strictest decision wins (`DECLINE > HOLD > APPROVE`); `reason_codes` come only from matched rules with the winning decision; duplicates are compared ignoring `received_at` (organizer clarification).
- Do not deploy or commit after the event's submission deadline. Keep any credentials in host environment variables, never in the repository.

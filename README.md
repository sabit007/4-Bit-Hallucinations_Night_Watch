# Night Watch: real-time fraud rule engine

Team **4-Bit Hallucinations** · Byte City AI Hackathon, RUET CSE Fest 2K27 · Mission 01 (online preliminary)

| | |
|---|---|
| **Live service (base URL)** | https://web-production-2ad45b24.up.railway.app |
| **Health check** | https://web-production-2ad45b24.up.railway.app/health → `{"status":"ok"}` |
| **Repository** | https://github.com/Sibgatul-Hassen/4-Bit-Hallucinations_Night_Watch |
| **Hosting** | Railway: one always-on instance (no sleep), restart on failure |

Night Watch is the bank's real-time rule engine. For every event of a simulated banking night it puts the event in its correct place in the night, keeps balances, holds and freezes right, translates the risk desk's **spoken-English fraud rules** into exact rules, evaluates them, and returns one decision synchronously.

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Returns `{"status":"ok"}` with HTTP 200 |
| `POST` | `/decide` | Receives one event (JSON) and returns one decision (JSON) |

Every other path returns `404 {"error":"NOT_FOUND"}` (the base URL itself is not an endpoint).

## Setup and run

Requires **Python 3.10+**. Standard library only: nothing to install.

```powershell
python night_watch/service.py
```

| Environment variable | Purpose |
|---|---|
| `PORT` | Listen port (default `8000`) |
| `GEMINI_API_KEY` | Google Gemini API key for rule translation (optional; without it the built-in parser is used) |
| `GEMINI_MODEL` | Optional explicit Gemini model id (otherwise an available Flash model is selected) |

Keys are set only as environment variables (Railway service variables, or a git-ignored local `.env`). They are never committed.

**Deployment:** `Procfile` (`web: python night_watch/service.py`) and a `Dockerfile` are included. State is in memory per session, so run **exactly one process and one instance**.

## Tests

```powershell
# unit tests
cd night_watch
python -m unittest discover -s tests -v
cd ..

# end-to-end replay against a running service (local or deployed)
python test_harness/replay_night0.py <base-url> <path-to-Night_Watch_Night_0.json>
```

The replay harness plays the official Night 0 practice night (including its out-of-order wave) and then edge cases: duplicate replay, duplicate with a different `received_at`, payload mismatch, malformed JSON, unknown session/type/account, missing and invalid fields, a gap timeout followed by `STALE_SEQ`, and a 30-request concurrent rush on one account. The Night 0 file is organiser material and is not included here, so pass its local path.

## How it works

1. **Validation.** Strict JSON and field types (booleans are not numbers, timestamps `YYYY-MM-DDTHH:MM:SS+06:00`), with the error codes of the specification (`400` / `409`).
2. **Ordering per night.** Events are processed strictly in `seq` order. Early events wait (inside the 8 s limit) for missing ones up to `gap_timeout_ms`. Missing events are then given up, and late copies get `409 STALE_SEQ`. Duplicates replay the stored response exactly (compared ignoring `received_at`). Several nights run concurrently with one lock per night.
3. **Ledger and decision pipeline.** Money in → frozen account → funds → rule engine → hold capacity (per Dhaka clock hour) → freeze → apply. Holds reserve funds until an analyst verdict (FRAUD releases, LEGIT captures). INTERNAL transfers credit the receiver. A FRAUD verdict marks the payee as confirmed fraud.
4. **Rule translation (the AI part).** Each rule's spoken English is translated into the exact condition tree (`all` / `any` / `not` / comparisons) over the keyword table:
   - **Google Gemini** translates the condition. Its JSON output is **validated** against the keyword table, operators and value types, and **cached** by text. Only rule texts are sent, never event data or customer memos.
   - The fixed outcome words (decision, reason, freeze, stop) are read deterministically.
   - If Gemini is unavailable or its output is invalid, a built-in **pattern parser** takes over. Phrases that match no keyword read a missing fact, never an approximation.
   - Translation runs before the event's turn, outside the locks, within a 5 s budget. A rule that cannot be translated is skipped and the ruleset is still acknowledged.
5. **Feature engine.** All keyword-table features (counts, sums, maxima, distinct counts, "minutes since", latest values) are computed from the night's history with inclusive windows, correct keys, current-event inclusion where defined, and `null` when the key is missing.
6. **Rule evaluation.** Rules run by priority (ties by id). A matching stop rule ends evaluation. The **strictest decision wins** (`DECLINE > HOLD > APPROVE`). `reason_codes` come only from matched rules with the winning decision (organiser clarification). `facts` report every feature and built-in fact read by an enabled rule.

## Project structure

```
night_watch/
  service.py     HTTP server, validation, per-night ordering, ledger and decision pipeline
  rules.py       rule compilation (Gemini + pattern parser) and condition evaluation
  gemini.py      Gemini REST client: validation, cache, timeouts, fallback
  prompt.py      translation instructions for the model
  keywords.py    the keyword table used for validation
  facts.py       built-in facts and the feature engine
  tests/         unit tests
test_harness/
  replay_night0.py   end-to-end replay and edge-case harness
Procfile, Dockerfile, requirements.txt, .python-version
```

## AI tools used

- **GitHub Copilot**: service implementation.
- **Claude / Claude Code**: specification review and critique, and authorship of the replay test harness and its test cases in `test_harness/`.
- **ChatGPT**: documentation-summary review.
- **Runtime AI model:** Google Gemini (Flash family, via REST), used only to translate rule texts. Output is validated and cached.

Every team member has reviewed the code and can explain it.

## Credits

Python standard library only (`http.server`, `threading`, `json`, `urllib`, `unicodedata`, `datetime`, `hashlib`, `unittest`). Google Gemini API for rule translation. No Night 0 response is hard-coded.

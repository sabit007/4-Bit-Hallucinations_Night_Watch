# Night Watch

Night Watch is a real-time fraud rule engine for the Byte City preliminary. It exposes `GET /health` and `POST /decide`, evaluates event rules, and maintains per-session state.

**Base URL:** [https://web-production-2ad45b24.up.railway.app/](https://web-production-2ad45b24.up.railway.app/)

## Setup and run

Requires Python 3.10 or newer. The service uses only the Python standard library; no dependency installation is needed.

```powershell
python night_watch/service.py
```

The server listens on port `8000` by default. Set the `PORT` environment variable to override it.

## Tests

```powershell
cd night_watch
python -m unittest discover -s tests -v
cd ..
python test_harness/replay_night0.py <base-url> <path-to-Night_Watch_Night_0.json>
```

The Night 0 fixture is not included in this repository; pass its local path to the replay harness.

## How it works

The service orders events per session, buffers out-of-order events until the configured gap timeout, and replays identical duplicates idempotently. Its ledger tracks available balances, holds, and freezes. Spoken rules compile to a condition tree, which is evaluated against built-in and event-derived facts before the decision pipeline applies the result. State is in memory, so run exactly one process and one instance.

When multiple non-stopping rules match, the implementation uses the most severe decision (`DECLINE > HOLD > APPROVE`) and de-duplicates non-`NONE` reason codes in evaluation order. The specifications do not define this aggregation, so it remains an interpretation.

## AI tools used

- **GitHub Copilot**: service implementation.
- **Claude / Claude Code**: specification review and critique, and authorship of the replay test harness and its test cases in `test_harness/`.
- **ChatGPT**: documentation-summary review.

Every team member has reviewed the code and can explain it.

## Credits

Python standard library only: `http.server`, `threading`, `json`, `unicodedata`, `datetime`, and `unittest`. No Night 0 response is hard-coded.

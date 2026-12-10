#!/usr/bin/env python3
"""Night Watch self-test harness: replays the Night 0 practice night and edge cases against a running service. Stdlib only.

Usage:  python replay_night0.py <base_url> [path/to/Night_Watch_Night_0.json]
   e.g. python replay_night0.py http://localhost:8000

Checks:
  1. GET /health -> 200 {"status":"ok"}
  2. Replays Night 0 (fresh session id each run), including the out-of-order wave sent concurrently
  3. Duplicate replay, PAYLOAD_MISMATCH, MALFORMED_JSON, UNKNOWN_SESSION, UNKNOWN_TYPE,
     MISSING_FIELD / INVALID_FIELD (incl. boolean amount), gap timeout + STALE_SEQ
  4. Rush hour: 30 concurrent cash-outs on one account, shuffled; ledger must follow seq order
Graded fields compared: status, error, decision, reason_codes, matched_rules, actions, balance_after, each facts value.
"""
import copy, json, os, random, sys, threading, time, urllib.error, urllib.request, uuid

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8000"
N0 = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "BYTECITY_AIHackathon_RUET_CSEFEST_2K27",
    "problem_set", "Night_Watch_Night_0.json")
TIMEOUT = 8.0
PASS = FAIL = 0
GRADED = ["decision", "reason_codes", "matched_rules", "actions"]


def post(obj_or_raw):
    data = obj_or_raw if isinstance(obj_or_raw, (bytes, str)) else json.dumps(obj_or_raw)
    if isinstance(data, str):
        data = data.encode()
    req = urllib.request.Request(BASE + "/decide", data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except Exception as e:  # timeout / connection
        return None, {"_exc": repr(e)}, time.time() - t0
    try:
        body = json.loads(raw)
    except Exception:
        body = {"_raw": raw[:200].decode(errors="replace")}
    return status, body, time.time() - t0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def compare(name, status, body, exp_status, exp_body, elapsed=None):
    if elapsed is not None and elapsed > TIMEOUT:
        check(f"{name} time", False, f"{elapsed:.2f}s")
    check(f"{name} status", status == exp_status, f"got {status} want {exp_status} body={body}")
    if status is None or not isinstance(body, dict):
        return
    if "error" in exp_body:
        check(f"{name} error", body.get("error") == exp_body["error"], f"got {body.get('error')} want {exp_body['error']}")
        return
    for k in GRADED:
        check(f"{name} {k}", body.get(k) == exp_body.get(k), f"got {body.get(k)!r} want {exp_body.get(k)!r}")
    if exp_body.get("balance_after") is not None:
        check(f"{name} balance_after", body.get("balance_after") == exp_body["balance_after"],
              f"got {body.get('balance_after')!r} want {exp_body['balance_after']!r}")
    for fk, fv in (exp_body.get("facts") or {}).items():
        got = (body.get("facts") or {}).get(fk, "<absent>")
        check(f"{name} facts.{fk}", got == fv and type(got) is type(fv), f"got {got!r} want {fv!r}")
    if exp_body.get("balance_after") is not None:
        check(f"{name} explanation present", isinstance(body.get("explanation"), str) and body["explanation"] != "")


def health():
    print("[1] health")
    try:
        with urllib.request.urlopen(BASE + "/health", timeout=TIMEOUT) as r:
            body = json.loads(r.read())
            check("GET /health", r.status == 200 and body == {"status": "ok"}, f"{r.status} {body}")
    except Exception as e:
        check("GET /health", False, repr(e))


def night0():
    print("[2] Night 0 replay")
    night = json.load(open(N0, encoding="utf-8"))
    sid = "S-014-" + uuid.uuid4().hex[:8]
    dels = copy.deepcopy(night["deliveries"])
    for d in dels:
        d["event"]["session_id"] = sid
    i = 0
    stored = {}
    while i < len(dels):
        d = dels[i]
        if d["wave"] == "ooo":
            block = [x for x in dels[i:] if x["wave"] == "ooo" and x.get("block") == d.get("block")]
            order = night["waves"][0]["order"]
            block.sort(key=lambda x: order.index(x["event"]["seq"]))
            results = {}

            def send(x):
                results[x["event"]["seq"]] = post(x["event"])

            ths = []
            for x in block:
                t = threading.Thread(target=send, args=(x,))
                t.start()
                ths.append(t)
                time.sleep(0.05)  # stagger <= 100 ms
            for t in ths:
                t.join()
            for x in block:
                s, b, el = results[x["event"]["seq"]]
                compare(f"seq {x['event']['seq']} (ooo)", s, b, x["status"], x["body"], el)
                stored[x["event"]["seq"]] = (s, b)
            i += len(block)
            continue
        s, b, el = post(d["event"])
        compare(f"seq {d['event']['seq']} {d['event']['type']}", s, b, d["status"], d["body"], el)
        stored[d["event"]["seq"]] = (s, b)
        i += 1

    print("[3] idempotency / mismatch on the same night")
    ev6 = next(d["event"] for d in dels if d["event"]["seq"] == 6)
    s, b, _ = post(ev6)
    check("duplicate seq 6 identical", (s, {k: b.get(k) for k in GRADED + ["balance_after", "facts"]}) ==
          (stored[6][0], {k: stored[6][1].get(k) for k in GRADED + ["balance_after", "facts"]}), f"{s} {b}")
    late = copy.deepcopy(ev6)
    late["received_at"] = "2026-12-10T23:21:30+06:00"   # organizer: duplicates may differ in received_at only
    s, b, _ = post(late)
    check("duplicate seq 6 with different received_at replays (not 409)",
          s == stored[6][0] and b.get("decision") == stored[6][1].get("decision")
          and b.get("balance_after") == stored[6][1].get("balance_after"), f"{s} {b}")
    bad = copy.deepcopy(ev6)
    bad["amount"] = 15001
    s, b, _ = post(bad)
    compare("seq 6 changed payload", s, b, 409, {"error": "PAYLOAD_MISMATCH"})


def start_event(sid, balance=10000, rules=None):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T23:00:00+06:00", "received_at": "2026-12-10T23:00:00+06:00",
            "config": {"night_start": "2026-12-10T23:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                       "accounts": [{"account_id": "A-900", "customer_id": "C-900", "balance": balance}],
                       "rules": rules or {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
                                          "rules": []}}}


CUST = {"id": "C-900", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 2, "avg_monthly_out": 20000, "home_geo": "Dhaka"}


def cashout(sid, seq, amount, minute=1):
    ts = f"2026-12-10T23:{minute:02d}:{seq % 60:02d}+06:00"
    return {"session_id": sid, "seq": seq, "type": "MFS_CASHOUT", "ts": ts, "received_at": ts,
            "customer": CUST, "account_id": "A-900", "amount": amount, "agent_id": "AG-1", "geo": "Dhaka"}


def validation():
    print("[4] validation")
    s, b, _ = post("this is not json")
    compare("not JSON", s, b, 400, {"error": "MALFORMED_JSON"})
    s, b, _ = post("[1,2,3]")
    compare("JSON array", s, b, 400, {"error": "MALFORMED_JSON"})
    s, b, _ = post(cashout("S-never-started-" + uuid.uuid4().hex[:6], 2, 100))
    compare("unknown session", s, b, 400, {"error": "UNKNOWN_SESSION"})
    sid = "S-val-" + uuid.uuid4().hex[:8]
    s, b, _ = post(start_event(sid))
    compare("start", s, b, 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    e = cashout(sid, 2, 100); e["type"] = "TELEPORT"
    s, b, _ = post(e); compare("unknown type", s, b, 400, {"error": "UNKNOWN_TYPE"})
    e = cashout(sid, 2, 100); del e["account_id"]
    s, b, _ = post(e); compare("missing account_id", s, b, 400, {"error": "MISSING_FIELD"})
    e = cashout(sid, 2, 100); e["agent_id"] = None
    s, b, _ = post(e); compare("null agent_id", s, b, 400, {"error": "MISSING_FIELD"})
    for label, val in [("negative", -5), ("zero", 0), ("float", 100.5), ("boolean", True), ("string", "100")]:
        e = cashout(sid, 2, 100); e["amount"] = val
        s, b, _ = post(e); compare(f"amount {label}", s, b, 400, {"error": "INVALID_FIELD"})
    e = cashout(sid, 2, 100); e["ts"] = "2026-12-10 23:01:02"
    s, b, _ = post(e); compare("bad timestamp", s, b, 400, {"error": "INVALID_FIELD"})
    e = cashout(sid, 2, 100); e["account_id"] = "A-404"
    s, b, _ = post(e); compare("unknown account", s, b, 400, {"error": "UNKNOWN_ACCOUNT"})
    # after all those 400s, seq 2 must still be free
    s, b, _ = post(cashout(sid, 2, 100))
    compare("valid seq 2 after invalid attempts", s, b, 200,
            {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [], "balance_after": 9900})


def stale():
    print("[5] gap timeout + STALE_SEQ")
    sid = "S-gap-" + uuid.uuid4().hex[:8]
    post(start_event(sid))
    s, b, el = post(cashout(sid, 3, 500))  # seq 2 is "lost"
    compare("seq 3 after lost seq 2", s, b, 200,
            {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [], "balance_after": 9500}, el)
    check("seq 3 waited ~gap_timeout (1.2s..7.9s)", 1.2 <= el <= 7.9, f"{el:.2f}s")
    time.sleep(4.2)
    s, b, _ = post(cashout(sid, 2, 200))
    compare("late copy of seq 2", s, b, 409, {"error": "STALE_SEQ"})


def rush():
    print("[6] rush hour: 30 concurrent cash-outs, balance 10000, 1000 each")
    sid = "S-rush-" + uuid.uuid4().hex[:8]
    post(start_event(sid, balance=10000))
    seqs = list(range(2, 32))
    random.shuffle(seqs)
    res = {}

    def send(q):
        res[q] = post(cashout(sid, q, 1000, minute=10 + (q // 60)))

    ths = [threading.Thread(target=send, args=(q,)) for q in seqs]
    for t in ths:
        t.start(); time.sleep(0.003)
    for t in ths:
        t.join()
    for q in range(2, 32):
        s, b, el = res[q]
        if q <= 11:
            exp = {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                   "balance_after": 10000 - 1000 * (q - 1)}
        else:
            exp = {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [], "actions": [],
                   "balance_after": 0}
        compare(f"rush seq {q}", s, b, 200, exp, el)


if __name__ == "__main__":
    print("target:", BASE)
    health()
    night0()
    validation()
    stale()
    rush()
    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)

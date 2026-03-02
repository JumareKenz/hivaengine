"""
Test login for all 9 Nigerian state organizations.
Usage: python /opt/hiva/scripts/test_state_logins.py
"""

import json
import urllib.request
import urllib.error

BASE_URL = "http://localhost:8400/api/v1/agency/auth/login"
PASSWORD = "Password123!"

# state_code must match: frontend extracts from email domain, backend uppercases
# admin@osun.gov.ng -> 'osun' -> 'OSUN'
STATES = [
    {"state_code": "osun",    "email": "admin@osun.gov.ng"},
    {"state_code": "zamfara", "email": "admin@zamfara.gov.ng"},
    {"state_code": "adamawa", "email": "admin@adamawa.gov.ng"},
    {"state_code": "kogi",    "email": "admin@kogi.gov.ng"},
    {"state_code": "sokoto",  "email": "admin@sokoto.gov.ng"},
    {"state_code": "rivers",  "email": "admin@rivers.gov.ng"},
    {"state_code": "fct",     "email": "admin@fct.gov.ng"},
    {"state_code": "kaduna",  "email": "admin@kaduna.gov.ng"},
    {"state_code": "kano",    "email": "admin@kano.gov.ng"},
]


def test_login(state_code: str, email: str, password: str) -> dict:
    payload = json.dumps({"email": email, "password": password, "state_code": state_code}).encode()
    req = urllib.request.Request(BASE_URL, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return {"status": resp.status, "body": json.loads(resp.read()), "ok": True}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "body": json.loads(e.read()), "ok": False}
    except Exception as ex:
        return {"status": -1, "body": {"error": str(ex)}, "ok": False}


def main():
    print(f"\n{'='*75}")
    print(f"  LOGIN TEST: 9 Nigerian State Organizations")
    print(f"  Endpoint: {BASE_URL}")
    print(f"{'='*75}\n")
    print(f"  {'STATE':10s} | {'EMAIL':25s} | {'HTTP':4s} | {'RESULT'}")
    print(f"  {'-'*10}-+-{'-'*25}-+-{'-'*4}-+-{'-'*35}")

    passed = 0
    failed = 0
    failures = []

    for s in STATES:
        result = test_login(s["state_code"], s["email"], PASSWORD)
        status = result["status"]
        body = result["body"]

        if result["ok"] and "access_token" in body:
            token_preview = body["access_token"][:12] + "..."
            tag = f"OK  token={token_preview}"
            passed += 1
        else:
            detail = body.get("detail", body)
            tag = f"FAIL  {detail}"
            failed += 1
            failures.append({**s, "status": status, "detail": detail})

        mark = "✓" if result["ok"] and "access_token" in body else "✗"
        print(f"  {mark} {s['state_code'].upper():9s} | {s['email']:25s} | {status:4d} | {tag}")

    print(f"\n  Results: {passed} passed, {failed} failed out of {len(STATES)} tests\n")

    if failures:
        print("  FAILURES:")
        for f in failures:
            print(f"    - {f['email']} ({f['state_code']}): HTTP {f['status']} - {f['detail']}")
        print()

    # Also test edge cases
    print(f"  {'='*65}")
    print(f"  EDGE CASE TESTS")
    print(f"  {'='*65}")

    # Short password -> expect 422
    r = test_login("osun", "admin@osun.gov.ng", "short")
    tag = "422 (expected)" if r["status"] == 422 else f"UNEXPECTED {r['status']}"
    print(f"  Short password (< 8 chars):   HTTP {r['status']} → {tag}")

    # Wrong state_code -> expect 401
    r = test_login("wrong", "admin@osun.gov.ng", PASSWORD)
    tag = "401 (expected)" if r["status"] == 401 else f"UNEXPECTED {r['status']}"
    print(f"  Wrong state_code:             HTTP {r['status']} → {tag}")

    # Wrong email -> expect 401
    r = test_login("osun", "wrong@osun.gov.ng", PASSWORD)
    tag = "401 (expected)" if r["status"] == 401 else f"UNEXPECTED {r['status']}"
    print(f"  Wrong email:                  HTTP {r['status']} → {tag}")

    # Missing field -> expect 422
    payload = json.dumps({"email": "admin@osun.gov.ng", "password": PASSWORD}).encode()
    req = urllib.request.Request(BASE_URL, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            r = {"status": resp.status}
    except urllib.error.HTTPError as e:
        r = {"status": e.code}
    tag = "422 (expected)" if r["status"] == 422 else f"UNEXPECTED {r['status']}"
    print(f"  Missing state_code field:     HTTP {r['status']} → {tag}")

    print()
    if failed == 0:
        print("  ✓ ALL STATE LOGIN TESTS PASSED\n")
    else:
        print(f"  ✗ {failed} TEST(S) FAILED - see failures above\n")

    return failed == 0


if __name__ == "__main__":
    ok = main()
    exit(0 if ok else 1)

"""Tests for driver accounts (accounts.py + the account endpoints in app.py).
Run:  venv\\Scripts\\python test_accounts.py      (no network, no files: an in-memory database)"""
import re
import sys
import time

from fastapi.testclient import TestClient

import accounts as A
import app as APP

APP.time.sleep = lambda s: None                      # skip the 1-second wait after a wrong password
APP.app.state.accounts = A.Accounts("sqlite://", secret="test-secret")
mails = []
APP.app.state.send_mail = lambda to, subject, text: mails.append((to, subject, text))
c = TestClient(APP.app)

ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, extra)


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


# ---- sign-up ------------------------------------------------------------------------------
r = c.post("/v1/signup", json={"email": " Driver@Example.com ", "password": "longenough", "name": "Sam Driver"})
j = r.json()
check("sign-up works", r.status_code == 200 and j["token"] and j["user"]["email"] == "driver@example.com", r.text[:200])
tok = j["token"]
acc = j["user"]["access"]
check("new account gets the free month", acc["active"] and acc["plan"] == "trial" and acc["days_left"] == 30, acc)
check("same email again is refused", c.post("/v1/signup", json={"email": "driver@example.com", "password": "otherpass1"}).status_code == 409)
check("bad email is refused", c.post("/v1/signup", json={"email": "not-an-email", "password": "longenough"}).status_code == 422)
check("short password is refused", c.post("/v1/signup", json={"email": "b@example.com", "password": "short"}).status_code == 422)
check("too-long name is refused", c.post("/v1/signup", json={"email": "c@example.com", "password": "longenough", "name": "x" * 101}).status_code == 422)

# ---- login --------------------------------------------------------------------------------
check("wrong password", c.post("/v1/login", json={"email": "driver@example.com", "password": "nope-nope"}).status_code == 401)
check("unknown email", c.post("/v1/login", json={"email": "nobody@example.com", "password": "longenough"}).status_code == 401)
r = c.post("/v1/login", json={"email": "DRIVER@example.com", "password": "longenough"})
check("login (email in any case)", r.status_code == 200 and r.json()["user"]["name"] == "Sam Driver")

# ---- profile ------------------------------------------------------------------------------
check("/v1/me needs a login", c.get("/v1/me").status_code == 401)
check("/v1/me rejects a forged token", c.get("/v1/me", headers=auth(tok[:-1] + ("0" if tok[-1] != "0" else "1"))).status_code == 401)
r = c.patch("/v1/me", headers=auth(tok), json={"company": "  Heavy   Haul LLC ", "phone": "555-0100"})
u = r.json()["user"]
check("profile update", r.status_code == 200 and u["company"] == "Heavy Haul LLC" and u["phone"] == "555-0100" and u["name"] == "Sam Driver", u)

# ---- access to permits and routes -----------------------------------------------------------
check("permits need a login", c.post("/v1/extract", files={"file": ("x.pdf", b"hello", "application/pdf")}).status_code == 401)
r = c.post("/v1/extract", headers=auth(tok), files={"file": ("x.pdf", b"hello", "application/pdf")})
check("free month lets permits through", r.status_code == 415, r.status_code)   # 415 = got past the access check
uid = u["id"]
APP.app.state.accounts.set_access(uid, "trial", time.time() - 1)
r = c.post("/v1/route", headers=auth(tok), json={"legs": []})
check("ended free month -> 402 with a message", r.status_code == 402 and "Payment page" in r.json()["detail"], r.text[:200])
check("ended free month: profile still works", c.get("/v1/me", headers=auth(tok)).json()["user"]["access"]["active"] is False)
APP.app.state.accounts.set_access(uid, "monthly", time.time() + 5 * 86400)
check("paid access lets routes through", c.post("/v1/route", headers=auth(tok), json={"legs": []}).status_code == 422)  # 422 = "no legs"

# ---- change password ----------------------------------------------------------------------
check("change password: wrong current", c.post("/v1/me/password", headers=auth(tok), json={"current": "wrong-one", "new": "newpassword"}).status_code == 403)
r = c.post("/v1/me/password", headers=auth(tok), json={"current": "longenough", "new": "newpassword"})
check("change password", r.status_code == 200)
old_tok, tok = tok, r.json()["token"]
check("old login ends after password change", c.get("/v1/me", headers=auth(old_tok)).status_code == 401)
check("new token works", c.get("/v1/me", headers=auth(tok)).status_code == 200)

# ---- forgotten password -------------------------------------------------------------------
r = c.post("/v1/password/forgot", json={"email": "nobody@example.com"})
check("forgot: unknown email answers ok, sends nothing", r.status_code == 200 and not mails)
r = c.post("/v1/password/forgot", json={"email": "driver@example.com"})
check("forgot: code emailed", r.status_code == 200 and len(mails) == 1 and mails[0][0] == "driver@example.com")
code = re.search(r"\b(\d{6})\b", mails[0][2]).group(1)
c.post("/v1/password/forgot", json={"email": "driver@example.com"})
check("forgot: no second email within a minute", len(mails) == 1)
wrong = "000000" if code != "000000" else "111111"
r = c.post("/v1/password/reset", json={"email": "driver@example.com", "code": wrong, "password": "resetpass1"})
check("reset: wrong code refused", r.status_code == 400)
check("reset: short new password refused", c.post("/v1/password/reset", json={"email": "driver@example.com", "code": code, "password": "x"}).status_code == 422)
r = c.post("/v1/password/reset", json={"email": "driver@example.com", "code": f" {code[:3]} {code[3:]} ", "password": "resetpass1"})
check("reset with the code (spaces ignored)", r.status_code == 200 and r.json()["token"])
check("reset ends old logins", c.get("/v1/me", headers=auth(tok)).status_code == 401)
tok = r.json()["token"]
check("code works only once", c.post("/v1/password/reset", json={"email": "driver@example.com", "code": code, "password": "again-pass"}).status_code == 400)
check("login with the new password", c.post("/v1/login", json={"email": "driver@example.com", "password": "resetpass1"}).status_code == 200)

# too many wrong codes: even the right code stops working
accts = APP.app.state.accounts
user, code2 = accts.start_reset("driver@example.com") or (None, None)
for _ in range(A.RESET_TRIES):
    try:
        accts.finish_reset("driver@example.com", "999999" if code2 != "999999" else "888888", "whatever12")
    except A.AccountError:
        pass
try:
    accts.finish_reset("driver@example.com", code2, "whatever12")
    locked = False
except A.AccountError:
    locked = True
check("5 wrong codes lock the code", code2 and locked)

# ---- delete account -----------------------------------------------------------------------
check("delete: wrong password", c.post("/v1/me/delete", headers=auth(tok), json={"password": "wrong-one"}).status_code == 403)
r = c.post("/v1/me/delete", headers=auth(tok), json={"password": "resetpass1"})
check("delete account", r.status_code == 200)
check("deleted: token no longer works", c.get("/v1/me", headers=auth(tok)).status_code == 401)
check("deleted: cannot log in", c.post("/v1/login", json={"email": "driver@example.com", "password": "resetpass1"}).status_code == 401)
check("deleted: email can sign up again", c.post("/v1/signup", json={"email": "driver@example.com", "password": "longenough"}).status_code == 200)

check("health", c.get("/health").json() == {"ok": True, "accounts": True})
print("\nALL PASS" if ok else "\nFAILURES")
sys.exit(0 if ok else 1)

"""Tests for driver accounts (accounts.py + the account endpoints in app.py).
Run:  venv\\Scripts\\python test_accounts.py      (no network, no files: an in-memory database)"""
import re
import sys
import time

from fastapi.testclient import TestClient

import accounts as A
import app as APP

APP.time.sleep = lambda s: None                      # skip the 1-second wait after a wrong password
APP.SIGNUP_EMAIL_CODE = True                         # most tests cover the emailed-code sign-up
APP.app.state.accounts = A.Accounts("sqlite://", secret="test-secret")
mails = []          # password reset emails
codes = []          # sign-up code emails


def fake_mail(to, subject, text):
    (codes if "sign-up" in subject else mails).append((to, subject, text))


APP.app.state.send_mail = fake_mail
c = TestClient(APP.app)

ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, extra)


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


def last_code():
    return re.search(r"\b(\d{6})\b", codes[-1][2]).group(1)


def signup(**body):
    """Both sign-up steps: ask for the emailed code, then sign up with it.  Returns the step-2 response."""
    r = c.post("/v1/signup/code", json=body)
    assert r.status_code == 200, r.text
    return c.post("/v1/signup", json={**body, "code": last_code()})


def forget_resend_wait():
    """Tests ask for several codes for the same number in a row; skip the one-minute wait."""
    with APP.app.state.accounts.engine.begin() as conn:
        conn.execute(A.update(A.signup_codes).values(created=0))


# ---- phone numbers ------------------------------------------------------------------------
for raw, want in [("(555) 234-5678", "+15552345678"), ("555.234.5678", "+15552345678"), ("+1 555 234 5678", "+15552345678"),
                  ("1-555-234-5678", "+15552345678"), ("5552345678", "+15552345678")]:
    check(f"phone {raw!r} is read", A.clean_phone(raw) == want, A.clean_phone(raw))
for raw in ["", "12345", "555-234-567", "+44 20 7946 0958", "055-234-5678", "555-034-5678", "phone"]:
    try:
        A.clean_phone(raw)
        refused = False
    except A.AccountError:
        refused = True
    check(f"phone {raw!r} is refused", refused)

# ---- sign-up ------------------------------------------------------------------------------
SAM = {"email": " Driver@Example.com ", "password": "longenough", "name": "Sam Driver", "phone": "(555) 234-5678"}
check("sign-up needs a phone", c.post("/v1/signup/code", json={**SAM, "phone": ""}).status_code == 422)
check("bad email is refused", c.post("/v1/signup/code", json={**SAM, "email": "not-an-email"}).status_code == 422)
check("short password is refused", c.post("/v1/signup/code", json={**SAM, "password": "short"}).status_code == 422)
check("too-long name is refused", c.post("/v1/signup/code", json={**SAM, "name": "x" * 101}).status_code == 422)
check("no email sent for refused details", not codes)
check("no code, no account", c.post("/v1/signup", json=SAM).status_code == 400)

r = c.post("/v1/signup/code", json=SAM)
check("step 1 emails a code", r.status_code == 200 and r.json()["email"] == "driver@example.com" and len(codes) == 1
      and codes[0][0] == "driver@example.com" and "sign-up code" in codes[0][2], r.text[:200])
check("no account before the code is entered",
      c.post("/v1/login", json={"email": "driver@example.com", "password": "longenough"}).status_code == 401)
r = c.post("/v1/signup/code", json=SAM)
check("a new code only after a minute", r.status_code == 429 and len(codes) == 1, r.status_code)
code = last_code()
wrong = "000000" if code != "000000" else "111111"
check("wrong code is refused", c.post("/v1/signup", json={**SAM, "code": wrong}).status_code == 400)
check("code works only for the email it was sent for",
      c.post("/v1/signup", json={**SAM, "email": "someone@example.com", "code": code}).status_code == 400)
check("code works only with the phone it was asked with",
      c.post("/v1/signup", json={**SAM, "phone": "555-234-0000", "code": code}).status_code == 400)
r = c.post("/v1/signup", json={**SAM, "code": f" {code[:3]} {code[3:]} "})
j = r.json()
check("sign-up with the code works (spaces ignored)",
      r.status_code == 200 and j["token"] and j["user"]["email"] == "driver@example.com", r.text[:200])
check("the account keeps the checked phone number", j["user"]["phone"] == "+15552345678", j["user"].get("phone"))
tok = j["token"]
acc = j["user"]["access"]
check("new account gets the free month", acc["active"] and acc["plan"] == "trial" and acc["days_left"] == 30, acc)
check("code works only once", c.post("/v1/signup", json={**SAM, "email": "sam2@example.com", "code": code}).status_code == 400)
check("same email again is refused", c.post("/v1/signup/code", json={**SAM, "password": "otherpass1"}).status_code == 409)

# too many wrong codes: even the right code stops working
LOCK = {"email": "lock@example.com", "password": "longenough", "phone": "555-234-1111"}
c.post("/v1/signup/code", json=LOCK)
code = last_code()
for _ in range(A.SIGNUP_TRIES):
    c.post("/v1/signup", json={**LOCK, "code": "999999" if code != "999999" else "888888"})
check("5 wrong codes lock the sign-up code", c.post("/v1/signup", json={**LOCK, "code": code}).status_code == 400)
forget_resend_wait()
check("a new code works after that", signup(**LOCK).status_code == 200)

# the email could not be sent: an error to show, and asking again right away works
def failing(to, subject, text):
    raise APP.mailer.MailError("down")
APP.app.state.send_mail = failing
FAIL = {"email": "fail@example.com", "password": "longenough", "phone": "555-234-2222"}
r = c.post("/v1/signup/code", json=FAIL)
check("email could not be sent -> 503 with a message", r.status_code == 503 and "email" in r.json()["detail"], r.text[:200])
APP.app.state.send_mail = fake_mail
check("after a failed email, a new code right away", c.post("/v1/signup/code", json=FAIL).status_code == 200)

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
forget_resend_wait()
r = signup(email="Driver@example.com", password="longenough", name="Sam Driver", phone="555-234-9999")
check("deleted: email can sign up again", r.status_code == 200, r.text[:200])
acc = r.json()["user"]["access"]
check("same email, new phone: no second free month", not acc["active"] and acc["days_left"] == 0, acc)
r = c.post("/v1/route", headers=auth(r.json()["token"]), json={"legs": []})
check("signed up again: routes need a plan (402)", r.status_code == 402, r.status_code)
forget_resend_wait()
r = signup(email="brand-new@example.com", password="longenough", phone="+1 (555) 234-5678")
acc = r.json()["user"]["access"]
check("new email, same phone: no second free month", r.status_code == 200 and not acc["active"], acc)
r = signup(email="other@example.com", password="longenough", phone="555-234-3333")
check("a new email and a new phone get the free month", r.json()["user"]["access"]["days_left"] == 30)
with accts.engine.connect() as conn:
    kept = [row[0] for row in conn.execute(A.select(A.trials_used.c.email_hash))]
check("only hashes are kept, not emails or numbers",
      kept and all("@" not in k and "+1" not in k and len(k) == 64 for k in kept))

# an account made before trials_used existed: deleting it still records the email
accts2 = A.Accounts("sqlite://", secret="s2")
_, code2 = accts2.start_signup("old@example.com", "longenough", "555-234-4444")
u2 = accts2.signup("old@example.com", "longenough", "555-234-4444", code2)
with accts2.engine.begin() as conn:
    conn.execute(A.delete(A.trials_used))
accts2.delete(u2["id"], "longenough")
_, code2 = accts2.start_signup("old@example.com", "longenough", "555-234-5555")
check("older account: delete records the email",
      not A.Accounts.has_access(accts2.signup("old@example.com", "longenough", "555-234-5555", code2)))

# email confirmation turned off (SIGNUP_EMAIL_CODE unset): the account is made from the details alone
APP.SIGNUP_EMAIL_CODE = False
sent = len(codes)
NOCODE = {"email": "nocode@example.com", "password": "longenough", "phone": "555-234-7777", "name": "No Code"}
r = c.post("/v1/signup/code", json=NOCODE)
check("code off: details checked, no email sent", r.status_code == 200 and r.json()["verify"] is False and len(codes) == sent, r.text)
check("code off: bad details still refused", c.post("/v1/signup/code", json={**NOCODE, "password": "short"}).status_code == 422)
r = c.post("/v1/signup", json=NOCODE)
check("code off: sign-up without a code works", r.status_code == 200 and r.json()["user"]["email"] == "nocode@example.com", r.text)
check("code off: same email again is refused", c.post("/v1/signup", json=NOCODE).status_code == 409)
APP.SIGNUP_EMAIL_CODE = True

check("health", c.get("/health").json() == {"ok": True, "accounts": True})
print("\nALL PASS" if ok else "\nFAILURES")
sys.exit(0 if ok else 1)

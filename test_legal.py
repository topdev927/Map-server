"""Checks for the Terms and Privacy pages:  python test_legal.py"""
import os
os.environ.setdefault("APP_SECRET", "test-secret")
for k in ("LEGAL_NAME", "CONTACT_EMAIL", "LEGAL_STATE"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient
import app as server

fails = 0
def check(name, ok):
    global fails
    print(("ok   " if ok else "FAIL ") + name)
    fails += not ok

c = TestClient(server.app)
t, p = c.get("/terms"), c.get("/privacy")
check("terms page is public HTML", t.status_code == 200 and t.headers["content-type"].startswith("text/html"))
check("privacy page is public HTML", p.status_code == 200 and "Privacy Policy" in p.text)
check("unset name falls back to Wideload", "Wideload" in t.text and "Permit Route" not in t.text and "None" not in t.text)
check("terms say auto-renewal and how to cancel", "renew automatically" in t.text and "Manage subscription" in t.text)
check("terms say the permit comes first", "follow the permit" in t.text)
check("privacy says location stays on the device", "not sent to our server" in p.text)

os.environ.update(LEGAL_NAME="Road <Tools> LLC", CONTACT_EMAIL="help@example.com", LEGAL_STATE="Texas")
t, p = c.get("/terms"), c.get("/privacy")
check("business details are filled in", "help@example.com" in t.text and "State of Texas" in t.text)
check("details are escaped", "Road &lt;Tools&gt; LLC" in p.text and "<Tools>" not in p.text)

print("ALL PASS" if not fails else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)

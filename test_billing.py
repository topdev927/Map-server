"""Tests for payments (billing.py + the /v1/billing endpoints in app.py).
Run:  venv\\Scripts\\python test_billing.py      (no network: a fake Stripe, an in-memory database)"""
import json
import os
import sys
import time

os.environ.update(STRIPE_PRICE_MONTHLY="price_month", STRIPE_PRICE_YEARLY="price_year",
                  STRIPE_WEBHOOK_SECRET="whsec_test", WEB_ORIGINS="https://app.example.com")

from fastapi.testclient import TestClient  # noqa: E402

import accounts as A  # noqa: E402
import app as APP  # noqa: E402
import billing as B  # noqa: E402

APP._ORIGINS = ["https://app.example.com"]   # read when app.py was imported
APP.time.sleep = lambda s: None
APP.SIGNUP_EMAIL_CODE = False
APP.app.state.accounts = A.Accounts("sqlite://", secret="test-secret")
accts = APP.app.state.accounts
DAY = 86400


class FakeStripe:
    """Keeps subscriptions like Stripe would; records what was asked."""

    def __init__(self):
        self.subs, self.checkouts, self.portals, self.cancelled, self.customers = {}, [], [], [], []
        self.down = False

    def _check(self):
        if self.down:
            raise B.BillingError(503, "The payment service could not be reached.")

    def create_customer(self, params):
        self._check()
        self.customers.append(params)
        return {"id": f"cus_{len(self.customers)}"}

    gone = {"cus_gone"}   # customers this Stripe account does not know (made with another key)

    def _known(self, customer):
        if customer in self.gone:
            raise B.BillingError(502, "The payment service answered with an error.",
                                 code="resource_missing", param="customer")

    def create_checkout(self, params):
        self._check()
        self._known(params.get("customer"))
        self.checkouts.append(params)
        return {"url": f"https://checkout.stripe.test/{len(self.checkouts)}"}

    def create_portal(self, params):
        self._check()
        self._known(params.get("customer"))
        self.portals.append(params)
        return {"url": "https://billing.stripe.test/portal"}

    def get_subscription(self, sub_id):
        self._check()
        return self.subs[sub_id]

    def cancel_subscription(self, sub_id):
        self._check()
        self.cancelled.append(sub_id)
        self.subs[sub_id]["status"] = "canceled"

    def get_price(self, pid):
        self._check()
        return {"price_month": {"unit_amount": 2900, "currency": "usd", "recurring": {"interval": "month"}},
                "price_year": {"unit_amount": 29000, "currency": "usd", "recurring": {"interval": "year"}}}[pid]

    def sub(self, sid, uid, customer, price, status="active", end=None, start=None, **more):
        """A subscription in the newer API layout (period dates on the item)."""
        now = time.time()
        self.subs[sid] = {"id": sid, "object": "subscription", "customer": customer, "status": status,
                          "metadata": {"uid": str(uid)}, "cancel_at_period_end": False, "cancel_at": None,
                          "items": {"data": [{"price": {"id": price},
                                              "current_period_start": start or now,
                                              "current_period_end": end or now + 30 * DAY}]}, **more}
        return self.subs[sid]


stripe = FakeStripe()
APP.app.state.stripe = stripe
c = TestClient(APP.app)
ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, extra)


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


def signup(email, phone):
    r = c.post("/v1/signup", json={"email": email, "password": "longenough", "phone": phone, "name": "Sam"})
    assert r.status_code == 200, r.text
    return r.json()["token"], r.json()["user"]["id"]


def hook(event_type, obj, secret="whsec_test", t=None):
    body = json.dumps({"id": "evt_1", "type": event_type, "data": {"object": obj}}).encode()
    return c.post("/v1/billing/webhook", content=body,
                  headers={"stripe-signature": B.sign(body, secret, t), "content-type": "application/json"})


def access(tok):
    return c.get("/v1/me", headers=auth(tok)).json()["user"]["access"]


# ---- signatures -----------------------------------------------------------------------------
body = b'{"type":"x"}'
check("signature: a correct one is accepted", B.verify_signature(body, B.sign(body, "s"), "s") == {"type": "x"})
for name, header, secret in [("wrong secret", B.sign(body, "other"), "s"), ("no header", "", "s"),
                             ("garbage", "t=abc,v1=zz", "s"), ("no secret set", B.sign(body, "s"), "")]:
    try:
        B.verify_signature(body, header, secret)
        refused = False
    except B.BillingError:
        refused = True
    check(f"signature: {name} is refused", refused)
try:
    B.verify_signature(body, B.sign(body, "s", t=time.time() - 3600), "s")
    refused = False
except B.BillingError:
    refused = True
check("signature: an old message sent again is refused", refused)
check("form encoding is Stripe's", B._form({"a": {"b": 1}, "c": [{"d": "x"}], "e": True, "f": None})
      == [("a[b]", "1"), ("c[0][d]", "x"), ("e", "true")])

# ---- plans ----------------------------------------------------------------------------------
r = c.get("/v1/billing/plans").json()
check("plans: prices come from Stripe", r["available"] and
      {p["plan"]: (p["amount"], p["interval"]) for p in r["plans"]} == {"monthly": (2900, "month"), "yearly": (29000, "year")}, r)

# ---- checkout -------------------------------------------------------------------------------
tok, uid = signup("sam@example.com", "555-234-5678")
check("checkout needs a login", c.post("/v1/billing/checkout", json={"plan": "monthly"}).status_code == 401)
check("checkout: unknown plan refused", c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "weekly"}).status_code == 422)
r = c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "yearly"})
check("checkout gives the Stripe page", r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.test/"), r.text)
co = stripe.checkouts[-1]
check("checkout: the yearly price, as a subscription", co["mode"] == "subscription" and co["line_items"][0]["price"] == "price_year")
check("checkout: tied to the account", co["client_reference_id"] == uid and co["subscription_data"]["metadata"]["uid"] == uid)
check("checkout: free days kept (Stripe trial ends with the free month)",
      abs(co["subscription_data"]["trial_end"] - accts.get(uid)["access_until"]) < 2, co["subscription_data"])
check("checkout: phone returns to the 'back to the app' page",
      co["success_url"].endswith("/v1/billing/done?result=paid") and co["cancel_url"].endswith("result=canceled"), co)
check("checkout: a Stripe customer is made once", accts.get(uid)["stripe_customer"] == "cus_1")
c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "monthly"})
check("checkout again: the same customer", len(stripe.customers) == 1 and stripe.checkouts[-1]["customer"] == "cus_1")
check("checking out grants nothing by itself", access(tok)["plan"] == "trial" and not access(tok)["subscribed"])

r = c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "monthly", "return_to": "https://app.example.com/"})
check("checkout from the web app returns there", stripe.checkouts[-1]["success_url"] == "https://app.example.com/?billing=paid")
c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "monthly", "return_to": "https://evil.example.net/"})
check("checkout never returns to someone else's site", "evil" not in stripe.checkouts[-1]["success_url"])

# ---- webhook: the subscription starts ---------------------------------------------------------
check("webhook: a forged message is refused", hook("checkout.session.completed", {}, secret="wrong").status_code == 400)
trial_end = accts.get(uid)["access_until"]
stripe.sub("sub_1", uid, "cus_1", "price_year", status="trialing", end=trial_end, trial_end=trial_end)
r = hook("checkout.session.completed", {"object": "checkout.session", "subscription": "sub_1", "customer": "cus_1"})
a = access(tok)
check("paid during the free month: yearly plan, free days kept",
      r.status_code == 200 and a["plan"] == "yearly" and a["subscribed"] and a["renews"] and a["days_left"] in (31, 32), (r.text, a))

stripe.subs["sub_1"]["status"] = "active"
stripe.subs["sub_1"]["items"]["data"][0]["current_period_end"] = time.time() + 365 * DAY
r = hook("invoice.paid", {"object": "invoice", "parent": {"subscription_details": {"subscription": "sub_1"}}})
check("first payment (newer invoice layout): a year of access", access(tok)["days_left"] in (367, 368), access(tok))
r = hook("invoice.paid", {"object": "invoice", "parent": {"subscription_details": {"subscription": "sub_1"}}})
check("the same event twice changes nothing", access(tok)["days_left"] in (367, 368))
check("checkout while subscribed is refused",
      c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "monthly"}).status_code == 409)
check("other events are ignored", hook("customer.created", {"object": "customer"}).json()["result"] == "ignored")

# older API layout: period dates on the subscription itself
old = stripe.sub("sub_1", uid, "cus_1", "price_month")
old["current_period_end"] = time.time() + 10 * DAY
del old["items"]["data"][0]["current_period_end"]
hook("customer.subscription.updated", {"object": "subscription", "id": "sub_1"})
check("switched to monthly (older layout read too)", access(tok)["plan"] == "monthly" and access(tok)["days_left"] in (12, 13), access(tok))

# ---- cancelling, failed cards, the end --------------------------------------------------------
stripe.sub("sub_1", uid, "cus_1", "price_month", cancel_at_period_end=True)
hook("customer.subscription.updated", {"object": "subscription", "id": "sub_1"})
a = access(tok)
check("cancelled: access until the period end, no renewal", a["active"] and a["subscribed"] and not a["renews"], a)
check("portal opens Stripe's page", c.post("/v1/billing/portal", headers=auth(tok), json={}).json()["url"].startswith("https://billing"))

stripe.sub("sub_1", uid, "cus_1", "price_month", status="past_due", start=time.time() - 1 * DAY, end=time.time() + 29 * DAY)
hook("invoice.payment_failed", {"object": "invoice", "subscription": "sub_1"})
check("card failed: a few days while Stripe retries", access(tok)["days_left"] == 6, access(tok))

stripe.sub("sub_1", uid, "cus_1", "price_month", status="canceled")
hook("customer.subscription.deleted", {"object": "subscription", "id": "sub_1"})
a = access(tok)
check("subscription ended: no access, can subscribe again", not a["active"] and not a["subscribed"], a)
check("ended: routes need a plan (402)", c.post("/v1/route", headers=auth(tok), json={"legs": []}).status_code == 402)
check("ended: checkout works again", c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "monthly"}).status_code == 200)
check("ended: no free days given (paid already started)", "trial_end" not in stripe.checkouts[-1]["subscription_data"])

# cancelled during the free days: the free month stays
tok2, uid2 = signup("pat@example.com", "555-234-1111")
c.post("/v1/billing/checkout", headers=auth(tok2), json={"plan": "monthly"})
cus2 = accts.get(uid2)["stripe_customer"]
free_end = accts.get(uid2)["access_until"]
stripe.sub("sub_2", uid2, cus2, "price_month", status="trialing", end=free_end, trial_end=free_end)
hook("customer.subscription.created", {"object": "subscription", "id": "sub_2"})
stripe.sub("sub_2", uid2, cus2, "price_month", status="canceled", trial_end=free_end)
hook("customer.subscription.deleted", {"object": "subscription", "id": "sub_2"})
a = access(tok2)
check("cancelled in the free month: free days kept", a["active"] and a["plan"] == "trial" and a["days_left"] == 30, a)

# someone else's subscription cannot change this account
stripe.sub("sub_x", uid2, "cus_someone_else", "price_year")
r = hook("customer.subscription.created", {"object": "subscription", "id": "sub_x"})
check("a subscription of another customer is not applied", r.json()["result"] == "customer mismatch" and access(tok2)["plan"] == "trial")

# ---- deleting the account cancels the subscription ---------------------------------------------
stripe.sub("sub_3", uid2, cus2, "price_month")
hook("customer.subscription.created", {"object": "subscription", "id": "sub_3"})
stripe.down = True
r = c.post("/v1/me/delete", headers=auth(tok2), json={"password": "longenough"})
check("delete: Stripe down -> account kept", r.status_code == 503 and c.get("/v1/me", headers=auth(tok2)).status_code == 200, r.text)
stripe.down = False
r = c.post("/v1/me/delete", headers=auth(tok2), json={"password": "longenough"})
check("delete: the subscription is cancelled first", r.status_code == 200 and stripe.cancelled == ["sub_3"], r.text)
r = hook("customer.subscription.deleted", {"object": "subscription", "id": "sub_3"})
check("a webhook for a deleted account is ignored", r.status_code == 200 and r.json()["result"] == "no account", r.text)

# ---- payments not set up ----------------------------------------------------------------------
APP.app.state.stripe = None
B._plans_cache["plans"] = None
check("not set up: no plans", c.get("/v1/billing/plans").json() == {"available": False, "plans": []})
check("not set up: checkout says so", c.post("/v1/billing/checkout", headers=auth(tok), json={"plan": "monthly"}).status_code == 503)
APP.app.state.stripe = stripe

# ---- a saved customer Stripe does not know (made with the test key, then the live key was set) ----
tok4, uid4 = signup("stale@example.com", "+15555550104")
accts.set_billing(uid4, stripe_customer="cus_gone")
check("stale customer: portal says there is nothing to manage",
      c.post("/v1/billing/portal", headers=auth(tok4), json={}).status_code == 409)
n = len(stripe.customers)
r = c.post("/v1/billing/checkout", headers=auth(tok4), json={"plan": "monthly"})
new_cus = accts.get(uid4)["stripe_customer"]
check("stale customer: checkout makes a new customer and works", r.status_code == 200 and
      len(stripe.customers) == n + 1 and new_cus not in (None, "cus_gone") and
      stripe.checkouts[-1]["customer"] == new_cus, r.text)
check("stale customer: the next checkout reuses the new customer",
      c.post("/v1/billing/checkout", headers=auth(tok4), json={"plan": "monthly"}).status_code == 200 and
      len(stripe.customers) == n + 1)

# ---- the page Stripe returns to on a phone ---------------------------------------------------
r = c.get("/v1/billing/done?result=paid")
check("done page links back to the app", r.status_code == 200 and "permitroute://billing" in r.text and "Thank you" in r.text)
check("done page: unknown result is harmless", "<script>alert" not in c.get("/v1/billing/done?result=<script>alert(1)</script>").text)

# ---- an older database gets the new columns ----------------------------------------------------
import sqlalchemy as sa  # noqa: E402
eng_url = "sqlite:///" + os.path.join(os.environ.get("TEMP", "."), "permit_billing_migrate_test.db")
if os.path.exists(eng_url[10:]):
    os.remove(eng_url[10:])
eng = sa.create_engine(eng_url)
with eng.begin() as conn:
    conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(254) NOT NULL UNIQUE, "
                         "pw_hash VARCHAR(255) NOT NULL, name VARCHAR(100) NOT NULL, company VARCHAR(100) NOT NULL, "
                         "phone VARCHAR(40) NOT NULL, created FLOAT NOT NULL, plan VARCHAR(20) NOT NULL, "
                         "access_until FLOAT NOT NULL, token_ver INTEGER NOT NULL)"))
    conn.execute(sa.text("INSERT INTO users VALUES (1,'old@example.com','x','','','',0,'trial',0,0)"))
eng.dispose()
old_db = A.Accounts(eng_url, secret="s")
u = old_db.set_billing(1, stripe_customer="cus_9")
check("older database: columns added, old account kept", u["email"] == "old@example.com" and u["stripe_customer"] == "cus_9")
old_db.engine.dispose()
os.remove(eng_url[10:])

print("\nALL PASS" if ok else "\nFAILURES")
sys.exit(0 if ok else 1)

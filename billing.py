"""Paid plans through Stripe: the monthly and yearly subscriptions.

How it works:
  1. The app asks for a checkout (POST /v1/billing/checkout); the server makes a Stripe Checkout page
     for this account and returns its address.  The app opens it in the browser; the driver pays there.
  2. Stripe tells the server what happened through its webhook (POST /v1/billing/webhook).  ONLY the
     webhook gives or ends access: the server reads the subscription back from Stripe and sets the
     account's plan and access_until (accounts.py).  Coming back to the app proves nothing.
  3. Renewals, failed cards, cancellations and refunds arrive the same way, later.
  4. "Manage subscription" opens Stripe's customer portal (change plan, card, receipts, cancel).

A driver still in the free month keeps the free days: the subscription starts with a Stripe trial
that ends when the free month ends, so the first payment is taken then.

Stripe is called over its web API with the standard library (no extra package).

Settings (environment variables):
  STRIPE_SECRET_KEY      sk_live_... (or sk_test_... while testing)
  STRIPE_WEBHOOK_SECRET  whsec_... of the webhook endpoint made in the Stripe dashboard
  STRIPE_PRICE_MONTHLY   price_... of the monthly price
  STRIPE_PRICE_YEARLY    price_... of the yearly price
  STRIPE_TAX             1 = let Stripe Tax add US sales tax at checkout (turn Stripe Tax on first)
"""
import hashlib
import hmac
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

DAY = 86400.0
GRACE = 2 * DAY            # a renewal is paid at the period end; its webhook may come a little later
PAST_DUE_DAYS = 7          # a failed renewal: access for this long while Stripe retries the card
MIN_TRIAL = 49 * 3600      # Stripe needs a trial to end at least 48 hours from now
PLANS_CACHE_SECONDS = 600
ACTIVE = ("active", "trialing", "past_due")
ENDED = ("canceled", "unpaid", "incomplete_expired")

_log = logging.getLogger("uvicorn.error")


class BillingError(Exception):
    """A billing request that cannot be done; status = the HTTP status to answer with."""

    def __init__(self, status, message, code=None, param=None):
        super().__init__(message)
        self.status, self.message = status, message
        self.code, self.param = code, param   # Stripe's error code and the parameter it is about


def _missing_customer(e):
    """Stripe does not know the saved customer: it was made with another key (test vs live, or
    another Stripe account) or deleted in the dashboard."""
    return e.code == "resource_missing" and e.param == "customer"


def prices():
    """{plan: Stripe price id} from the settings (only the ones that are set)."""
    out = {"monthly": os.environ.get("STRIPE_PRICE_MONTHLY", "").strip(),
           "yearly": os.environ.get("STRIPE_PRICE_YEARLY", "").strip()}
    return {k: v for k, v in out.items() if v}


# ---- talking to Stripe ----------------------------------------------------------------------
def _form(params, prefix=""):
    """Stripe's form encoding: {"a": {"b": 1}, "c": [x]} -> a[b]=1, c[0]=x."""
    out = []
    items = params.items() if isinstance(params, dict) else enumerate(params)
    for k, v in items:
        key = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, (dict, list)):
            out += _form(v, key)
        elif isinstance(v, bool):
            out.append((key, "true" if v else "false"))
        elif v is not None:
            out.append((key, str(v)))
    return out


class Stripe:
    """The few Stripe calls the server needs."""

    API = "https://api.stripe.com/v1"

    def __init__(self, key):
        self.key = key

    def call(self, method, path, params=None):
        data = urllib.parse.urlencode(_form(params or {})).encode()
        url = self.API + path
        if method == "GET" and data:
            url, data = url + "?" + data.decode(), None
        req = urllib.request.Request(url, data=data if method != "GET" else None, method=method,
                                     headers={"Authorization": f"Bearer {self.key}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read())["error"]
            except Exception:  # noqa: BLE001
                err = {}
            msg = err.get("message") or f"HTTP {e.code}"
            _log.error("Stripe %s %s failed: %s", method, path, msg)
            raise BillingError(502, "The payment service answered with an error. Try again in a few minutes.",
                               code=err.get("code"), param=err.get("param")) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise BillingError(503, "The payment service could not be reached. Try again in a few minutes.") from None

    def create_customer(self, params):
        return self.call("POST", "/customers", params)

    def create_checkout(self, params):
        return self.call("POST", "/checkout/sessions", params)

    def create_portal(self, params):
        return self.call("POST", "/billing_portal/sessions", params)

    def get_subscription(self, sub_id):
        return self.call("GET", f"/subscriptions/{urllib.parse.quote(sub_id)}")

    def cancel_subscription(self, sub_id):
        return self.call("DELETE", f"/subscriptions/{urllib.parse.quote(sub_id)}")

    def get_price(self, price_id):
        return self.call("GET", f"/prices/{urllib.parse.quote(price_id)}")


def client_from_env():
    """A Stripe client when the server is set up for payments, else None."""
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    return Stripe(key) if key else None


# ---- webhook signatures ---------------------------------------------------------------------
def verify_signature(payload: bytes, header: str, secret: str, tolerance=300, now=None):
    """Checks the Stripe-Signature header ("t=...,v1=...") the way Stripe documents it.
    Returns the event (a dict); raises BillingError(400) when it is not from Stripe."""
    bad = BillingError(400, "Invalid signature.")
    if not secret or not header:
        raise bad
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    stamps = [v for k, v in parts if k.strip() == "t"]
    sigs = [v for k, v in parts if k.strip() == "v1"]
    if not stamps or not sigs:
        raise bad
    try:
        t = int(stamps[0])
    except ValueError:
        raise bad from None
    want = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, s.strip()) for s in sigs):
        raise bad
    if abs((now or time.time()) - t) > tolerance:
        raise bad   # an old message sent again
    try:
        return json.loads(payload)
    except ValueError:
        raise bad from None


def sign(payload: bytes, secret: str, t=None):
    """A Stripe-Signature header for payload (for tests)."""
    t = int(t or time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={sig}"


# ---- plans and prices -----------------------------------------------------------------------
_plans_cache = {"at": 0.0, "plans": None}


def plans(stripe):
    """[{plan, amount (cents), currency, interval}] read from Stripe, kept for 10 minutes.
    The prices are set only in the Stripe dashboard."""
    if stripe is None or not prices():
        return []
    now = time.time()
    if _plans_cache["plans"] is not None and now - _plans_cache["at"] < PLANS_CACHE_SECONDS:
        return _plans_cache["plans"]
    out = []
    for plan, pid in prices().items():
        p = stripe.get_price(pid)
        out.append({"plan": plan, "amount": p.get("unit_amount"), "currency": p.get("currency", "usd"),
                    "interval": (p.get("recurring") or {}).get("interval", "month" if plan == "monthly" else "year")})
    _plans_cache.update(at=now, plans=out)
    return out


# ---- starting a subscription, managing it ---------------------------------------------------
def checkout(accounts, stripe, user, plan, success_url, cancel_url, now=None):
    """The address of a Stripe Checkout page for this account and plan."""
    now = now or time.time()
    if plan not in ("monthly", "yearly"):
        raise BillingError(422, "Choose the monthly or the yearly plan.")
    price = prices().get(plan)
    if stripe is None or not price:
        raise BillingError(503, "Payments are not set up on the server yet.")
    if user.get("stripe_sub") and accounts.has_access(user, now):
        raise BillingError(409, "You already have a subscription. Use \"Manage subscription\" to change or cancel it.")
    def new_customer():
        cid = stripe.create_customer({"email": user["email"], "name": user.get("name") or None,
                                      "metadata": {"uid": user["id"]}})["id"]
        accounts.set_billing(user["id"], stripe_customer=cid)
        return cid

    customer = user.get("stripe_customer") or new_customer()
    sub_data = {"metadata": {"uid": user["id"]}}
    # still in the free month: keep the free days, the first payment is taken when they end
    if user["plan"] == "trial" and user["access_until"] - now >= MIN_TRIAL:
        sub_data["trial_end"] = int(user["access_until"])
    params = {"mode": "subscription", "customer": customer, "client_reference_id": user["id"],
              "line_items": [{"price": price, "quantity": 1}], "subscription_data": sub_data,
              "success_url": success_url, "cancel_url": cancel_url,
              # Stripe turns Managed Payments (Stripe as merchant of record, +3.5% fee) on by default for
              # some accounts, and it then refuses products without a tax code. The owner sells himself
              # and uses Stripe Tax (STRIPE_TAX) instead, so it is switched off for every checkout.
              "managed_payments": {"enabled": False}}
    if os.environ.get("STRIPE_TAX", "0").strip() == "1":
        params.update(automatic_tax={"enabled": True}, customer_update={"address": "auto"})
    try:
        session = stripe.create_checkout(params)
    except BillingError as e:
        if not (_missing_customer(e) and user.get("stripe_customer")):
            raise
        # the saved customer is not in this Stripe account (made with the test key, or deleted):
        # make a new one in this account and try once more
        _log.warning("Stripe customer %s of account %s is missing; making a new one",
                     user["stripe_customer"], user["id"])
        params["customer"] = new_customer()
        session = stripe.create_checkout(params)
    return session["url"]


def portal(stripe, user, return_url):
    """The address of Stripe's customer portal for this account (change plan, card, receipts, cancel)."""
    if stripe is None:
        raise BillingError(503, "Payments are not set up on the server yet.")
    if not user.get("stripe_customer"):
        raise BillingError(409, "There is no subscription to manage yet. Choose a plan first.")
    try:
        return stripe.create_portal({"customer": user["stripe_customer"], "return_url": return_url})["url"]
    except BillingError as e:
        if _missing_customer(e):
            raise BillingError(409, "There is no subscription to manage yet. Choose a plan first.") from None
        raise


def cancel_for_delete(stripe, user):
    """The account is being deleted: stop its subscription first, so it is never charged again."""
    if not user.get("stripe_sub"):
        return
    if stripe is None:
        raise BillingError(503, "Your subscription could not be cancelled right now, so the account was not deleted. "
                                "Try again later.")
    try:
        stripe.cancel_subscription(user["stripe_sub"])
    except BillingError as e:
        raise BillingError(e.status, "Your subscription could not be cancelled right now, so the account was not "
                                     "deleted. Try again in a few minutes.") from None


# ---- webhook events -------------------------------------------------------------------------
def _sub_id(obj):
    """The subscription an event's object is about (a subscription, a checkout session or an invoice)."""
    if obj.get("object") == "subscription":
        return obj.get("id")
    sub = obj.get("subscription")
    if sub is None:   # newer API versions keep it under parent.subscription_details on invoices
        sub = ((obj.get("parent") or {}).get("subscription_details") or {}).get("subscription")
    return sub.get("id") if isinstance(sub, dict) else sub


def _item(sub):
    data = ((sub.get("items") or {}).get("data")) or [{}]
    return data[0]


def _period(sub, which):
    """current_period_start / _end: on the subscription (older API versions) or on its item (newer)."""
    v = sub.get(which)
    return float(v if v is not None else _item(sub).get(which) or 0)


def _plan_of(sub):
    price = (_item(sub).get("price") or {}).get("id")
    for plan, pid in prices().items():
        if pid == price:
            return plan
    return None


def handle_event(accounts, stripe, event, now=None):
    """Applies one webhook event.  Returns a short note of what was done (for the log and tests).
    The subscription is always read back from Stripe, so events arriving late, twice or out of
    order all end in the same, current state."""
    kind = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    if not (kind.startswith("customer.subscription.") or kind in (
            "checkout.session.completed", "invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed")):
        return "ignored"
    sub_id = _sub_id(obj)
    if not sub_id:
        return "no subscription"
    return apply_subscription(accounts, stripe.get_subscription(sub_id), now=now)


def apply_subscription(accounts, sub, now=None):
    """Sets the account's plan and access from the subscription as Stripe has it now."""
    now = now or time.time()
    uid = str((sub.get("metadata") or {}).get("uid") or "")
    user = accounts.get(int(uid)) if uid.isdigit() else None
    if user is None:
        user = accounts.by_stripe_customer(sub.get("customer"))
    if user is None:
        _log.warning("Stripe subscription %s: no account (deleted?)", sub.get("id"))
        return "no account"
    if user.get("stripe_customer") and user["stripe_customer"] != sub.get("customer"):
        _log.warning("Stripe subscription %s: customer does not match account %s", sub.get("id"), user["id"])
        return "customer mismatch"
    status = sub.get("status")
    if status in ACTIVE:
        plan = _plan_of(sub)
        if plan is None:
            _log.warning("Stripe subscription %s: unknown price", sub.get("id"))
            return "unknown price"
        if status == "past_due":   # the renewal failed: a few days while Stripe retries the card
            until = _period(sub, "current_period_start") + PAST_DUE_DAYS * DAY
        else:
            until = _period(sub, "current_period_end") + GRACE
        renews = not (sub.get("cancel_at_period_end") or sub.get("cancel_at"))
        accounts.set_access(user["id"], plan, until)
        accounts.set_billing(user["id"], stripe_customer=sub.get("customer"), stripe_sub=sub["id"],
                             sub_renews=1 if renews else 0)
        return f"{plan} {status}"
    if status in ENDED:
        if user.get("stripe_sub") not in (None, sub["id"]):
            return "old subscription"   # an earlier subscription; the current one decides
        # access ends now; free-month days that were still left (a Stripe trial) are kept
        until = min(user["access_until"], max(now, float(sub.get("trial_end") or 0)))
        accounts.set_access(user["id"], "trial" if until > now else user["plan"], until)
        accounts.set_billing(user["id"], stripe_sub=None, sub_renews=0)
        return f"ended ({status})"
    return f"waiting ({status})"   # incomplete: the first payment is not done yet

"""Permit Route server: the HTTP API used by the Permit Route app (../frontend: web, Android, iOS).
The app is hosted separately and only needs this server's address.

GET  /                  -> {service, ok}  (shows the server is up)
GET  /health            -> {ok, accounts}
Accounts (no login needed):
POST /v1/signup/code    {email, password, phone, name?, company?} -> {ok, email, minutes}   (emails a 6-digit code)
POST /v1/signup         {email, password, phone, code, name?, company?} -> {token, user}
                        (the free month: once per email and once per phone number)
POST /v1/login          {email, password} -> {token, user}
POST /v1/password/forgot {email} -> {ok}            (emails a 6-digit code)
POST /v1/password/reset  {email, code, password} -> {token, user}
Logged in ("Authorization: Bearer <token>"):
GET  /v1/me             -> {user}         (profile + access: active, plan, until, days_left)
PATCH /v1/me            {name?, company?, phone?} -> {user}
POST /v1/me/password    {current, new} -> {token, user}   (other devices are logged out)
POST /v1/me/delete      {password} -> {ok}     (a running subscription is cancelled first)
Payments (billing.py, Stripe):
GET  /v1/billing/plans  -> {available, plans: [{plan, amount, currency, interval}]}   (no login needed)
POST /v1/billing/checkout {plan, return_to?} -> {url}   (logged in: the Stripe page to pay on)
POST /v1/billing/portal   {return_to?} -> {url}         (logged in: Stripe's "manage subscription" page)
POST /v1/billing/webhook  Stripe's events: the ONLY place that gives or ends paid access
GET  /v1/billing/done     the page Stripe returns to on a phone: "back to the app"
GET  /terms, /privacy    the Terms of Service and Privacy Policy pages (legal.py)
Logged in AND access (free month or paid; otherwise 402):
POST /v1/extract        multipart PDF  -> {leg, problems, needs_review}
POST /v1/order          {legs} -> {legs, confident}
POST /v1/route          {legs, start?, end?} -> {geojson, warnings, needs_review}

Run:  uvicorn app:app --host 0.0.0.0 --port 8000
Settings (environment variables):
  APP_SECRET     signs login tokens; a long random value (required on a public server, or every
                 restart logs everyone out)
  DATABASE_URL   the accounts database (Postgres on the host); unset = SQLite file DATA_DIR/accounts.db
  SES_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, MAIL_FROM   Amazon SES, for sign-up and
                 password reset codes (mailer.py); or SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD
  SIGNUP_EMAIL_CODE  1 = sign-up needs the 6-digit code emailed to the driver; unset/0 = the
                 account is made right after the details are entered (no email is sent)
  WEB_ORIGINS    web addresses of the frontend allowed to call the API, comma-separated
                 (e.g. https://routes-app.example.com); unset = any address may call it.
                 Safe either way: the login is a token in a header, not a cookie.
                 Also the only web addresses Stripe may send a driver back to after paying.
  PUBLIC_URL     this server's own public address (e.g. https://map-server-251z.onrender.com), for
                 Stripe's return page; unset = the address the request came in on
  STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PRICE_MONTHLY, STRIPE_PRICE_YEARLY, STRIPE_TAX
                 payments, see billing.py
  LEGAL_NAME, CONTACT_EMAIL, LEGAL_STATE
                 business details shown on /terms and /privacy, see legal.py
"""
import datetime
import json
import logging
import os
import io
import time
import traceback

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import billing as B
import extract_route as X
import geocode as G
import legal
import reader
import route_builder as RB
import accounts as A
import mailer

MAX_PDF_BYTES = 10 * 1024 * 1024
# Email confirmation at sign-up.  Off by default: the code step is skipped but kept, turn it on
# with SIGNUP_EMAIL_CODE=1.
SIGNUP_EMAIL_CODE = os.environ.get("SIGNUP_EMAIL_CODE", "0").strip() == "1"
app = FastAPI(title="Permit route service")
# The web frontend is hosted at another address, so browsers need permission (CORS) to call
# this API.  The Android / iOS apps do not need it.
_ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("WEB_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(CORSMiddleware,
                   allow_origins=_ORIGINS or ["*"],
                   # Flutter web while developing: flutter run -d chrome serves on localhost:<port>
                   allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?" if _ORIGINS else None,
                   allow_methods=["POST", "GET", "PATCH"], allow_headers=["*"])


@app.get("/")
def root():
    return {"service": "Permit Route server", "ok": True}

# ---- accounts ---------------------------------------------------------------------------
# Each driver has an account (accounts.py).  Sign-up and login return a signed token that the
# app sends as "Authorization: Bearer <token>".  Reading permits and drawing routes need an
# account with access: the free month after sign-up, later a paid plan.
app.state.accounts = A.Accounts()
app.state.send_mail = mailer.send   # swappable for tests


def _accounts() -> A.Accounts:
    return app.state.accounts


def _fail(e: A.AccountError):
    raise HTTPException(e.status, e.message)


def current_user(authorization: str | None = Header(default=None)):
    tok = (authorization or "").removeprefix("Bearer ").strip()
    user = _accounts().user_from_token(tok) if tok else None
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


def require_access(user=Depends(current_user)):
    if not A.Accounts.has_access(user):
        msg = ("Your free month has ended." if user["plan"] == "trial" else "Your subscription has ended.")
        raise HTTPException(402, msg + " Choose a plan on the Payment page to keep using the map.")
    return user


def _session(user):
    return {"token": _accounts().make_token(user), "user": A.Accounts.public(user)}


class SignupCodeRequest(BaseModel):
    email: str
    password: str
    phone: str = ""
    name: str = ""
    company: str = ""


class SignupRequest(SignupCodeRequest):
    code: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileRequest(BaseModel):
    name: str | None = None
    company: str | None = None
    phone: str | None = None


class PasswordRequest(BaseModel):
    current: str
    new: str


class DeleteRequest(BaseModel):
    password: str


class ForgotRequest(BaseModel):
    email: str


class ResetRequest(BaseModel):
    email: str
    code: str
    password: str


@app.post("/v1/signup/code")
def signup_code(req: SignupCodeRequest):
    """Step 1 of sign-up: checks the details and emails a 6-digit code to the driver.  No account yet.
    With SIGNUP_EMAIL_CODE off, only checks the details and answers verify=false: the app then
    calls /v1/signup without a code."""
    if not SIGNUP_EMAIL_CODE:
        try:
            email, _, _ = _accounts()._check_signup(req.email, req.password, req.phone,
                                                    {"name": req.name, "company": req.company})
        except A.AccountError as e:
            _fail(e)
        return {"ok": True, "email": email, "minutes": 0, "verify": False}
    try:
        email, code = _accounts().start_signup(req.email, req.password, req.phone, name=req.name, company=req.company)
    except A.AccountError as e:
        _fail(e)
    subject, text = mailer.signup_code_email(code, A.SIGNUP_CODE_MINUTES)
    try:
        app.state.send_mail(email, subject, text)
    except mailer.MailError:
        _accounts().drop_signup_code(email)   # nothing was sent, so asking again right away is fine
        raise HTTPException(503, "The email could not be sent right now. Try again in a few minutes.") from None
    return {"ok": True, "email": email, "minutes": A.SIGNUP_CODE_MINUTES, "verify": True}


@app.post("/v1/signup")
def signup(req: SignupRequest):
    """Step 2 of sign-up: the same details plus the emailed code; makes the account and logs in."""
    try:
        user = _accounts().signup(req.email, req.password, req.phone, req.code, verify=SIGNUP_EMAIL_CODE,
                                  name=req.name, company=req.company)
    except A.AccountError as e:
        time.sleep(1)      # slows down guessing
        _fail(e)
    return _session(user)


@app.post("/v1/login")
def login(req: LoginRequest):
    try:
        user = _accounts().login(req.email, req.password)
    except A.AccountError as e:
        time.sleep(1)      # slows down guessing
        _fail(e)
    return _session(user)


@app.get("/v1/me")
def me(user=Depends(current_user)):
    return {"user": A.Accounts.public(user)}


@app.patch("/v1/me")
def update_me(req: ProfileRequest, user=Depends(current_user)):
    try:
        user = _accounts().update_profile(user["id"], **req.model_dump())
    except A.AccountError as e:
        _fail(e)
    return {"user": A.Accounts.public(user)}


@app.post("/v1/me/password")
def change_password(req: PasswordRequest, user=Depends(current_user)):
    try:
        user = _accounts().change_password(user["id"], req.current, req.new)
    except A.AccountError as e:
        time.sleep(1)
        _fail(e)
    return _session(user)   # logins on other devices end; this one gets a new token


@app.post("/v1/me/delete")
def delete_me(req: DeleteRequest, user=Depends(current_user)):
    try:
        _accounts().delete(user["id"], req.password,
                           before=lambda u: B.cancel_for_delete(app.state.stripe, u))
    except A.AccountError as e:
        time.sleep(1)
        _fail(e)
    except B.BillingError as e:
        raise HTTPException(e.status, e.message) from None
    return {"ok": True}


# ---- payments (billing.py) ----------------------------------------------------------------
app.state.stripe = B.client_from_env()   # None = payments not set up; swappable for tests
APP_SCHEME = "permitroute"               # the app's own link (AndroidManifest.xml, Info.plist)


class CheckoutRequest(BaseModel):
    plan: str
    return_to: str | None = None   # web app: the page to come back to; phones: leave out


class PortalRequest(BaseModel):
    return_to: str | None = None


def _web_return(return_to):
    """return_to when it is one of our own web addresses (WEB_ORIGINS, or localhost while
    developing), else None: Stripe must never send a driver to someone else's site."""
    if not return_to:
        return None
    from urllib.parse import urlsplit
    u = urlsplit(return_to)
    if u.scheme not in ("http", "https") or not u.netloc:
        return None
    origin = f"{u.scheme}://{u.netloc}".lower()
    local = u.hostname in ("localhost", "127.0.0.1")
    return return_to if origin in [o.lower() for o in _ORIGINS] or local else None


def _done_url(request: Request, result):
    base = os.environ.get("PUBLIC_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
    return f"{base}/v1/billing/done?result={result}"


def _with_query(url, **q):
    from urllib.parse import urlencode
    return url + ("&" if "?" in url else "?") + urlencode(q)


@app.get("/v1/billing/plans")
def billing_plans():
    try:
        plans = B.plans(app.state.stripe)
    except B.BillingError as e:
        raise HTTPException(e.status, e.message) from None
    return {"available": bool(plans), "plans": plans}


@app.post("/v1/billing/checkout")
def billing_checkout(req: CheckoutRequest, request: Request, user=Depends(current_user)):
    web = _web_return(req.return_to)
    ok = _with_query(web, billing="paid") if web else _done_url(request, "paid")
    back = _with_query(web, billing="canceled") if web else _done_url(request, "canceled")
    try:
        url = B.checkout(_accounts(), app.state.stripe, user, req.plan, ok, back)
    except B.BillingError as e:
        raise HTTPException(e.status, e.message) from None
    return {"url": url}


@app.post("/v1/billing/portal")
def billing_portal(req: PortalRequest, request: Request, user=Depends(current_user)):
    web = _web_return(req.return_to)
    try:
        url = B.portal(app.state.stripe, user, web or _done_url(request, "managed"))
    except B.BillingError as e:
        raise HTTPException(e.status, e.message) from None
    return {"url": url}


@app.post("/v1/billing/webhook")
async def billing_webhook(request: Request):
    payload = await request.body()
    try:
        event = B.verify_signature(payload, request.headers.get("stripe-signature", ""),
                                   os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip())
    except B.BillingError as e:
        raise HTTPException(e.status, e.message) from None
    if app.state.stripe is None:
        raise HTTPException(503, "Payments are not set up on the server.")   # Stripe sends it again later
    try:
        note = B.handle_event(_accounts(), app.state.stripe, event)
    except B.BillingError as e:   # Stripe could not be asked: answer an error, Stripe sends the event again
        raise HTTPException(e.status, e.message) from None
    _log.info("Stripe %s %s: %s", event.get("type"), event.get("id"), note)
    return {"ok": True, "result": note}


_DONE_TEXT = {
    "paid": ("Thank you!", "Your payment went through. Go back to the Wideload app: "
                           "your plan shows there within a few seconds."),
    "canceled": ("No payment was made", "You can choose a plan again any time on the Payment page of the app."),
    "managed": ("All set", "Go back to the Wideload app to see your plan."),
}


@app.get("/v1/billing/done", response_class=HTMLResponse)
def billing_done(result: str = "paid"):
    title, line = _DONE_TEXT.get(result, _DONE_TEXT["managed"])
    link = f"{APP_SCHEME}://billing"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wideload</title>
<style>
 body{{font-family:-apple-system,system-ui,Segoe UI,Roboto,sans-serif;margin:0;min-height:100vh;display:flex;
 align-items:center;justify-content:center;background:#f6f7f9;color:#14181f}}
 main{{max-width:380px;padding:32px 24px;text-align:center}}
 h1{{font-size:22px;margin:0 0 10px}} p{{font-size:15px;line-height:1.5;color:#5b6472;margin:0 0 24px}}
 a{{display:block;background:#2563eb;color:#fff;text-decoration:none;font-weight:600;padding:14px;border-radius:10px}}
</style></head>
<body><main><h1>{title}</h1><p>{line}</p><a href="{link}">Back to the Wideload app</a></main>
<script>setTimeout(function(){{location.href="{link}";}},600);</script>
</body></html>"""


@app.get("/terms", response_class=HTMLResponse)
def terms_page():
    return legal.terms_html()


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page():
    return legal.privacy_html()


@app.post("/v1/password/forgot")
def forgot_password(req: ForgotRequest):
    """Emails a 6-digit code.  Answers the same whether or not the email has an account."""
    hit = _accounts().start_reset(req.email)
    if hit:
        user, code = hit
        subject, text = mailer.reset_code_email(code, A.RESET_MINUTES)
        try:
            app.state.send_mail(user["email"], subject, text)
        except mailer.MailError:
            raise HTTPException(503, "The email could not be sent right now. Try again in a few minutes.") from None
    return {"ok": True, "minutes": A.RESET_MINUTES}


@app.post("/v1/password/reset")
def reset_password(req: ResetRequest):
    try:
        user = _accounts().finish_reset(req.email, req.code, req.password)
    except A.AccountError as e:
        time.sleep(1)
        _fail(e)
    return _session(user)

# swappable for tests
app.state.llm = None   # optional paid backend override (tests)
app.state.fetch = RB.fetch_leg_ways


class LatLon(BaseModel):
    lat: float
    lon: float


class OrderRequest(BaseModel):
    legs: list[dict]


class RouteRequest(BaseModel):
    legs: list[dict]          # route.schema.json objects, in travel order (driver-confirmed)
    start: LatLon | None = None
    end: LatLon | None = None


@app.post("/v1/order", dependencies=[Depends(require_access)])
def order(req: OrderRequest):
    ordered, confident = X.order_legs(req.legs)
    return {"legs": ordered, "confident": confident}


UNREAD_LOG = os.path.join(os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__)), "unread_permits.jsonl")


def _note_unread(e):
    """A permit no reader could read: log it, and add one line (state, time, reason; never the PDF)
    to unread_permits.jsonl, so the most common missing states can be added to the rules first."""
    logging.getLogger("uvicorn.error").warning("permit not read (state %s): %s", e.state or "?", e)
    try:
        with open(UNREAD_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                                "state": e.state, "reason": str(e)[:500]}) + "\n")
    except OSError:
        pass


@app.on_event("startup")
def _check_readers():
    b = reader.backends()
    if not b["fallback_ready"]:
        logging.getLogger("uvicorn.error").warning(
            "No fallback permit reader: only %s permits can be read. Set ANTHROPIC_API_KEY, or run Ollama "
            "with '%s' (ollama pull %s).", "/".join(b["rules_states"]), b["ollama"]["model"], b["ollama"]["model"])


@app.get("/health")
def health():
    return {"ok": True, "accounts": True, "readers": reader.backends()}


@app.post("/v1/extract", dependencies=[Depends(require_access)])
def extract(file: UploadFile = File(...)):
    data = file.file.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(413, "PDF larger than 10 MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(415, "not a PDF")
    try:
        leg, text, method = reader.read_permit(data, llm=app.state.llm)
    except reader.NoBackend as e:
        _note_unread(e)
        raise HTTPException(422, e.user_message)
    except RuntimeError as e:      # e.g. scanned PDF without a text layer
        raise HTTPException(422, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"Could not read this PDF: {type(e).__name__}: {str(e)[:200]}")
    problems, _info = X.validate(leg, text)
    leg = X.enrich(leg)
    return {"leg": leg, "problems": problems, "method": method, "needs_review": X.needs_review(leg, problems)}


@app.post("/v1/route", dependencies=[Depends(require_access)])
def route(req: RouteRequest):
    legs = req.legs
    if not legs:
        raise HTTPException(422, "no legs")
    gaps = X.chain_gaps(legs)

    notes = []

    def ll(p, leg, which, notes=notes):
        """Trip start = first permit's origin, trip end = last permit's destination.
        Order: point the user tapped > coordinates printed on the permit > state line > address search."""
        if p:
            return (p.lat, p.lon), None
        place = leg.get(which) or {}
        if place.get("lat") is not None:
            return (place["lat"], place["lon"]), None
        text, label = place.get("text") or "", "start" if which == "origin" else "end"
        nb = G.state_line(text, leg["state"])
        if not nb and RB.parse_junction(text, leg["state"]):
            # 'FM0423, 1.0mi S of FM0423 & US0380' (TX): found at the junction in the map data by
            # build_trip (its notes say so if it cannot be found there)
            return None, None
        if nb:   # the permit road's closest point to the neighbouring state = where it crosses the line
            notes.append(f"Trip {label} placed where the permit road reaches the {nb} state line ('{text}'). Check it on the map.")
            return G.STATE_CENTER[nb], float("inf")
        hit, q = G.locate(text, leg["state"])
        if hit:
            notes.append(f"Trip {label} estimated from the permit address '{text}' (found '{q}'). Check it on the map.")
            return hit, 15000.0
        where = "where the first permit road meets the second" if which == "origin" else "just after joining the last permit road"
        notes.append(f"Could not find the permit address '{text}' on the map, so the route {label}s {where}. "
                     f"The first/last part of the trip may be missing.")
        return None, None

    # A failed download is not retried within the request (the map servers are busy; retrying
    # only makes the user wait longer).  Successful downloads are NOT kept here: the raw map
    # data is large (hundreds of MB for a long trip) and is only needed while the graph is built.
    # A second build (state by state, below) reads them back from the download cache on disk.
    failed_fetch = {}

    def fetch(state, runs):
        key = (state, tuple(sorted({r.key for r in runs})))
        if key in failed_fetch:
            raise failed_fetch[key]
        try:
            return app.state.fetch(state, runs)
        except RB.MapDataError as e:
            failed_fetch[key] = e
            raise

    # never ask the user: trip start = first permit's origin, trip end = last permit's destination
    start, s_snap = ll(req.start, legs[0], "origin")
    end, e_snap = ll(req.end, legs[-1], "destination")
    try:
        gj, warnings = RB.build_trip(legs, start, end, fetch=fetch, start_snap_m=s_snap, end_snap_m=e_snap,
                                     start_text=_junction_text(legs[0], "origin"),
                                     end_text=_junction_text(legs[-1], "destination"))
        return {"geojson": gj, "warnings": gaps + notes + warnings, "needs_review": bool(gaps + notes + warnings)}
    except (RB.NoPath, RB.MapDataError) as e:
        whole_error = e
    except Exception as e:  # noqa: BLE001
        whole_error = e
        _log_unexpected(e, req)
    if len(legs) == 1:
        _raise(whole_error, legs)

    # The whole trip could not be built in one go (one state's map data missing, or its roads
    # do not connect).  Draw every state that works on its own, and say which ones failed.
    features, warnings, failed, breaks = [], [], [], []
    for i, leg in enumerate(legs):
        st, leg_notes = leg["state"], []
        s, ss = ll(req.start if i == 0 else None, leg, "origin", leg_notes)
        e, es = ll(req.end if i == len(legs) - 1 else None, leg, "destination", leg_notes)
        try:
            g1, w1 = RB.build_trip([leg], s, e, fetch=fetch, start_snap_m=ss, end_snap_m=es,
                                   start_text=_junction_text(leg, "origin") if i == 0 else None,
                                   end_text=_junction_text(leg, "destination") if i == len(legs) - 1 else None)
        except Exception as ex:  # noqa: BLE001
            failed.append(st)
            if isinstance(ex, RB.NoPath):
                brk = route_break(ex, [leg], leg_index=i)
                breaks.append(brk)
                why = brk["message"]
            elif isinstance(ex, RB.MapDataError):
                why = str(ex).split(" Last server answer:")[0] + " The free map servers are busy; try again in a few minutes."
            else:
                why = str(ex)
            warnings.append(f"{st}: route NOT drawn: {why}")
            continue
        for f in g1["features"]:
            f["properties"]["state_leg"] = st
            features.append(f)
        warnings += [f"{st}: {w}" for w in leg_notes + w1]
    if not features:
        _raise(whole_error, legs)
    warnings.insert(0, f"Drawn state by state: {', '.join(failed)} could not be drawn (details below)."
                    if failed else "Drawn state by state (the states could not be joined into one route).")
    return {"geojson": {"type": "FeatureCollection", "features": features},
            "warnings": gaps + warnings, "needs_review": True, "failed_states": failed, "breaks": breaks}


def _junction_text(leg, which):
    """The permit's start / end text when it is a TX-style junction address, else None."""
    p = leg.get(which) or {}
    t = p.get("text") or ""
    return t if p.get("lat") is None and RB.parse_junction(t, leg["state"]) else None


def _step_refs(legs, refs):
    """[(leg, step), ...] -> 'TX step 12' / 'TX steps 12-13' / 'LA step 40, TX step 1' (1-based, as the app shows them)."""
    by_state = {}
    for li, si in refs:
        by_state.setdefault(legs[li]["state"], []).append(si + 1)
    parts = []
    for st, nums in by_state.items():
        nums = sorted(set(nums))
        if len(nums) == 1:
            parts.append(f"{st} step {nums[0]}")
        elif nums == list(range(nums[0], nums[-1] + 1)):
            parts.append(f"{st} steps {nums[0]}-{nums[-1]}")
        else:
            parts.append(f"{st} steps {', '.join(map(str, nums))}")
    return ", ".join(parts)


def route_break(e, legs, leg_index=None):
    """Where a route broke, in the permit's own terms: the steps involved and the spot on the map.
    leg_index: legs is a single permit drawn on its own; its steps are that leg of the whole trip."""
    runs = RB.build_runs(legs)
    msg, roads = str(e), []
    for n in e.roads:
        if not 1 <= n <= len(runs):
            continue
        r = runs[n - 1]
        roads.append({"road": r.raw,
                      "steps": [{"leg": li if leg_index is None else leg_index, "step": si} for li, si in r.steps]})
        # 'road #24' is the server's own count; the user sees the permit's step numbers
        msg = msg.replace(f"road #{n} '{r.raw}'", f"'{r.raw}' ({_step_refs(legs, r.steps)})")
    near = {"lat": e.near[0], "lon": e.near[1]} if e.near else None
    return {"message": msg, "roads": roads, "near": near}


_log = logging.getLogger("uvicorn.error")
FAILED_ROUTE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".last_failed_route.json")


def _log_unexpected(e, req):
    """A crash (not a 'no path' / 'map data' answer): print the traceback and keep the request,
    so the failure can be re-run with:  python -c "import app; app.replay()"."""
    _log.error("route building crashed:\n%s", "".join(traceback.format_exception(e)))
    try:
        with open(FAILED_ROUTE_FILE, "w", encoding="utf-8") as f:
            json.dump(req.model_dump(), f)
    except OSError:
        pass


def replay(path=FAILED_ROUTE_FILE):
    """Re-run the last crashed route request in this process (for debugging)."""
    with open(path, encoding="utf-8") as f:
        return route(RouteRequest(**json.load(f)))


def _raise(e, legs):
    if isinstance(e, RB.NoPath):
        raise HTTPException(409, {**route_break(e, legs), "road": e.road})
    if isinstance(e, RB.MapDataError):
        raise HTTPException(502, {"message": str(e), "hint": "The free public map servers are often busy. Try again in a few minutes, or try one permit alone."})
    raise HTTPException(500, {"message": f"Route building failed: {type(e).__name__}: {str(e)[:300]}"})

"""Driver accounts: sign-up, login, profile, password reset, and access (the free month; paid plans: billing.py).

Storage: DATABASE_URL (Postgres on the host, e.g. Render's "Internal Database URL"), or a SQLite file
on this computer when it is not set (DATA_DIR/accounts.db, default: this folder).

Passwords are stored as scrypt hashes, never as text.  Login tokens are signed with APP_SECRET and
carry the account's token version: changing or resetting the password, or deleting the account,
ends every login made before it.

Sign-up is two steps: start_signup makes a 6-digit code that is emailed to the driver, and signup
creates the account only with that code, so every account has an email address that was proven to work.
A phone number (US / Canada) is also required.

The free month is given once per email and once per phone number: a one-way hash of each email and number
that has had it is kept, also after the account is deleted, so signing up again with the same email or the
same phone does not start a new one.
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
import time

from sqlalchemy import (Column, Float, Integer, MetaData, String, Table, create_engine, delete, insert,
                        inspect, select, text, update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

TRIAL_DAYS = 30          # free month for every new account
TOKEN_DAYS = 30          # a login lasts this long on a device, then the driver logs in again
RESET_MINUTES = 15       # a password reset code works this long
RESET_TRIES = 5          # wrong codes allowed before the code stops working
RESET_RESEND_SECONDS = 60
SIGNUP_CODE_MINUTES = 10  # an emailed sign-up code works this long
SIGNUP_TRIES = 5          # wrong sign-up codes allowed before a new code is needed
SIGNUP_RESEND_SECONDS = 60
MIN_PASSWORD = 8
DAY = 86400.0

_log = logging.getLogger("uvicorn.error")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

meta = MetaData()
users = Table(
    "users", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("email", String(254), nullable=False, unique=True),
    Column("pw_hash", String(255), nullable=False),
    Column("name", String(100), nullable=False, default=""),
    Column("company", String(100), nullable=False, default=""),
    Column("phone", String(40), nullable=False, default=""),
    Column("created", Float, nullable=False),
    Column("plan", String(20), nullable=False, default="trial"),   # trial | monthly | yearly
    Column("access_until", Float, nullable=False),                  # map + permits work until this time
    Column("token_ver", Integer, nullable=False, default=0),
    # payments (billing.py): set only from Stripe's webhook
    Column("stripe_customer", String(64), nullable=True),           # cus_...
    Column("stripe_sub", String(64), nullable=True),                # sub_... while a subscription runs
    Column("sub_renews", Integer, nullable=True),                   # 1 renews, 0 cancelled (ends at the period end)
)
# Columns added after the first release: added to an existing users table on start.
_NEW_USER_COLUMNS = {"stripe_customer": "VARCHAR(64)", "stripe_sub": "VARCHAR(64)", "sub_renews": "INTEGER"}
reset_codes = Table(
    "reset_codes", meta,
    Column("user_id", Integer, primary_key=True),
    Column("code_hash", String(128), nullable=False),
    Column("created", Float, nullable=False),
    Column("expires", Float, nullable=False),
    Column("tries", Integer, nullable=False, default=0),
)
# Sign-up codes emailed to a new driver, waiting to be entered (one per email).
signup_codes = Table(
    "signup_codes", meta,
    Column("email", String(254), primary_key=True),
    Column("code_hash", String(128), nullable=False),
    Column("created", Float, nullable=False),
    Column("expires", Float, nullable=False),
    Column("tries", Integer, nullable=False, default=0),
)
# Emails and phone numbers that have had the free month, as one-way hashes (not kept as text after deletion).
trials_used = Table(
    "trials_used", meta,
    Column("email_hash", String(64), primary_key=True),
    Column("first", Float, nullable=False),
)


class AccountError(Exception):
    """A request the driver can fix; status = the HTTP status to answer with."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


# ---- passwords ----------------------------------------------------------------------------
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${h.hex()}"


def check_password(pw, stored):
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
        return hmac.compare_digest(got.hex(), h)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(8))   # unknown email: same work as a real check, same answer time


# ---- input checks -------------------------------------------------------------------------
def clean_email(email):
    e = (email or "").strip().lower()
    if len(e) > 254 or not _EMAIL.match(e):
        raise AccountError(422, "Enter a valid email address.")
    return e


def trial_key(email):
    """One-way hash of a cleaned email (or +1 phone number), for remembering that it has had the free month. Fixed (not APP_SECRET),
    so it stays the same when the secret changes."""
    return hashlib.sha256(("permit-route-trial:" + email).encode()).hexdigest()


def clean_phone(phone):
    """A US / Canadian phone number as +1XXXXXXXXXX.  Spaces, dashes, dots, brackets and a leading +1 / 1
    are fine.  Other countries are refused (the code is sent by text, and texts abroad cost much more)."""
    digits = re.sub(r"[\s\-.()]", "", phone or "")
    if digits.startswith("+"):
        digits = digits[1:]
        if not digits.startswith("1"):
            raise AccountError(422, "Only US and Canadian phone numbers can be used.")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    # North American numbers: area code and exchange do not start with 0 or 1
    if not re.fullmatch(r"[2-9]\d{2}[2-9]\d{6}", digits):
        raise AccountError(422, "Enter a valid US or Canadian phone number, e.g. (555) 234-5678.")
    return "+1" + digits


def check_new_password(pw):
    if len(pw or "") < MIN_PASSWORD:
        raise AccountError(422, f"The password must be at least {MIN_PASSWORD} characters.")
    if len(pw) > 200:
        raise AccountError(422, "The password is too long (200 characters at most).")


_LIMITS = {"name": 100, "company": 100, "phone": 40}


def clean_profile(fields):
    out = {}
    for k, v in fields.items():
        if k not in _LIMITS or v is None:
            continue
        v = " ".join(str(v).split())   # no line breaks or doubled spaces
        if len(v) > _LIMITS[k]:
            raise AccountError(422, f"The {k} is too long ({_LIMITS[k]} characters at most).")
        out[k] = v
    return out


def _db_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        folder = os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
        return "sqlite:///" + os.path.join(folder, "accounts.db")
    # hosts hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver named
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


class Accounts:
    def __init__(self, url=None, secret=None):
        url = url or _db_url()
        kw = {}
        if url.startswith("sqlite"):
            kw["connect_args"] = {"check_same_thread": False}   # FastAPI answers from several threads
            if url in ("sqlite://", "sqlite:///:memory:"):
                kw["poolclass"] = StaticPool                   # tests: one shared in-memory database
        else:
            kw["pool_pre_ping"] = True                         # hosted databases drop idle connections
        self.engine = create_engine(url, **kw)
        # Older databases have signup_codes keyed by phone (SMS codes).  It holds only short-lived
        # codes, so a table without the email column is dropped and made again below.
        if "signup_codes" in inspect(self.engine).get_table_names():
            cols = {col["name"] for col in inspect(self.engine).get_columns("signup_codes")}
            if "email" not in cols:
                signup_codes.drop(self.engine)
                _log.warning("signup_codes had the old layout (by phone); it was made again by email.")
        meta.create_all(self.engine)
        have = {col["name"] for col in inspect(self.engine).get_columns("users")}
        with self.engine.begin() as c:
            for name, sql_type in _NEW_USER_COLUMNS.items():
                if name not in have:
                    c.execute(text(f"ALTER TABLE users ADD COLUMN {name} {sql_type}"))
                    _log.warning("users: added the column %s.", name)
        if secret is None:
            secret = os.environ.get("APP_SECRET")
            if not secret:
                _log.warning("APP_SECRET is not set: logins end whenever the server restarts.")
                secret = secrets.token_hex(32)
        self._secret = secret.encode()

    # ---- tokens -----------------------------------------------------------------------
    def _sign(self, msg):
        return hmac.new(self._secret, msg.encode(), hashlib.sha256).hexdigest()

    def make_token(self, user):
        msg = f"{user['id']}.{user['token_ver']}.{int(time.time() + TOKEN_DAYS * DAY)}"
        return f"{msg}.{self._sign(msg)}"

    def user_from_token(self, token):
        """The account a token belongs to, or None (bad, expired, or ended by a password change)."""
        try:
            uid, ver, exp, sig = (token or "").split(".")
            if not hmac.compare_digest(sig, self._sign(f"{uid}.{ver}.{exp}")) or int(exp) < time.time():
                return None
            user = self.get(int(uid))
        except ValueError:
            return None
        return user if user and user["token_ver"] == int(ver) else None

    # ---- reading -------------------------------------------------------------------------
    def get(self, uid):
        with self.engine.connect() as c:
            row = c.execute(select(users).where(users.c.id == uid)).mappings().first()
        return dict(row) if row else None

    def _by_email(self, email):
        with self.engine.connect() as c:
            row = c.execute(select(users).where(users.c.email == email)).mappings().first()
        return dict(row) if row else None

    @staticmethod
    def has_access(user, now=None):
        return user["access_until"] > (now or time.time())

    @staticmethod
    def public(user, now=None):
        """What the app gets to see about an account."""
        now = now or time.time()
        left = user["access_until"] - now
        return {
            "id": user["id"], "email": user["email"], "name": user["name"], "company": user["company"],
            "phone": user["phone"], "created": user["created"],
            "access": {
                "active": left > 0,
                "plan": user["plan"],
                "until": user["access_until"],
                "days_left": max(0, int(-(-left // DAY))),   # whole days, rounded up
                "subscribed": bool(user.get("stripe_sub")),  # a Stripe subscription is running
                "renews": bool(user.get("stripe_sub")) and user.get("sub_renews") != 0,
            },
        }

    # ---- sign-up and login ---------------------------------------------------------------
    def _check_signup(self, email, password, phone, profile):
        """The cleaned (email, phone, profile fields), or AccountError for anything the driver must fix."""
        email = clean_email(email)
        check_new_password(password)
        fields = clean_profile({k: v for k, v in profile.items() if k != "phone"})
        phone = clean_phone(phone)
        if self._by_email(email):
            raise AccountError(409, "An account with this email already exists. Log in instead.")
        return email, phone, fields

    def _signup_code_hash(self, phone, email, code):
        return self._sign(f"signup.{phone}.{email}.{code}")   # the code works only for this phone + email

    def start_signup(self, email, password, phone, **profile):
        """Step 1: checks the sign-up details and makes a 6-digit code to email to the driver:
        (email, code), email cleaned.  No account is made yet."""
        email, phone, _ = self._check_signup(email, password, phone, profile)
        now = time.time()
        code = f"{secrets.randbelow(10 ** 6):06d}"
        with self.engine.begin() as c:
            old = c.execute(select(signup_codes).where(signup_codes.c.email == email)).mappings().first()
            if old and now - old["created"] < SIGNUP_RESEND_SECONDS:
                wait = int(SIGNUP_RESEND_SECONDS - (now - old["created"])) + 1
                raise AccountError(429, f"A code was just sent to this email. Wait {wait} seconds to ask for a new one.")
            c.execute(delete(signup_codes).where(signup_codes.c.email == email))
            c.execute(insert(signup_codes).values(email=email, code_hash=self._signup_code_hash(phone, email, code),
                                                  created=now, expires=now + SIGNUP_CODE_MINUTES * 60, tries=0))
        return email, code

    def drop_signup_code(self, email):
        """The email with the code could not be sent: forget the code, so a new one can be asked for now."""
        with self.engine.begin() as c:
            c.execute(delete(signup_codes).where(signup_codes.c.email == clean_email(email)))

    def signup(self, email, password, phone, code, verify=True, **profile):
        """Step 2: the code from the email; makes the account.  The free month is given only when
        neither the email nor the phone number has had one before.
        verify=False skips the code check (email confirmation turned off, see SIGNUP_EMAIL_CODE in app.py)."""
        email, phone, fields = self._check_signup(email, password, phone, profile)
        bad = AccountError(400, "The code is wrong or has expired. Ask for a new code.")
        code = "".join((code or "").split())
        now = time.time()
        wrong = False
        try:
            with self.engine.begin() as c:
                row = c.execute(select(signup_codes).where(signup_codes.c.email == email)).mappings().first()
                if verify and (not row or row["expires"] < now or row["tries"] >= SIGNUP_TRIES):
                    raise bad
                if verify and not hmac.compare_digest(row["code_hash"], self._signup_code_hash(phone, email, code)):
                    # count the wrong try; raising here would roll the count back
                    c.execute(update(signup_codes).where(signup_codes.c.email == email)
                              .values(tries=signup_codes.c.tries + 1))
                    wrong = True
                else:
                    had = self._had_trial(c, email) or self._had_trial(c, phone)
                    user = {"email": email, "pw_hash": hash_password(password), "name": "", "company": "",
                            **fields, "phone": phone, "created": now, "plan": "trial",
                            "access_until": now if had else now + TRIAL_DAYS * DAY, "token_ver": 0}
                    uid = c.execute(insert(users).values(**user)).inserted_primary_key[0]
                    self._mark_trial(c, email, now)
                    self._mark_trial(c, phone, now)
                    c.execute(delete(signup_codes).where(signup_codes.c.email == email))
        except IntegrityError:   # the same email signed up a moment ago
            raise AccountError(409, "An account with this email already exists. Log in instead.") from None
        if wrong:
            raise bad
        return self.get(uid)

    @staticmethod
    def _had_trial(c, email_or_phone):
        return c.execute(select(trials_used.c.email_hash)
                         .where(trials_used.c.email_hash == trial_key(email_or_phone))).first() is not None

    def _mark_trial(self, c, email_or_phone, now):
        if not self._had_trial(c, email_or_phone):
            c.execute(insert(trials_used).values(email_hash=trial_key(email_or_phone), first=now))

    def login(self, email, password):
        try:
            email = clean_email(email)
        except AccountError:
            email = ""
        user = self._by_email(email) if email else None
        ok = check_password(password or "", user["pw_hash"] if user else _DUMMY_HASH)
        if not (user and ok):
            raise AccountError(401, "Wrong email or password.")
        return user

    # ---- changing an account -------------------------------------------------------------
    def update_profile(self, uid, **profile):
        fields = clean_profile(profile)
        if fields:
            with self.engine.begin() as c:
                c.execute(update(users).where(users.c.id == uid).values(**fields))
        return self.get(uid)

    def _set_password(self, c, uid, new_password):
        c.execute(update(users).where(users.c.id == uid)
                  .values(pw_hash=hash_password(new_password), token_ver=users.c.token_ver + 1))
        c.execute(delete(reset_codes).where(reset_codes.c.user_id == uid))

    def change_password(self, uid, current, new):
        user = self.get(uid)
        if not user or not check_password(current or "", user["pw_hash"]):
            raise AccountError(403, "The current password is wrong.")
        check_new_password(new)
        with self.engine.begin() as c:
            self._set_password(c, uid, new)
        return self.get(uid)

    def delete(self, uid, password, before=None):
        """before(user): called after the password check, before anything is deleted (stops the
        subscription); an exception from it keeps the account."""
        user = self.get(uid)
        if not user or not check_password(password or "", user["pw_hash"]):
            raise AccountError(403, "The password is wrong.")
        if before:
            before(user)
        with self.engine.begin() as c:
            self._mark_trial(c, user["email"], user["created"])   # also accounts made before trials_used existed
            c.execute(delete(reset_codes).where(reset_codes.c.user_id == uid))
            c.execute(delete(users).where(users.c.id == uid))

    def set_access(self, uid, plan, until):
        """For payments (billing.py) and for support: give an account access until a time."""
        with self.engine.begin() as c:
            c.execute(update(users).where(users.c.id == uid).values(plan=plan, access_until=until))
        return self.get(uid)

    _BILLING = ("stripe_customer", "stripe_sub", "sub_renews")

    def set_billing(self, uid, **fields):
        """The account's Stripe customer / subscription (billing.py)."""
        fields = {k: v for k, v in fields.items() if k in self._BILLING}
        if fields:
            with self.engine.begin() as c:
                c.execute(update(users).where(users.c.id == uid).values(**fields))
        return self.get(uid)

    def by_stripe_customer(self, customer):
        if not customer:
            return None
        with self.engine.connect() as c:
            row = c.execute(select(users).where(users.c.stripe_customer == customer)).mappings().first()
        return dict(row) if row else None

    # ---- forgotten password -----------------------------------------------------------
    def _code_hash(self, uid, code):
        return self._sign(f"reset.{uid}.{code}")

    def start_reset(self, email):
        """A new 6-digit code for this email's account: (user, code).  None when there is no such
        account, or a code was sent less than a minute ago (the caller answers the same either way)."""
        try:
            user = self._by_email(clean_email(email))
        except AccountError:
            return None
        if not user:
            return None
        now = time.time()
        with self.engine.begin() as c:
            old = c.execute(select(reset_codes).where(reset_codes.c.user_id == user["id"])).mappings().first()
            if old and now - old["created"] < RESET_RESEND_SECONDS:
                return None
            code = f"{secrets.randbelow(10 ** 6):06d}"
            c.execute(delete(reset_codes).where(reset_codes.c.user_id == user["id"]))
            c.execute(insert(reset_codes).values(user_id=user["id"], code_hash=self._code_hash(user["id"], code),
                                                 created=now, expires=now + RESET_MINUTES * 60, tries=0))
        return user, code

    def finish_reset(self, email, code, new_password):
        bad = AccountError(400, "The code is wrong or has expired. Ask for a new code.")
        try:
            user = self._by_email(clean_email(email))
        except AccountError:
            raise bad from None
        if not user:
            raise bad
        check_new_password(new_password)
        code = "".join((code or "").split())
        wrong = False
        with self.engine.begin() as c:
            row = c.execute(select(reset_codes).where(reset_codes.c.user_id == user["id"])).mappings().first()
            if not row or row["expires"] < time.time() or row["tries"] >= RESET_TRIES:
                raise bad
            if hmac.compare_digest(row["code_hash"], self._code_hash(user["id"], code)):
                self._set_password(c, user["id"], new_password)
            else:   # count the wrong try; raising here would roll the count back
                c.execute(update(reset_codes).where(reset_codes.c.user_id == user["id"])
                          .values(tries=reset_codes.c.tries + 1))
                wrong = True
        if wrong:
            raise bad
        return self.get(user["id"])

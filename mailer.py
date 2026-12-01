"""Sends the app's emails (sign-up and password reset codes).

Settings (environment variables), from any email provider that offers SMTP
(e.g. Brevo, Mailgun, SendGrid, Amazon SES, Google Workspace):
  SMTP_HOST       e.g. smtp-relay.brevo.com
  SMTP_PORT       587 (STARTTLS, the default) or 465 (SSL)
  SMTP_USER, SMTP_PASSWORD
  MAIL_FROM       the sender, e.g. "Permit Route <no-reply@yourcompany.com>"

Without SMTP_HOST (on your PC) nothing is sent: the email is written to the server's log instead,
so the code can be read there while testing.
"""
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

_log = logging.getLogger("uvicorn.error")


class MailError(Exception):
    pass


def send(to, subject, text):
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        _log.warning("SMTP_HOST is not set, so this email was NOT sent:\nTo: %s\nSubject: %s\n\n%s", to, subject, text)
        return
    port = int(os.environ.get("SMTP_PORT") or 587)
    sender = os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER", "")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg.set_content(text)
    user, password = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD")
    try:
        ctx = ssl.create_default_context()
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.starttls(context=ctx)
        with server:
            if user:
                server.login(user, password or "")
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        _log.error("email to %s failed: %s", to, e)
        raise MailError(str(e)) from e


def signup_code_email(code, minutes):
    return ("Your Permit Route sign-up code",
            f"Your Permit Route sign-up code is: {code}\n\n"
            f"Enter it in the Permit Route app within {minutes} minutes to create your account.\n\n"
            "If you did not sign up for Permit Route, you can ignore this email.")


def reset_code_email(code, minutes):
    return ("Your Permit Route password reset code",
            f"Your password reset code is: {code}\n\n"
            f"Enter it in the Permit Route app within {minutes} minutes to choose a new password.\n\n"
            "If you did not ask to reset your password, you can ignore this email. Your password has not changed.")

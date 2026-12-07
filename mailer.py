"""Sends the app's emails (sign-up and password reset codes).

Two ways to send, chosen by the settings (environment variables):

1. Amazon SES (recommended), through the SES API:
     SES_REGION             the AWS region the SES account is in, e.g. us-east-1
     AWS_ACCESS_KEY_ID      an IAM user's key that may call ses:SendEmail
     AWS_SECRET_ACCESS_KEY  (on an AWS host with an IAM role these two can be left out)
     MAIL_FROM              the sender, e.g. "Permit Route <no-reply@yourcompany.com>";
                            its domain (or the address itself) must be verified in SES
     SES_CONFIGURATION_SET  optional: an SES configuration set, e.g. to record bounces

2. Any other provider's SMTP login (Brevo, Mailgun, Google Workspace, SES's SMTP too):
     SMTP_HOST, SMTP_PORT (587 STARTTLS, the default, or 465 SSL), SMTP_USER, SMTP_PASSWORD, MAIL_FROM

With neither SES_REGION nor SMTP_HOST set (on your PC) nothing is sent: the email is written to
the server's log instead, so the code can be read there while testing.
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
    if os.environ.get("SES_REGION", "").strip():
        return _send_ses(to, subject, text)
    if os.environ.get("SMTP_HOST", "").strip():
        return _send_smtp(to, subject, text)
    _log.warning("Neither SES_REGION nor SMTP_HOST is set, so this email was NOT sent:\n"
                 "To: %s\nSubject: %s\n\n%s", to, subject, text)


# ---- Amazon SES -------------------------------------------------------------------------
_ses = None


def _ses_client():
    """One SES client for the whole server (it is thread-safe and reuses its connections)."""
    global _ses
    if _ses is None:
        import boto3
        from botocore.config import Config
        _ses = boto3.client("sesv2", region_name=os.environ["SES_REGION"].strip(),
                            config=Config(connect_timeout=10, read_timeout=20,
                                          retries={"max_attempts": 3, "mode": "standard"}))
    return _ses


def _send_ses(to, subject, text):
    sender = os.environ.get("MAIL_FROM", "").strip()
    if not sender:
        _log.error("SES_REGION is set but MAIL_FROM is not: no sender address for SES")
        raise MailError("MAIL_FROM is not set")
    request = {
        "FromEmailAddress": sender,
        "Destination": {"ToAddresses": [to]},
        "Content": {"Simple": {
            "Subject": {"Data": subject, "Charset": "UTF-8"},
            "Body": {"Text": {"Data": text, "Charset": "UTF-8"}},
        }},
    }
    config_set = os.environ.get("SES_CONFIGURATION_SET", "").strip()
    if config_set:
        request["ConfigurationSetName"] = config_set
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        _ses_client().send_email(**request)
    except ClientError as e:
        err = e.response.get("Error", {})
        code, message = err.get("Code", "?"), err.get("Message", str(e))
        # MessageRejected "Email address is not verified" while the SES account is still in the
        # sandbox: either verify the address in SES or ask AWS for production access.
        _log.error("SES email to %s failed: %s: %s", to, code, message)
        raise MailError(f"{code}: {message}") from e
    except BotoCoreError as e:   # no credentials, network trouble, timeouts
        _log.error("SES email to %s failed: %s", to, e)
        raise MailError(str(e)) from e


# ---- SMTP -------------------------------------------------------------------------------
def _send_smtp(to, subject, text):
    host = os.environ["SMTP_HOST"].strip()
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


# ---- the emails -------------------------------------------------------------------------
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

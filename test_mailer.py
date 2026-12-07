"""Tests for mailer.py's Amazon SES sending, with a stand-in SES client (no network, no AWS account).
Run:  venv\\Scripts\\python test_mailer.py"""
import os
import sys

from botocore.exceptions import ClientError, NoCredentialsError

import mailer

ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("PASS" if cond else "FAIL", name, extra)


class FakeSES:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def send_email(self, **kw):
        if self.error:
            raise self.error
        self.sent.append(kw)
        return {"MessageId": "test"}


for k in ("SES_REGION", "SMTP_HOST", "MAIL_FROM", "SES_CONFIGURATION_SET"):
    os.environ.pop(k, None)

# nothing set: logged, not sent, no error
fake = FakeSES()
mailer._ses = fake
mailer.send("driver@example.com", "s", "t")
check("no settings: nothing sent", fake.sent == [])

# SES
os.environ["SES_REGION"] = "us-east-1"
os.environ["MAIL_FROM"] = "Permit Route <no-reply@example.com>"
subject, text = mailer.signup_code_email("123456", 15)
mailer.send("driver@example.com", subject, text)
m = fake.sent[-1] if fake.sent else {}
check("SES: sent once", len(fake.sent) == 1)
check("SES: sender and recipient", m.get("FromEmailAddress") == "Permit Route <no-reply@example.com>"
      and m.get("Destination") == {"ToAddresses": ["driver@example.com"]}, m)
check("SES: subject and code in the body", m["Content"]["Simple"]["Subject"]["Data"] == subject
      and "123456" in m["Content"]["Simple"]["Body"]["Text"]["Data"])
check("SES: no configuration set unless asked", "ConfigurationSetName" not in m)

os.environ["SES_CONFIGURATION_SET"] = "permit-route"
mailer.send("driver@example.com", subject, text)
check("SES: configuration set passed", fake.sent[-1].get("ConfigurationSetName") == "permit-route")
del os.environ["SES_CONFIGURATION_SET"]

# SES wins over SMTP when both are set
os.environ["SMTP_HOST"] = "smtp.invalid"
mailer.send("driver@example.com", subject, text)
check("SES used even with SMTP_HOST set", len(fake.sent) == 3)
del os.environ["SMTP_HOST"]

# errors become MailError (so the app answers "could not send the email" instead of crashing)
rejected = ClientError({"Error": {"Code": "MessageRejected",
                                  "Message": "Email address is not verified."}}, "SendEmail")
for name, err in (("SES rejection", rejected), ("missing AWS keys", NoCredentialsError())):
    mailer._ses = FakeSES(err)
    try:
        mailer.send("driver@example.com", subject, text)
        check(f"{name}: MailError", False)
    except mailer.MailError as e:
        check(f"{name}: MailError", True, str(e))

del os.environ["MAIL_FROM"]
mailer._ses = FakeSES()
try:
    mailer.send("driver@example.com", subject, text)
    check("SES without MAIL_FROM: MailError", False)
except mailer.MailError:
    check("SES without MAIL_FROM: MailError", mailer._ses.sent == [])

print("\nALL PASS" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)

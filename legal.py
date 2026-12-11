"""Terms of Service and Privacy Policy pages, served at /terms and /privacy.

Stripe's customer portal, the App Store and Google Play all need a public link to both.
The business details come from settings, so they can be filled in without changing code:
  LEGAL_NAME     who runs the service (person or company), e.g. "Acme Trucking Tools LLC";
                 unset = the app name (APP_NAME below)
  CONTACT_EMAIL  where drivers write with questions, privacy requests and refund questions
  LEGAL_STATE    the US state whose law applies to the terms, e.g. "Texas"

Keep these texts in step with what the app really does: when it starts collecting something new
or sends data to a new service, update the Privacy Policy and its date.
"""
import html
import os

APP_NAME = "Wideload"
UPDATED = "December 11, 2026"


def _details():
    name = os.environ.get("LEGAL_NAME", "").strip() or APP_NAME
    email = os.environ.get("CONTACT_EMAIL", "").strip()
    state = os.environ.get("LEGAL_STATE", "").strip()
    return name, email, state


def _contact(email):
    if email:
        e = html.escape(email)
        return f'<a href="mailto:{e}">{e}</a>'
    return "the contact address in the app"


def _page(title, body):
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - {APP_NAME}</title>
<style>
 body{{font-family:-apple-system,system-ui,Segoe UI,Roboto,sans-serif;margin:0;background:#f6f7f9;color:#14181f}}
 main{{max-width:720px;margin:0 auto;padding:32px 20px 64px;line-height:1.6;font-size:16px}}
 h1{{font-size:28px;margin:0 0 4px}} h2{{font-size:19px;margin:32px 0 8px}}
 .date{{color:#5b6472;margin:0 0 24px}} li{{margin:4px 0}} a{{color:#2563eb}}
 nav{{margin-top:40px;padding-top:16px;border-top:1px solid #dde1e7;font-size:14px}}
</style></head>
<body><main>{body}
<nav><a href="/terms">Terms of Service</a> &middot; <a href="/privacy">Privacy Policy</a></nav>
</main></body></html>"""


def terms_html():
    name, email, state = _details()
    who = html.escape(name)
    law = (f"the laws of the State of {html.escape(state)}, United States"
           if state else "the laws of the United States and the state where the operator is based")
    body = f"""
<h1>Terms of Service</h1>
<p class="date">Last updated: {UPDATED}</p>

<p>These terms are an agreement between you and {who} ("we", "us"), which runs the {APP_NAME}
app and website (the "Service"). By creating an account or using the Service you agree to them.
If you do not agree, do not use the Service.</p>

<h2>1. What the Service does</h2>
<p>{APP_NAME} reads oversize/overweight permits that you upload and draws the permitted route on
a map, with alerts while you drive. It is a planning and navigation <strong>aid</strong>.</p>

<h2>2. You remain responsible for your trip</h2>
<ul>
<li>Your permit, posted road signs, traffic laws, police and escort instructions always come first.
If the map differs from your permit, <strong>follow the permit</strong>.</li>
<li>Reading permits and building routes is automatic and can be wrong or incomplete: road names may
be misread, map data may be outdated, and restrictions such as height, weight, bridges, curfews
and construction may not be shown. Check the route against your permit before you drive.</li>
<li>Do not handle the app while driving. Set it up before you start or when safely stopped.</li>
<li>We are not responsible for fines, permit violations, delays, damage or other losses that come
from relying on the Service instead of your permit and the law.</li>
</ul>

<h2>3. Who may use it</h2>
<p>The Service is for drivers and companies in the United States. You must be at least 18 and able
to make a binding agreement. Keep your login private. You are responsible for what happens under
your account, and you must give true account details.</p>

<h2>4. Free month and subscriptions</h2>
<ul>
<li>New accounts get one free month. The free month is given once per person, email address and
phone number.</li>
<li>After that, the Service needs a paid subscription: monthly or yearly, at the price shown in the
app before you pay. Payments are handled by our payment processor, Stripe. We do not see or store
your full card number.</li>
<li>If you subscribe during your free month, you are not charged until the free days end.</li>
<li><strong>Subscriptions renew automatically</strong> at the end of each period and are charged to
your saved payment method until you cancel.</li>
<li>You can cancel any time under Payment &rarr; Manage subscription. Cancelling stops future
renewals. The Service keeps working until the end of the period you already paid for.</li>
<li>Payments are not refunded for unused parts of a period, except where the law requires it or
where we agree to it. For billing questions contact {_contact(email)}.</li>
<li>If a payment fails, we may pause the Service after a short grace period until it is paid.</li>
<li>We may change prices. A new price applies only from your next renewal, and we will tell you in
advance so you can cancel first.</li>
</ul>

<h2>5. Acceptable use</h2>
<p>Do not misuse the Service: no attempts to break or overload it, to get around payments or the free
month limits, to access other people's accounts, or to copy or resell the Service. Upload only
permits and files you have the right to use.</p>

<h2>6. Your content</h2>
<p>Permits and information you upload remain yours. You let us process them only to provide the
Service to you, as described in the <a href="/privacy">Privacy Policy</a>.</p>

<h2>7. Maps and third-party data</h2>
<p>Maps and road data come from OpenStreetMap contributors and other map providers. They are provided
as they are and may contain errors.</p>

<h2>8. Ending your account</h2>
<p>You can delete your account any time in the app (Settings &rarr; Delete account). This also
cancels your subscription. We may suspend or close accounts that break these terms.</p>

<h2>9. No warranty</h2>
<p>The Service is provided "as is" and "as available". To the extent the law allows, we make no
warranties of any kind, including that the Service will be accurate, uninterrupted or error-free,
or fit for a particular purpose.</p>

<h2>10. Limit of liability</h2>
<p>To the extent the law allows, we are not liable for indirect, incidental, special or consequential
damages, or for lost profits, fines or penalties. Our total liability for any claim about the
Service is limited to the amount you paid us in the 12 months before the claim.</p>

<h2>11. Changes to these terms</h2>
<p>We may update these terms. If a change is important, we will tell you in the app or by email
before it takes effect. If you keep using the Service after that, you accept the new terms.</p>

<h2>12. Law</h2>
<p>These terms are governed by {law}, without regard to conflict-of-law rules.</p>

<h2>13. Apple App Store</h2>
<p>If you got the app from Apple's App Store: these terms are between you and us, not Apple. Apple
has no duty to provide support or maintenance for the app and is not responsible for claims about
it. Apple and its subsidiaries may enforce these terms as third-party beneficiaries.</p>

<h2>14. Contact</h2>
<p>{who} &middot; {_contact(email)}</p>
"""
    return _page("Terms of Service", body)


def privacy_html():
    name, email, _ = _details()
    who = html.escape(name)
    body = f"""
<h1>Privacy Policy</h1>
<p class="date">Last updated: {UPDATED}</p>

<p>This policy explains what information {APP_NAME}, run by {who} ("we", "us"), collects, why, and
the choices you have. We do not sell your personal information, and we do not use it for
advertising.</p>

<h2>1. What we collect</h2>
<ul>
<li><strong>Account details:</strong> your email address, name, and if you give them, company name
and phone number. Your password is stored only as a secure one-way hash.</li>
<li><strong>Permits you upload:</strong> the PDF files and the route information read from them
(roads, turns, origin and destination).</li>
<li><strong>Subscription details:</strong> your plan, its dates and status, and the customer and
subscription numbers Stripe gives us. Card details are entered on Stripe's page and go
directly to Stripe. We never receive your full card number.</li>
<li><strong>Technical data:</strong> like any website, our server receives your IP address and
basic request information, and keeps short-term logs to run and protect the Service.</li>
</ul>

<h2>2. Location</h2>
<p>If you allow it, the app uses your phone's location to show where you are on the route and to warn
you when you leave it. This includes in the background, if you turn that on. <strong>Your location
is used on your device and is not sent to our server.</strong> To show the map, the app downloads
map images for the area on screen from our map provider (OpenFreeMap), which can tell from these
requests which area you are viewing. You can turn off location access at any time in your phone's
settings.</p>

<h2>3. How we use information</h2>
<ul>
<li>to create and run your account, and to log you in</li>
<li>to read your permits and build your route</li>
<li>to give your free month once per person, and to handle subscriptions and payments</li>
<li>to send account emails, such as sign-up and password reset codes (no marketing emails)</li>
<li>to fix problems, prevent abuse and keep the Service secure</li>
<li>to follow the law</li>
</ul>

<h2>4. Who we share it with</h2>
<p>We share information only with services that help us run {APP_NAME}, and only for that purpose:</p>
<ul>
<li><strong>Stripe</strong>: payments and subscriptions
(<a href="https://stripe.com/privacy">stripe.com/privacy</a>)</li>
<li><strong>Render</strong>: hosts our server and database</li>
<li><strong>Our email provider</strong>: delivers account emails</li>
<li><strong>Map and address services</strong> (OpenStreetMap-based services such as Nominatim and
Overpass): receive place names and road names from your permit to find them on the map. They do
not receive your name or email.</li>
<li><strong>AI text processing</strong>: if our built-in reader cannot read an unusual permit layout,
the permit's text may be sent to an AI provider (Anthropic) to read it. It is used only to give the
result back to us.</li>
</ul>
<p>We may also share information if the law requires it, to protect people's safety or our rights,
or as part of a sale or merger of the business, in which case this policy continues to apply.</p>

<h2>5. How long we keep it</h2>
<ul>
<li>Account details are kept while your account exists. When you delete your account, its details
are deleted from our database.</li>
<li>After deletion we keep a one-way hash of your email address and phone number, only to make sure
the free month is given once per person. It cannot be turned back into your email or number.</li>
<li>Permits are processed to build your route. We do not keep a library of your permit files. Data
from a route that failed may be kept briefly to fix the problem.</li>
<li>Stripe keeps payment records as required for tax and accounting.</li>
</ul>

<h2>6. Your choices and rights</h2>
<ul>
<li>See and change your details in the app under Profile.</li>
<li>Delete your account and its data in the app: Settings &rarr; Delete account.</li>
<li>Ask us for a copy of your information, or to correct or delete it: contact {_contact(email)}.
We answer within 30 days.</li>
<li>Depending on your state (for example, California), you may have more rights under its privacy
law. We will honor them, and we will not treat you differently for using them.</li>
</ul>

<h2>7. Security</h2>
<p>We use encrypted connections (HTTPS), hashed passwords and limited access to protect your
information. No system is perfectly secure, so please use a strong password that you do not use
anywhere else.</p>

<h2>8. Children</h2>
<p>{APP_NAME} is for professional drivers and is not meant for anyone under 18. We do not knowingly
collect information from children.</p>

<h2>9. Changes</h2>
<p>If we change this policy, we will update the date above, and for important changes we will tell
you in the app or by email.</p>

<h2>10. Contact</h2>
<p>{who} &middot; {_contact(email)}</p>
"""
    return _page("Privacy Policy", body)

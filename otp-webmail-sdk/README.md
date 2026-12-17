# OTP Webmail SDK

A small Python SDK for sending a one-time code to a user's registered email address and verifying it. The core has no web-framework dependency; an optional Flask adapter is included. The host application remains responsible for user lookup, authorization, session creation, and rate limiting.

## Implementation Plan

1. Resolve a trusted identity (such as a username or student ID) to the email address already on file. Do not accept an arbitrary recipient from an unauthenticated browser request.
2. Create one shared `OTPService` with a strong server-side secret and a persistent, shared challenge store for production.
3. Configure SMTP credentials through environment variables or a secrets manager. Never send credentials or OTP codes to the browser or log them.
4. Expose request and verify endpoints. On successful verification, let the host application create its own authenticated session/token.
5. Add IP/account request throttling, generic responses that do not reveal whether an account exists, monitoring, and tests for delivery and the application's session flow.
6. Deploy with HTTPS and verify that the store is shared across all app workers and instances.

## Files

- `otp_webmail_sdk/core.py`: framework-neutral OTP generation, HMAC digesting, expiry, attempt limits, and one-time consumption.
- `otp_webmail_sdk/smtp.py`: SMTP delivery over STARTTLS or implicit TLS.
- `otp_webmail_sdk/flask_adapter.py`: optional `/request` and `/verify` Flask endpoints.
- `tests/test_core.py`: focused behavioral tests.

## Install

From this directory:

```powershell
python -m pip install .[flask]
```

For tests, install `.[test]` as well. In another project, either publish this package to your private package index or copy this directory and install it with `python -m pip install .`.

## Configure

Set SMTP configuration in the host application's environment. Generate a secret once and keep it stable across deployments:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Example environment variable names:

```text
OTP_SECRET=<generated secret>
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USERNAME=...
SMTP_PASSWORD=...
SMTP_FROM=Your App <no-reply@example.com>
```

Do not commit `.env` files or credentials. For port 465, configure `use_ssl=True`; for port 587, use STARTTLS (the default).

## Flask Integration

```python
import os

from flask import Flask
from otp_webmail_sdk import InMemoryChallengeStore, OTPService, SMTPEmailSender
from otp_webmail_sdk.flask_adapter import create_otp_blueprint

app = Flask(__name__)
sender = SMTPEmailSender(
    host=os.environ["SMTP_HOST"],
    port=int(os.environ.get("SMTP_PORT", "587")),
    username=os.environ["SMTP_USERNAME"],
    password=os.environ["SMTP_PASSWORD"],
    from_address=os.environ["SMTP_FROM"],
)
otp_service = OTPService(
    sender=sender,
    store=InMemoryChallengeStore(),
    secret=os.environ["OTP_SECRET"],
    ttl_seconds=600,
    max_attempts=5,
)

def resolve_email(identity: str) -> str:
    # Replace with your database lookup; reject unknown identities.
    return user_repository.email_for(identity)

app.register_blueprint(create_otp_blueprint(otp_service, resolve_email))
```

The adapter exposes:

```http
POST /auth/otp/request
Content-Type: application/json

{"identity":"user-123"}
```

It returns `202` with `challenge_id` and `expires_in`. Verify using:

```http
POST /auth/otp/verify
Content-Type: application/json

{"challenge_id":"...","code":"012345"}
```

A successful response confirms only that the email challenge was verified. The host application must then establish its own login/session and authorize protected routes.

## Production Storage

`InMemoryChallengeStore` is thread-safe within one process, but challenges disappear on restart and are not shared between workers or instances. For production, implement the `ChallengeStore` protocol in `core.py` using Redis or a database with atomic attempt increments and atomic consume/delete semantics. The shared store must expire old entries. Configure request throttling separately (for example, by IP and account); per-challenge attempt limits do not stop repeated challenge creation.

The SDK stores only a keyed HMAC digest of each OTP, compares codes in constant time, ties challenges to a purpose, and consumes a successful challenge exactly once. It does not provide account lookup, CAPTCHA, abuse throttling, authenticated sessions, or email ownership policy.

## Tests

```powershell
python -m pip install .[test]
python -m pytest
```
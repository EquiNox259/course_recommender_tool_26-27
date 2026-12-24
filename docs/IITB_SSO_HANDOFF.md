# IITB SSO Integration Handoff

A parallel **IITB SSO (OAuth 2.0 Authorization Code)** pipeline is implemented alongside the existing **Webmail OTP** login. Both methods converge on the exact same app token (`_issue_auth_token(student_id)`), so all downstream endpoints (`/api/recommend`, `/api/catalogue/eligibility`, `/api/favourites-info`, onboarding tour, usage logging, and suspension checks) work identically without changes.

> **Current status:** Implemented and **disabled by default** (`SSO_ENABLED=false`). The UI button stays hidden automatically until the backend is configured and enabled.

---

## 1. Auth Flow

```text
Browser                    Backend (Flask)                       IITB SSO (Gymkhana)
   |                              |                                       |
   |-- GET /api/auth/config ----->|                                       |
   |<-- { sso_enabled: true } ----|                                       |
   |                              |                                       |
   |-- GET /api/auth/sso/login -->| (signs CSRF state, optional PKCE)     |
   |<-- 302 Authorize URL --------|-------------------------------------->|
   |                              |                                       |
   |   (User authenticates on IITB SSO)                                   |
   |                              |                                       |
   |-- GET /api/auth/sso/callback?code=...&state=... -------------------->|
   |                              |-- POST SSO_TOKEN_URL (code exchange)->|
   |                              |<-- { access_token } ------------------|
   |                              |-- GET SSO_USERINFO_URL (Bearer) ----->|
   |                              |<-- { roll_number, email, ... } -------|
   |                              | (normalize student_id, check ban list)|
   |                              | (issue signed app token)              |
   |<-- 302 FRONTEND_ORIGIN/#sso_token=<token>&sid=<roll_no> -------------|
   |                              |                                       |
   | (Frontend stores in sessionStorage, clears URL hash, opens profile)  |
```

*Tokens are passed in the URL **fragment** (`#`), never in query parameters (`?`), so they are not written to server access logs or `Referer` headers.*

---

## 2. What the IITB Tech Team Needs to Provide / Register

1. **Register an OAuth 2.0 application** on IITB Gymkhana SSO:
   - **Redirect URI (production):** `https://<backend-host>/api/auth/sso/callback`
   - **Redirect URI (local dev, optional):** `http://127.0.0.1:5000/api/auth/sso/callback`
   - **Scopes:** `basic profile ldap` (or whichever scopes expose roll number and/or email)
   - **Grant type:** Authorization Code (`response_type=code`)
2. **Confirm exact values for:**
   - `SSO_CLIENT_ID`
   - `SSO_CLIENT_SECRET`
   - `SSO_AUTH_URL` (default: `https://gymkhana.iitb.ac.in/profiles/oauth/authorize/`)
   - `SSO_TOKEN_URL` (default: `https://gymkhana.iitb.ac.in/profiles/oauth/token/`)
   - `SSO_USERINFO_URL` (default: `https://gymkhana.iitb.ac.in/profiles/user/api/user/?fields=first_name,last_name,email,roll_number,username`)
   - Whether **PKCE (`S256`)** is required (`SSO_USE_PKCE=true/false`)
   - Exact JSON field name for roll number in the userinfo response (`SSO_ROLL_FIELD`, default `roll_number`)

---

## 3. Environment Variables (`backend/.env` or Cloud Run secrets)

| Variable | Required | Default | Description |
|---|---|---|---|
| `SSO_ENABLED` | Yes (to activate) | `false` | Master switch. When `false`, SSO button is hidden and endpoints redirect with an error. |
| `SSO_CLIENT_ID` | Yes | `""` | OAuth client ID from IITB SSO |
| `SSO_CLIENT_SECRET` | Yes | `""` | OAuth client secret (store in Secret Manager / env, never commit) |
| `SSO_REDIRECT_URI` | Yes | `""` | Exact registered callback URL (`.../api/auth/sso/callback`) |
| `FRONTEND_ORIGIN` | Yes (already used) | `http://127.0.0.1:5000` | Frontend origin where `#sso_token` / `#sso_error` redirects land |
| `SSO_AUTH_URL` | Optional | Gymkhana authorize URL | Authorization endpoint |
| `SSO_TOKEN_URL` | Optional | Gymkhana token URL | Token exchange endpoint |
| `SSO_USERINFO_URL` | Optional | Gymkhana user API URL | Profile endpoint returning roll number / email |
| `SSO_SCOPE` | Optional | `basic profile ldap` | Space-separated OAuth scopes |
| `SSO_ROLL_FIELD` | Optional | `roll_number` | JSON key for roll number (falls back to `username`, then email prefix) |
| `SSO_EMAIL_FIELD` | Optional | `email` | Fallback JSON key for email if roll number is absent |
| `SSO_USE_PKCE` | Optional | `false` | Enable PKCE (`S256`) in authorize + token exchange |
| `SSO_STATE_MAX_AGE` | Optional | `300` | Signed CSRF `state` lifetime in seconds |

---

## 4. Endpoints Implemented

| Method & Path | File | Purpose |
|---|---|---|
| `GET /api/auth/config` | `backend/app.py` | Returns `{"otp_enabled": true, "sso_enabled": <bool>}` |
| `GET /api/auth/sso/login` | `backend/app.py` | Signs CSRF `state` (and PKCE verifier if enabled) and redirects to `SSO_AUTH_URL` |
| `GET /api/auth/sso/callback` | `backend/app.py` | Verifies `state`, exchanges `code`, fetches profile, checks ban list, redirects to `FRONTEND_ORIGIN/#sso_token=...&sid=...` or `#sso_error=...` |

Frontend integration lives in `frontend/index.html`:
- `#sso-block` button (`doSsoLogin()`) — shown only when `sso_enabled === true`.
- `initSso()` — queries `GET /api/auth/config` on boot.
- `handleSsoCallbackHash()` — reads `#sso_token`/`#sso_error`, clears the URL hash via `history.replaceState`, stores `dav_token`/`dav_sid`/`dav_token_ts` in `sessionStorage`, pre-fills batch year, opens `#section-profile`, and triggers `maybeStartTour()`.

---

## 5. Activation & Rollback Checklist

1. Register the OAuth app and set `SSO_CLIENT_ID`, `SSO_CLIENT_SECRET`, `SSO_REDIRECT_URI`, and `FRONTEND_ORIGIN`.
2. Confirm `SSO_AUTH_URL`, `SSO_TOKEN_URL`, `SSO_USERINFO_URL`, `SSO_SCOPE`, and `SSO_ROLL_FIELD` against IITB's live SSO response.
3. Set `SSO_ENABLED=true` and restart/redeploy the backend.
4. Smoke test:
   - `GET /api/auth/config` returns `{"otp_enabled": true, "sso_enabled": true}`.
   - Sign-in card shows **"Sign in with IITB SSO"** below **"Send OTP"**.
   - Completing SSO login lands on the profile card with the correct roll number and batch year pre-filled, and `/courses` + `/favourites` recognize the session.
   - Cancelling SSO login redirects back to `/` and shows an error banner without breaking Webmail OTP.
   - Webmail OTP continues working normally in parallel.
5. **Rollback:** Set `SSO_ENABLED=false` (no code revert required; the button hides immediately and OTP remains unaffected).

# Course Recommender Tool 2026-27

## Run it locally

Needs Python 3.12. Run these from the repository root.

**Windows (PowerShell)**
```powershell
python -m venv venv; .\venv\Scripts\Activate.ps1; pip install -r backend\requirements.txt
@"
SMTP_HOST=localhost
SMTP_PORT=25
SMTP_USER=dev
SMTP_PASS=dev
FLASK_SECRET=change-me-local-only
DEV_BYPASS_OTP=true
"@ | Set-Content backend\.env
cd backend; python app.py
```

**macOS / Linux**
```bash
python3 -m venv venv && source venv/bin/activate && pip install -r backend/requirements.txt
printf 'SMTP_HOST=localhost\nSMTP_PORT=25\nSMTP_USER=dev\nSMTP_PASS=dev\nFLASK_SECRET=change-me-local-only\nDEV_BYPASS_OTP=true\n' > backend/.env
cd backend && python app.py
```

Then open **http://127.0.0.1:5000** (Browse Courses: **/courses**, Favourites: **/favourites**). Flask serves the frontend and the API on the same port.

- If Windows runs low on virtual memory / hits OpenBLAS allocation errors, launch without the duplicate reloader process:
  ```powershell
  $env:OPENBLAS_NUM_THREADS="1"; $env:OMP_NUM_THREADS="1"; flask --app app run --no-reload
  ```
- `DEV_BYPASS_OTP` defaults to `false`; set `DEV_BYPASS_OTP=true` in `backend/.env` for local sign-in without sending OTP emails.
- `backend/.env` is gitignored. Never commit real SMTP or secret values.
- Optional settings for `backend/.env`:
  - `GEMINI_API_KEY`: turns on the Gemini query rewrite and relevance filter. Without it, those steps are skipped and you get the plain ranked results. The recommender itself still works.
  - `GSHEETS_CREDENTIALS_PATH`: the Google Sheets service account file used for feedback/usage/onboarding. Without it, the server logs a warning at startup and falls back to local JSON files.
  - `SEMESTER` (`Autumn`/`Spring`, default `Spring`) and `ACADEMIC_YEAR_START` (default `2026`): pick which data files are loaded.
  - `ALLOW_GUEST=true`: re-enables guest sessions (currently `false` by default and hidden in the UI).
  - `GUEST_SESSION_SEC` (default `14400`): how long a guest session lasts.
- The first start takes a minute while the embedding model and data load.
- After the first time, you only need to activate the venv and run `python app.py` from `backend/`.

---

## Latest updates

- **Standalone Favourites page (`/favourites`):** Replaced the popup modal with a full page modeled after Browse Courses, requiring sign-in, showing live eligibility + mutual slot clashes via `/api/favourites-info`, and linked from the top navbar on all pages.
- **Card favourite stars:** Added a top-right star toggle to every card on `/courses` and `/favourites`, synced with the details sheet.
- **Empty-state shortcuts:** Added **Browse Recommender** next to **Browse Courses** on `/favourites`.
- **Browse Courses improvements:** Removed malformed restriction chips from Course Type, added **Open to** (batch year & department-only) and **Minor** (department dropdown + Pure M-tag / Minor basket electives) filters, and added class size on cards.
- **Merged `origin/main`:** Kept `main`'s hidden guest login defaults, `DEV_BYPASS_OTP=false` default, removed Export CSV button, and Elective Banner / `merge_course_history()` prompt; kept `ONBOARDING_TOUR_VERSION = 2` with the 8th tour tip pointing to Courses.
- **Cleanup:** Removed stale test/scratch scripts (`backend/run_tests.py`, `test_pipeline.py`), cleared `__pycache__` directories, and gitignored `backend/dataset/onboarding_local.json`.

---

## IITB SSO Handoff (parallel to Webmail OTP)

A parallel **IITB SSO (Gymkhana OAuth 2.0 Authorization Code)** pipeline is implemented alongside Webmail OTP and stays **disabled by default** (`SSO_ENABLED=false`). Both login methods issue the exact same signed 24-hour Bearer token (`_issue_auth_token(student_id)`).

- **Full handoff guide for the IITB tech team:** [docs/IITB_SSO_HANDOFF.md](docs/IITB_SSO_HANDOFF.md)
- **Routes:** `GET /api/auth/config`, `GET /api/auth/sso/login`, `GET /api/auth/sso/callback`
- **To enable:** Add these to `backend/.env` (or Cloud Run secrets) and restart the backend:
  ```env
  SSO_ENABLED=true
  SSO_CLIENT_ID=<from IITB / Gymkhana SSO>
  SSO_CLIENT_SECRET=<from IITB / Gymkhana SSO>
  SSO_REDIRECT_URI=http://127.0.0.1:5000/api/auth/sso/callback
  ```
- **To roll back:** Set `SSO_ENABLED=false` (hides the SSO button immediately; Webmail OTP is unaffected).
- **UI:** Sign-in card shows explicit **Sign in with Webmail OTP** and (when enabled) **Sign in with IITB SSO** buttons with short helper tips.
- **Session lifetime:** Tokens last **24 hours** (`max_age=86400`) and are stored in `sessionStorage` (closing the tab clears them sooner). With SSO, re-signing in is usually one click when already logged in to `sso.iitb.ac.in`.

---

## Changes in this round

These changes sit on top of the `spring` branch (`1cc2fca`, Spring 2026-27 update). There are three commits:

| Commit | What |
|---|---|
| `d5d0120` | Fixes, configurable semester/year, Browse Courses page |
| `7028456` | Merge of the above into `spring` |
| `286cae9` | Guest sessions |

Every behaviour change was checked against the `spring` version on the same inputs, by diffing the before and after output. The results are under [How it was checked](#how-it-was-checked).

### 1. Guest sessions (new)

Anyone can try the recommender without a roll number. Nothing about a guest is stored.

- **Sign-in card:** a **Continue as guest** button.
- **Token:** `POST /api/guest` returns a short-lived signed token (`typ: "guest"`, 4 hours by default), plus the allowed degrees and batch years.
  - The server keeps no guest state. Guests skip the usage log, violation records, the ban check and feedback.
- **What is checked for guests:**
  - The guest picks degree, batch year and department.
  - Course restrictions, slot clashes and instructor consent still apply.
  - Prerequisites and completed courses are **not** checked, because the history is unknown.
    - In the code, `check_prereq(..., history_known=False)` and `recommender(..., history_known=False)` skip prerequisite rejections.
    - Each card shows the listed prerequisite: "Prerequisite: X · not checked in guest mode".
- **Nothing saved in the browser:** the token, favourites and section/lab choices live only in page memory.
  - Nothing goes to `localStorage` or `sessionStorage`.
  - Reloading or closing the tab ends the session, and so does **End guest session**.
- **Endpoints that accept guests:**
  - `/api/recommend`
  - `/api/recheck-clashes`
  - `/api/core-slot-options`
  - `/api/favourites-info`
- **Sign-in only:**
  - `/api/feedback` (the feedback section is hidden for guests)
  - `/api/catalogue/eligibility`
  - Other tokens get a 401: "Please sign in with your roll number to use this."
- **Switch:** `ALLOW_GUEST=false` turns guest sessions off, and `/api/guest` returns 403.
- **Docs:** the documentation page has a new section, 3.1 Guest Sessions.

### 2. Browse Courses page (new): `/courses.html`

A page for searching and filtering every course running this semester. It is open to everyone, and signed-in students also see their eligibility.

- **Search** by code, name or instructor.
- **Filters:**
  - department
  - slot (1–12, X, lab)
  - grading (share of AA/AB grades)
  - level
  - credits
  - course type
  - minor courses
- **Sorting:**
  - code
  - most AA/AB grades
  - largest class
  - credits
  - slot
  - level
  - eligibility (when signed in)
- **Course details:** hovering a card (or tapping it on a phone) shows instructors, slot times, restrictions and the grade history of the last two offerings.
- **Eligibility** for signed-in students, shown with these statuses:
  - Eligible
  - Consent needed
  - Slot clash
  - Not eligible
  - Core course
  - Completed
  - Not open to you
- **Look:** light and dark mode, animations (reduced when the system asks for it), and layouts built for phones down to 360px.
- **Backend:** new `backend/catalogue.py` and three endpoints:
  - `GET /api/catalogue`: the course list, gzipped and cached with an ETag.
  - `GET /api/catalogue/descriptions`: loaded after the list.
  - `POST /api/catalogue/eligibility`: signed-in only.
- **Navigation:** a "Courses" link in the nav bar of the main and About pages.

### 3. Eligibility fixes (`backend/eligibility/rules.py`)

- **Prerequisites:**
  - Any applicable row of the prerequisite sheet can be satisfied, not only the first.
  - Blank rows are ignored when a real prerequisite row exists, so an unmet real prerequisite means **Not Eligible**.
  - The AND/OR/bracket expressions now go through a proper parser.
    - The old parser crashed (`IndexError`) on **PH540** and **PH819**, which mix AND/OR without brackets.
    - It also misread **CS761**.
  - A doubled operator in the sheet is read once. **DS605** has `OR OR`; before, it was treated as malformed, which gave a wrong "not met".
- **Restrictions:** `check_restriction` uses the configured academic year (`ACADEMIC_YEAR_START`) instead of today's date. The year of study no longer shifts when the calendar year changes mid-session.
- **History:** the course history passed in by `app.py` is used when given. The rough parse of the student sheet inside `rules.py` is only a fallback.
  - Example: **CL6001** was wrongly marked as needing a prerequisite for a student who had completed it.
- **ES** is kept as **Earth Sciences** in the restriction rules.

### 4. Recommender and app fixes

- **History parsing** (`parse_history_codes` in `app.py`) handles every code format in the student sheet:
  - `MA 105-2023-1-ALL …`
  - `ENT610-…`
  - `CE 6101-…`
  - `MA110-MA108-Combined …`
  - `2024.2A.CS635 …`
- **MM course codes:** the exact course-code lookup checks the department table first, which fixes MM codes such as MM732.
- **Year logic:**
  - The sophomore check (`is_sophomore`) follows the academic year instead of the hard-coded `"2025"`.
  - `/api/recommend` returns `popularity_mode` so the page can label people-score results correctly.
- **Shared department tables** in `backend/departments.py`:
  - `DEPT_ABBREVS`, `DEPARTMENT_TO_CODE` and `DEPT_TO_ABBREVS` are added alongside the spring alias tables.
  - They are used by the recommender, the rules and the course page.
- **Merge fix:** restored the `w_rrf`/`w_ps` weights block in `/api/recommend`. Without it the merge raised a `NameError`, so the endpoint returned a 500.
- **Typo:** "Please the select Department." now reads "Please select the Department."

### 5. Sign-in and security

- **OTP code:** generated with `secrets` instead of `random`.
- **Attempt limit:** each issued OTP allows 5 attempts.
  - Attempts are counted on the signed content, so re-encoded copies of one token share a count.
  - An attempt is used up before the check, so parallel guesses each use one.
  - A correct OTP works once.
  - The error message shows how many attempts are left.
  - This limits guesses per code. It is not a limit on sending OTPs.
- **Email masking:** the OTP screen shows the email masked (`23b****@iitb.ac.in`).
- **Error messages:** an unexpected server error no longer shows the raw exception to the user.
- **Frontend error handling:**
  - A non-JSON reply (an HTML error page from a proxy) shows a clear error instead of breaking the page.
  - A non-JSON 401 signs the user out.
  - The OTP email is HTML-escaped.
  - The loading state always clears.
- **Ban responses** now carry `is_banned: true`, so the page tells a ban apart from other 403s. The ban rules themselves are unchanged.

### 6. Configuration (`backend/config.py`)

- `SEMESTER` and `ACADEMIC_YEAR_START` come from the environment. All data file names are derived from them:
  - running courses and the previous semester's sheet;
  - prerequisites, high-demand courses and pre-registration minors;
  - the last two grade files of the same semester (`GRADES_SOURCES`).
- For Spring 2026-27, the derived paths are identical to the paths that were hard-coded before.
- Any single file can still be overridden with its own variable:
  - `RUNNING_COURSES_FILE`
  - `PREVIOUS_COURSES_FILE`
  - `PREREQ_FILE`
  - `HIGH_DEMAND_COURSES_FILE`
  - `HIGH_DEMAND_CRITERIA_FILE`
  - `PREREG_MINOR_FILE`
- Added `ALLOW_GUEST`, `GUEST_SESSION_SEC` and `year_of_study()`.
- Local runs serve all pages from Flask, including `/courses`.

### 7. Cleanup

- **Deleted** unused `backend/model/check_faiss.py` and `backend/model/semantic_cache.py`.
- **`people_score.py`:**
  - removed the unused `DEPT_TO_DIC` and `get_external_popular_courses`;
  - fixed the file name `CourseTaken2023_.csv`, which broke on case-sensitive file systems.
- **`backend/requirements.txt`:** re-saved as UTF-8. It was UTF-16, which some tools can't read.
- **`test_pipeline.py`:** updated for the 5-value return of `get_candidate_courses`.
- **About page:** fixed a team member's email link.
- **`.gitignore`:** added `venv/`, `.venv/`, `*.log`, `.DS_Store`, `Thumbs.db`, `.pytest_cache/`, `wandb/`, `checkpoints/`, `*.pt`, `*.ckpt`.

### Not changed on purpose

- **Ban logic:** untouched.
- **OTP sending:** no rate limit on sending OTPs.
- **Deployment:** `frontend/vercel.json` is kept.
- **People score:** not used by the new code. Its existing uses are listed for review and stay until approved.
- **Data files:** student data files are still tracked in git.

### How it was checked

- **Eligibility on the same inputs** (spring baseline vs this branch):
  - Candidates, restriction results and the courses sent to the LLM are identical.
  - Prerequisite results changed only for the courses named in section 3, plus BB623, CS310, EE789, IE626, PH216, PH574 and SI527. Those changed because of the any-row and blank-row rules or message wording, and each one was checked by hand.
- **API, using the same history function on both sides:** no course moved between eligible, rejected and the other lists. The only differences were reason wording on 6 courses, the new `popularity_mode` field and the typo fix.
- **Guest API:** 14 of 14 checks pass. They cover:
  - the token and its expiry;
  - no history used and no prerequisite rejections;
  - bad year or degree refused;
  - feedback and eligibility refused for guests;
  - favourites, section choices and recheck working for guests;
  - signed-in results unchanged;
  - tampered tokens refused.
- **Browser** (headless Edge at 390px light, 390px dark and 1366px):
  - The guest flow works end to end.
  - Nothing is written to storage.
  - The feedback section is hidden.
  - A reload ends the session.
  - The Browse Courses page passes every check, with no horizontal overflow at 360 and 390px.

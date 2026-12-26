import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
import pandas as pd
import secrets, smtplib, ast, re, time
from email.mime.text import MIMEText
from flask import Flask, render_template, request, redirect, jsonify, Response
from flask_cors import CORS
from model.recommender import get_candidate_courses, is_sophomore
import model.recommender as rec_mod
from model.llm_service import LLMService
import eligibility.rules as rules_mod
from eligibility.rules import recommender as eligibility_recommender, get_core_courses_for_bucket, get_ambiguous_core_slot_options, parse_minor_remark, check_prereq
import catalogue
import roadmap as roadmap_mod
from departments import canonical_department
from config import FLASK_SECRET, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, OTP_EXPIRY_SEC, DEV_BYPASS_OTP, FEEDBACK_PATH, GSHEETS_CREDENTIALS_PATH, GSHEETS_SPREADSHEET_NAME, FRONTEND_ORIGIN
from config import ACADEMIC_YEAR_START, ALLOW_GUEST, GUEST_SESSION_SEC, SEMESTER, year_of_study, MANUAL_ENTRY_ID_PREFIXES, DEFAULT_SEMESTER_KEY, resolve_semester_key, list_semesters, get_semester_config
from config import (
    SSO_ENABLED, SSO_CLIENT_ID, SSO_CLIENT_SECRET, SSO_REDIRECT_URI,
    SSO_AUTH_URL, SSO_TOKEN_URL, SSO_USERINFO_URL, SSO_SCOPE,
    SSO_ROLL_FIELD, SSO_EMAIL_FIELD, SSO_USE_PKCE, SSO_STATE_MAX_AGE,
)
import base64
import requests as http_requests
from urllib.parse import urlencode, quote
import gspread
import traceback
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
import hashlib, hmac
from datetime import datetime as _datetime, timezone as _timezone
from functools import wraps


_FRONTEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'frontend')
app = Flask(__name__,
            template_folder=_FRONTEND,
            static_folder=_FRONTEND,
            static_url_path='')

CORS(app, origins=[FRONTEND_ORIGIN], allow_headers=["Authorization", "Content-Type"], methods=["GET", "POST", "OPTIONS"],
     supports_credentials=True)

signer = URLSafeTimedSerializer(FLASK_SECRET)

def _otp_hash(otp: str, student_id: str) -> str:
    return hmac.new(FLASK_SECRET.encode(), f"{otp}:{student_id}".encode(),
                    hashlib.sha256).hexdigest()

def _issue_auth_token(student_id: str) -> str:
    return signer.dumps({"sid": student_id, "typ": "auth"})

def _issue_guest_token() -> str:
    # Stateless: nothing about the guest is stored on the server; the nonce only keeps tokens distinct.
    return signer.dumps({"typ": "guest", "n": secrets.token_hex(4)})


def _auth_required(f, allow_guest):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if request.method == "OPTIONS":
            return jsonify({}), 200
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return jsonify({"error": "Not authenticated"}), 401
        try:
            payload = signer.loads(header[7:], max_age=604800)
        except SignatureExpired:
            return jsonify({"error": "Session expired. Please verify again."}), 401
        except BadSignature:
            return jsonify({"error": "Invalid token"}), 401
        typ = payload.get("typ")
        if typ == "guest" and allow_guest and ALLOW_GUEST:
            try:
                signer.loads(header[7:], max_age=GUEST_SESSION_SEC)
            except SignatureExpired:
                return jsonify({"error": "Guest session ended. Start a new one to continue."}), 401
            request.student_id = ""
            request.is_guest = True
        elif typ == "auth":
            request.student_id = payload["sid"]
            request.is_guest = False
        else:
            return jsonify({"error": "Please sign in with your roll number to use this."}), 401
        return f(*args, **kwargs)
    return wrapper


def require_auth(f):
    """Signed-in students only."""
    return _auth_required(f, allow_guest=False)


def require_auth_or_guest(f):
    """Signed-in students or guest sessions (request.is_guest tells them apart)."""
    return _auth_required(f, allow_guest=True)


def guest_batch_years():
    """Batch years a guest can pick: everyone in an undergraduate programme this academic year (up to 5th year)."""
    return [str(ACADEMIC_YEAR_START - k) for k in range(5)]


_GUEST_PREREQ_RE = re.compile(r'You need to complete (.+?)\. Contact')
_GUEST_MINOR_RE = re.compile(r'^Minor requirement not met\. Complete (.+?) first$')


def _annotate_for_guest(courses, degree, department):
    """
    Guests have no course record, so prerequisites are not enforced for them. Tell them what each
    course lists instead: 'guest_prereq' holds the prerequisite text, and the minor-remark
    'requirement not met' message becomes a plain note.
    """
    for c in courses:
        status = check_prereq(c.get("code", ""), [], degree, department)[0]
        m = _GUEST_PREREQ_RE.search(status) if status.startswith("Prerequisite not met") else None
        if m:
            c["guest_prereq"] = m.group(1)
        mr = c.get("minor_remark") or ""
        mm = _GUEST_MINOR_RE.match(mr)
        if mm:
            c["minor_remark"] = f"Minor requirement: {mm.group(1)} first."
    return courses


def _guest_profile_error(degree, year):
    if degree not in _UG_DEGREES:
        return "Please choose your degree."
    if str(year) not in guest_batch_years():
        return "Please choose your batch year."
    return None


# Load student records once when the server boots to keep lookups fast
STUDENT_DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dataset", "Student_data_combined.csv")

try:
    student_db = pd.read_csv(STUDENT_DATA_PATH, dtype=str)
    # Ensure emails/IDs are stripped for clean matching
    student_db["Emails"] = student_db["Emails"].str.strip()
    print(f"[SUCCESS] Automated Student Database loaded with {len(student_db)} records.")
except Exception as e:
    print(f"[WARNING] Failed to pre-load student database: {e}")
    student_db = None

# Roll number -> registered webmail, used to send the OTP
if student_db is not None:
    _emails = student_db.assign(**{"Student ID": student_db["Student ID"].str.strip().str.lower()})
    _emails = _emails.dropna(subset=["Student ID", "Emails"])
    student_email_map = dict(zip(_emails["Student ID"], _emails["Emails"]))
    print(f"[SUCCESS] Student email lookup loaded with {len(student_email_map)} entries.")
else:
    student_email_map = {}

import threading

_local_violations = {}
_violations_lock = threading.Lock()
_violations_sheet = None

from config import DATASET_DIR
import json, gzip

def _load_violations_from_sheet():
    global _violations_sheet
    if _violations_sheet is None:
        # Local fallback file for offline/dev testing
        local_path = os.path.join(DATASET_DIR, "violations_local.json")
        if os.path.exists(local_path):
            try:
                with open(local_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                with _violations_lock:
                    for sid, val in data.items():
                        _local_violations[sid.lower()] = {
                            "count": int(val.get("count", 0)),
                            "banned": bool(val.get("banned", False))
                        }
                print(f"[SUCCESS] Loaded {len(_local_violations)} violation records from local JSON file.")
            except Exception as e:
                print(f"[ERROR] Failed to load local violations file: {e}")
        return
    try:
        records = _violations_sheet.get_all_records()
        with _violations_lock:
            for r in records:
                sid = str(r.get("Student ID", "")).strip().lower()
                if sid:
                    _local_violations[sid] = {
                        "count": int(r.get("Violation Count", 0)),
                        "banned": str(r.get("Banned", "")).strip().lower() == "true"
                    }
        print(f"[SUCCESS] Loaded {len(_local_violations)} violation records from Google Sheet.")
    except Exception as e:
        print(f"[ERROR] Failed to load violations from Google Sheet: {e}")

def _sync_violation_to_sheet(student_id, count, banned):
    global _violations_sheet
    if _violations_sheet is None:
        # Local fallback file for offline/dev testing
        local_path = os.path.join(DATASET_DIR, "violations_local.json")
        try:
            with _violations_lock:
                data = {}
                if os.path.exists(local_path):
                    with open(local_path, 'r', encoding='utf-8') as f:
                        content = f.read().strip()
                        if content:
                            data = json.loads(content)
                data[student_id] = {"count": count, "banned": banned}
                with open(local_path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
            print(f"[SUCCESS] Synced violation status for {student_id} to local JSON file.")
        except Exception as e:
            print(f"[ERROR] Failed to sync violation for {student_id} to local JSON: {e}")
        return
    try:
        cell = _violations_sheet.find(student_id, in_column=1)
        if cell:
            _violations_sheet.update_cell(cell.row, 2, count)
            _violations_sheet.update_cell(cell.row, 3, "true" if banned else "false")
        else:
            _violations_sheet.append_row([student_id, count, "true" if banned else "false"])
        print(f"[SUCCESS] Synced violation status for {student_id} to Google Sheet.")
    except Exception as e:
        print(f"[ERROR] Failed to sync violation for {student_id} to sheet: {e}")

def record_violation(student_id):
    sid = str(student_id).strip().lower()
    with _violations_lock:
        rec = _local_violations.get(sid, {"count": 0, "banned": False})
        rec["count"] += 1
        if rec["count"] >= 4:
            rec["banned"] = True
        _local_violations[sid] = rec
        count = rec["count"]
        banned = rec["banned"]
    
    # Sync in a daemon thread so it runs in background without blocking query response
    threading.Thread(target=_sync_violation_to_sheet, args=(sid, count, banned), daemon=True).start()
    return count, banned

_local_usage = {}
_usage_lock = threading.Lock()
_usage_sheet = None

def _load_usage_from_sheet():
    global _usage_sheet
    if _usage_sheet is None:
        # Local fallback file for offline/dev testing
        local_path = os.path.join(DATASET_DIR, "usage_local.json")
        if os.path.exists(local_path):
            try:
                with open(local_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                with _usage_lock:
                    for sid, val in data.items():
                        _local_usage[sid.lower()] = int(val)
                print(f"[SUCCESS] Loaded {len(_local_usage)} usage records from local JSON file.")
            except Exception as e:
                print(f"[ERROR] Failed to load local usage file: {e}")
        return
    try:
        records = _usage_sheet.get_all_records()
        with _usage_lock:
            for r in records:
                sid = str(r.get("Student ID", "")).strip().lower()
                if sid:
                    _local_usage[sid] = int(r.get("Query Count", 0))
        print(f"[SUCCESS] Loaded {len(_local_usage)} usage records from Google Sheet.")
    except Exception as e:
        print(f"[ERROR] Failed to load usage from Google Sheet: {e}")

def _sync_usage_to_sheet(student_id, count):
    global _usage_sheet
    if _usage_sheet is None:
        # Local fallback file for offline/dev testing
        local_path = os.path.join(DATASET_DIR, "usage_local.json")
        try:
            with _usage_lock:
                data = {}
                if os.path.exists(local_path):
                    with open(local_path, 'r', encoding='utf-8') as f:
                        content = f.read().strip()
                        if content:
                            data = json.loads(content)
                data[student_id] = count
                with open(local_path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
            print(f"[SUCCESS] Synced query count for {student_id} to local JSON file.")
        except Exception as e:
            print(f"[ERROR] Failed to sync query count for {student_id} to local JSON: {e}")
        return
    try:
        cell = _usage_sheet.find(student_id, in_column=1)
        if cell:
            _usage_sheet.update_cell(cell.row, 2, count)
        else:
            _usage_sheet.append_row([student_id, count])
        print(f"[SUCCESS] Synced query count for {student_id} to Google Sheet.")
    except Exception as e:
        print(f"[ERROR] Failed to sync usage for {student_id} to sheet: {e}")

def record_query_use(student_id):
    sid = str(student_id).strip().lower()
    with _usage_lock:
        count = _local_usage.get(sid, 0) + 1
        _local_usage[sid] = count
    
    # Sync in a daemon thread so it runs in background without blocking query response
    threading.Thread(target=_sync_usage_to_sheet, args=(sid, count), daemon=True).start()
    return count

# ── First-login onboarding tour ───────────────────────────────────────────────
# One row per student in the "Onboarding" worksheet records the latest tour version that student
# has seen (finished or skipped). The tour is offered while the recorded version is below
# ONBOARDING_TOUR_VERSION; bump the constant to show an updated tour to everybody once more.
# The state is server-side and keyed by student ID, so it needs no cookies, survives cleared
# browser storage, follows the student across devices, and is independent of the Usage worksheet.
ONBOARDING_TOUR_VERSION = 1
_ONBOARDING_OUTCOMES = ("completed", "skipped")
_ONBOARDING_REFRESH_SEC = 120      # how often an instance re-reads the sheet (other instances may write)
_local_onboarding = {}             # student id (lower-case) -> tour version last seen
_onboarding_lock = threading.Lock()
_onboarding_refresh_lock = threading.Lock()
_onboarding_last_refresh = 0.0
_onboarding_sheet = None

def _onboarding_local_path():
    return os.path.join(DATASET_DIR, "onboarding_local.json")

def _load_onboarding():
    """(Re)load tour state into memory. Versions only ever move up, so merging is safe."""
    global _onboarding_last_refresh
    loaded = {}
    if _onboarding_sheet is None:
        # Local fallback file for offline/dev testing
        local_path = _onboarding_local_path()
        if os.path.exists(local_path):
            try:
                with open(local_path, 'r', encoding='utf-8') as f:
                    for sid, val in json.load(f).items():
                        loaded[str(sid).strip().lower()] = int(val)
            except Exception as e:
                print(f"[ERROR] Failed to load local onboarding file: {e}")
    else:
        try:
            for r in _onboarding_sheet.get_all_records():
                sid = str(r.get("Student ID", "")).strip().lower()
                if sid:
                    try:
                        loaded[sid] = max(loaded.get(sid, 0), int(r.get("Tour Version") or 0))
                    except (TypeError, ValueError):
                        pass
        except Exception as e:
            print(f"[ERROR] Failed to load onboarding state from Google Sheet: {e}")
            return
    with _onboarding_lock:
        for sid, ver in loaded.items():
            if ver > _local_onboarding.get(sid, 0):
                _local_onboarding[sid] = ver
    _onboarding_last_refresh = time.time()
    print(f"[SUCCESS] Loaded {len(loaded)} onboarding records.")

def _maybe_refresh_onboarding():
    """Cheap staleness guard so several server instances converge without a sheet read per login."""
    if _onboarding_sheet is None or time.time() - _onboarding_last_refresh < _ONBOARDING_REFRESH_SEC:
        return
    if _onboarding_refresh_lock.acquire(blocking=False):
        try:
            _load_onboarding()
        finally:
            _onboarding_refresh_lock.release()

def has_seen_tour(student_id):
    sid = str(student_id).strip().lower()
    with _onboarding_lock:
        if _local_onboarding.get(sid, 0) >= ONBOARDING_TOUR_VERSION:
            return True
    _maybe_refresh_onboarding()
    with _onboarding_lock:
        return _local_onboarding.get(sid, 0) >= ONBOARDING_TOUR_VERSION

def _sync_onboarding_to_sheet(student_id, version, outcome):
    if _onboarding_sheet is None:
        local_path = _onboarding_local_path()
        try:
            with _onboarding_lock:
                data = {}
                if os.path.exists(local_path):
                    with open(local_path, 'r', encoding='utf-8') as f:
                        content = f.read().strip()
                        if content:
                            data = json.loads(content)
                data[student_id] = version
                with open(local_path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
            print(f"[SUCCESS] Saved tour state for {student_id} to local JSON file.")
        except Exception as e:
            print(f"[ERROR] Failed to save tour state for {student_id} to local JSON: {e}")
        return
    try:
        stamp = _datetime.now(_timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        cell = next((c for c in _onboarding_sheet.findall(student_id, in_column=1)
                     if str(c.value).strip().lower() == student_id), None)
        if cell:
            _onboarding_sheet.batch_update([{"range": f"B{cell.row}:D{cell.row}",
                                             "values": [[version, outcome, stamp]]}])
        else:
            _onboarding_sheet.append_row([student_id, version, outcome, stamp])
        print(f"[SUCCESS] Synced tour state for {student_id} to Google Sheet.")
    except Exception as e:
        print(f"[ERROR] Failed to sync tour state for {student_id} to sheet: {e}")

def record_tour_seen(student_id, outcome):
    """Mark the current tour version as seen. Idempotent: repeat calls cause no extra sheet writes."""
    sid = str(student_id).strip().lower()
    with _onboarding_lock:
        if _local_onboarding.get(sid, 0) >= ONBOARDING_TOUR_VERSION:
            return False
        _local_onboarding[sid] = ONBOARDING_TOUR_VERSION
    threading.Thread(target=_sync_onboarding_to_sheet,
                     args=(sid, ONBOARDING_TOUR_VERSION, outcome), daemon=True).start()
    return True

# ── Per-roll-number Roadmap persistence ───────────────────────────────────────
_local_roadmaps = {}
_roadmaps_lock = threading.Lock()
_roadmaps_sync_lock = threading.Lock()
_roadmaps_sheet = None


def _roadmaps_local_path():
    return os.path.join(DATASET_DIR, "roadmaps_local.json")


def _load_roadmaps():
    loaded = {}
    if _roadmaps_sheet is None:
        local_path = _roadmaps_local_path()
        if os.path.exists(local_path):
            try:
                with open(local_path, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for sid, val in raw.items():
                        if isinstance(val, dict):
                            loaded[str(sid).strip().lower()] = val
            except Exception as e:
                print(f"[ERROR] Failed to load local roadmaps file: {e}")
    else:
        try:
            for r in _roadmaps_sheet.get_all_records():
                sid = str(r.get("Student ID", "")).strip().lower()
                raw_json = r.get("Roadmap JSON", "")
                if sid and raw_json:
                    try:
                        loaded[sid] = json.loads(raw_json)
                    except Exception:
                        pass
        except Exception as e:
            print(f"[ERROR] Failed to load roadmaps from Google Sheet: {e}")
            return
    with _roadmaps_lock:
        _local_roadmaps.update(loaded)
    print(f"[SUCCESS] Loaded {len(loaded)} saved roadmap records.")


def _sync_roadmap_to_sheet(student_id, payload, stamp):
    if _roadmaps_sheet is None:
        local_path = _roadmaps_local_path()
        try:
            with _roadmaps_lock:
                data = {}
                if os.path.exists(local_path):
                    with open(local_path, 'r', encoding='utf-8') as f:
                        content = f.read().strip()
                        if content:
                            data = json.loads(content)
                data[student_id] = payload
                with open(local_path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
        except Exception as e:
            print(f"[ERROR] Failed to save roadmap for {student_id} locally: {e}")
        return
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(serialized) > 48000:
            print(f"[WARNING] Roadmap payload for {student_id} exceeds Google Sheets cell limit ({len(serialized)} chars); kept in memory.")
            return
        with _roadmaps_sync_lock:
            cell = next((c for c in _roadmaps_sheet.findall(student_id, in_column=1)
                         if str(c.value).strip().lower() == student_id), None)
            if cell:
                _roadmaps_sheet.batch_update([{"range": f"B{cell.row}:C{cell.row}", "values": [[serialized, stamp]]}])
            else:
                _roadmaps_sheet.append_row([student_id, serialized, stamp])
    except Exception as e:
        print(f"[ERROR] Failed to sync roadmap for {student_id} to Google Sheet: {e}")


def get_saved_roadmap(student_id):
    sid = str(student_id or "").strip().lower()
    if not sid:
        return None
    with _roadmaps_lock:
        val = _local_roadmaps.get(sid)
        return json.loads(json.dumps(val)) if val is not None else None


def save_roadmap(student_id, payload):
    sid = str(student_id or "").strip().lower()
    stamp = _datetime.now(_timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    record = {**payload, "updated_at": stamp}
    with _roadmaps_lock:
        _local_roadmaps[sid] = record
    threading.Thread(target=_sync_roadmap_to_sheet, args=(sid, record, stamp), daemon=True).start()
    return stamp


try:
    _gc = gspread.service_account(filename=GSHEETS_CREDENTIALS_PATH)
    _sh = _gc.open(GSHEETS_SPREADSHEET_NAME)
    _feedback_sheet = _sh.sheet1
    print(f"[SUCCESS] Connected to feedback Google Sheet.")
    
    try:
        _violations_sheet = _sh.worksheet("Violations")
        print(f"[SUCCESS] Connected to Violations worksheet.")
    except gspread.exceptions.WorksheetNotFound:
        _violations_sheet = _sh.add_worksheet(title="Violations", rows="1000", cols="3")
        _violations_sheet.append_row(["Student ID", "Violation Count", "Banned"])
        print(f"[SUCCESS] Created Violations worksheet.")

    try:
        _usage_sheet = _sh.worksheet("Usage")
        print(f"[SUCCESS] Connected to Usage worksheet.")
    except gspread.exceptions.WorksheetNotFound:
        _usage_sheet = _sh.add_worksheet(title="Usage", rows="1000", cols="2")
        _usage_sheet.append_row(["Student ID", "Query Count"])
        print(f"[SUCCESS] Created Usage worksheet.")

    try:
        _onboarding_sheet = _sh.worksheet("Onboarding")
        print(f"[SUCCESS] Connected to Onboarding worksheet.")
    except gspread.exceptions.WorksheetNotFound:
        try:
            _onboarding_sheet = _sh.add_worksheet(title="Onboarding", rows="2000", cols="4")
            _onboarding_sheet.append_row(["Student ID", "Tour Version", "Outcome", "Timestamp (UTC)"])
            print(f"[SUCCESS] Created Onboarding worksheet.")
        except Exception as e:
            print(f"[WARNING] Could not create Onboarding worksheet; tour state kept locally: {e}")
            _onboarding_sheet = None
    except Exception as e:
        print(f"[WARNING] Could not open Onboarding worksheet; tour state kept locally: {e}")
        _onboarding_sheet = None

    try:
        _roadmaps_sheet = _sh.worksheet("Roadmaps")
        print(f"[SUCCESS] Connected to Roadmaps worksheet.")
    except gspread.exceptions.WorksheetNotFound:
        try:
            _roadmaps_sheet = _sh.add_worksheet(title="Roadmaps", rows="2000", cols="3")
            _roadmaps_sheet.append_row(["Student ID", "Roadmap JSON", "Updated At (UTC)"])
            print(f"[SUCCESS] Created Roadmaps worksheet.")
        except Exception as e:
            print(f"[WARNING] Could not create Roadmaps worksheet; roadmaps kept locally: {e}")
            _roadmaps_sheet = None
    except Exception as e:
        print(f"[WARNING] Could not open Roadmaps worksheet; roadmaps kept locally: {e}")
        _roadmaps_sheet = None

    _load_violations_from_sheet()
    _load_usage_from_sheet()
    _load_onboarding()
    _load_roadmaps()
except Exception as e:
    print(f"[WARNING] Failed to connect to Google Sheets: {e}")
    _feedback_sheet = None
    _violations_sheet = None
    _usage_sheet = None
    _onboarding_sheet = None
    _roadmaps_sheet = None
    _load_violations_from_sheet()
    _load_usage_from_sheet()
    _load_onboarding()
    _load_roadmaps()


_TERM_STAMP_RE = re.compile(r'[-_.\s](20\d\d)[-_.\s]([12])(?:[-_.\s]|$)')
_M_TAG_HIST_RE = re.compile(r'[-_](20\d\d)[-_][12][-_](?:M|Minor)(?:\b|\s|$)', re.I)


def _parse_raw_history_items(raw_courses):
    """Robustly split a Student_data_combined.csv Courses cell into individual entry strings.
    Handles unescaped apostrophes like \"It's a materials world!\" that break ast.literal_eval."""
    if raw_courses is None or (isinstance(raw_courses, float) and pd.isna(raw_courses)):
        return []
    if not isinstance(raw_courses, str):
        return [str(raw_courses)]
    s = raw_courses.strip()
    if not s:
        return []
    if s.startswith('['):
        try:
            parsed = ast.literal_eval(s)
            if isinstance(parsed, (list, tuple)):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            inner = s[1:-1] if s.endswith(']') else s[1:]
            parts = re.split(r"'\s*,\s*'|\"\s*,\s*\"", inner)
            return [p.strip().strip("'\"") for p in parts if p.strip().strip("'\"")]
    return [s]


def fetch_automatic_student_history(student_id):
    """
    Silently look up a student's historical completed courses from the CSV
    using their LDAP ID / Email prefix.
    """
    if student_db is None or not student_id:
        return []

    search_term = str(student_id).strip().lower()
    record = student_db[student_db["Student ID"].str.lower() == search_term]

    if record.empty:
        print(f"[LOOKUP EMPTY] No pre-existing history found for user: {search_term}")
        return []

    raw_courses = record.iloc[0]["Courses"]
    if pd.isna(raw_courses):
        return []

    course_list = _parse_raw_history_items(raw_courses)
    clean_codes = []
    for item in course_list:
        if item:
            clean_codes.extend(parse_history_codes(item))

    return list(set(clean_codes))


def fetch_structured_student_history(student_id):
    """
    Return per-course structured records for the Roadmap Planner:
      [{"id": "EE224", "acad_year": 2026, "term_num": 1, "is_m_tag": True}, ...]
    Merges multiple rows for the same course code (e.g. -ALL and -M), preserving is_m_tag=True
    and keeping the latest (acad_year, term_num).
    """
    if student_db is None or not student_id:
        return []
    search_term = str(student_id).strip().lower()
    record = student_db[student_db["Student ID"].str.lower() == search_term]
    if record.empty:
        return []
    raw_courses = record.iloc[0]["Courses"]
    if pd.isna(raw_courses):
        return []

    by_id = {}
    for item in _parse_raw_history_items(raw_courses):
        codes = parse_history_codes(item)
        if not codes:
            continue
        tm = _TERM_STAMP_RE.search(item)
        acad_yr = int(tm.group(1)) if tm else None
        term_num = int(tm.group(2)) if tm else None
        is_m = bool(_M_TAG_HIST_RE.search(item))
        for raw_c in codes:
            cid = re.sub(r"\s+", "", str(raw_c)).upper()
            if not cid:
                continue
            prev = by_id.get(cid)
            if prev is None:
                by_id[cid] = {
                    "id": cid,
                    "acad_year": acad_yr,
                    "term_num": term_num,
                    "is_m_tag": is_m,
                }
            else:
                if is_m:
                    prev["is_m_tag"] = True
                if acad_yr is not None and term_num is not None:
                    if prev["acad_year"] is None or (acad_yr, term_num) >= (prev["acad_year"], prev["term_num"]):
                        prev["acad_year"] = acad_yr
                        prev["term_num"] = term_num
    return list(by_id.values())


_HIST_CODE    = re.compile(r'([A-Z]{2,6})([ _]?)(\d{2,4}[A-Z]?)(?![0-9])')
_HIST_JOINER  = re.compile(r'[-_ ]+')
_COMPACT_CODE = re.compile(r'[A-Z]{2,6}\d{3,4}[A-Z]?(?![0-9])')

def parse_history_codes(item):
    """
    Course code(s) at the start of a history entry, keeping the original spacing:
      'MA 105-2023-1-ALL Calculus'     -> ['MA 105']
      'ENT610-2023-2-ALL Managing ...' -> ['ENT610']
      'CE 6101-2024-1 ...'             -> ['CE 6101']
      'MA110-MA108-Combined ...'       -> ['MA110', 'MA108']
      '2024.2A.CS635 Indexing ...'     -> ['CS635']
    """
    s = str(item).strip().upper()
    codes = []
    m = _HIST_CODE.match(s)
    while m:
        letters, sep, num = m.groups()
        codes.append(f"{letters} {num}" if sep else f"{letters}{num}")
        joiner = _HIST_JOINER.match(s, m.end())
        m = _HIST_CODE.match(s, joiner.end()) if joiner else None
    if not codes and s:
        codes = _COMPACT_CODE.findall(s.split()[0])
    return codes

def merge_course_history(automated_history, manual_history_raw):
    """
    History on file plus any course codes the student typed in (comma, semicolon or
    line separated). Typed codes are added to the history on file; they never replace it.
    """
    merged = list(automated_history or [])
    seen = {re.sub(r"\s+", "", str(c)).upper() for c in merged}
    for code in re.split(r"[,;\n]+", manual_history_raw or ""):
        code = code.strip().upper()
        key = re.sub(r"\s+", "", code)
        if key and key not in seen:
            seen.add(key)
            merged.append(code)
    return merged


def current_term_label():
    """The semester whose courses are not in the history file yet, e.g. 'Autumn 2026' while registering for Spring 2026-27."""
    return f"Autumn {ACADEMIC_YEAR_START}" if str(SEMESTER).strip().lower() == "spring" else f"Spring {ACADEMIC_YEAR_START}"


def resolve_student_email(student_id):
    """
    Return the registered webmail corresponding to a given roll number.
    """
    key   = str(student_id).strip().lower()
    email = student_email_map.get(key)
    if not email:
        raise ValueError(
            "No valid webmail address found for sending OTP"
        )
    return email

def _apply_minor_type_override(course_list, minor_type_map):
    """
    Overrides the displayed division using the authoritative 'Type' column
    from ASC_Minor_Courses.csv, collapsing to a single division (no dropdown).
    If the mandated division isn't offered this semester, the course is
    DROPPED - different minors may require different divisions (M-tagged
    vs Elective) for the same course, so showing the wrong one would
    misrepresent whether it satisfies THIS minor's requirement.
    """
    filtered = []
    for c in course_list:
        clean_code = c.get("code", "").replace(" ", "").upper()
        minor_type = minor_type_map.get(clean_code, "")
        if not minor_type:
            filtered.append(c)   # not part of the requested minor basket - leave untouched
            continue

        divisions = c.get("divisions", [])
        if not divisions:
            continue  # drop

        # Default to the Minor-tagged division if this course has one;
        # otherwise fall back to the first non-clashing division.
        minor_idx = next((i for i, d in enumerate(divisions) if d.get("is_minor")), None)
        default_idx = minor_idx if minor_idx is not None else next(
            (i for i, d in enumerate(divisions) if not d.get("clashes_with")), 0
        )

        c["default_idx"] = default_idx
        c["slot"]        = divisions[default_idx].get("slot", c.get("slot"))
        c["instructor"]  = divisions[default_idx].get("instructor", c.get("instructor"))
        c["has_minor"]   = any(d.get("is_minor") for d in divisions)
        c["minor_only"]  = divisions[default_idx].get("is_minor", False)
        c["minor_type"]  = minor_type
        filtered.append(c)
        
    return filtered

def derive_batch_year(student_id: str) -> str:
    """'24b1234' -> '2024' (first two digits of the roll number), '' if not derivable."""
    sid = str(student_id).strip().lower()
    if len(sid) >= 3 and sid[:2].isdigit():
        return "20" + sid[:2]
    return ''

def derive_degree(student_id: str) -> str:
    sid = str(student_id).strip().lower()
    if len(sid) >= 3 and sid[:2].isdigit():
        return {'b': 'B.Tech.', 'm': 'M.Tech.', 'd': 'Ph.D.'}.get(sid[2], '')
    return ''

def send_otp(student_id):
    otp = str(secrets.randbelow(900000) + 100000)   # 100000–999999, cryptographically random
    to_email = resolve_student_email(student_id)
    msg = MIMEText(
        f"Hello,\n\nYour OTP for the DAV Course Recommender is:\n\n"
        f"    {otp}\n\nThis OTP is valid for 10 minutes.\n\n- DAV Team, IIT Bombay"
    )
    msg['Subject'] = 'Course Recommender - OTP Verification'
    msg['From']    = SMTP_USER
    msg['To']      = to_email
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)
    return otp, to_email

@app.route("/health")
def health():
    return "ok", 200

def _serve_page(template):
    """Serve frontend pages only when running locally; in production the frontend is hosted separately."""
    if "127.0.0.1:5000" in FRONTEND_ORIGIN or "localhost:5000" in FRONTEND_ORIGIN:
        return render_template(template)
    return redirect(FRONTEND_ORIGIN, code=302)

@app.route("/")
def index():
    return _serve_page('index.html')

@app.route("/documentation")
def documentation():
    return _serve_page('documentation.html')

@app.route("/courses")
def courses_page():
    return _serve_page('courses.html')

@app.route("/favourites")
def favourites_page():
    return _serve_page('favourites.html')

@app.route("/roadmap")
def roadmap_page():
    return _serve_page('roadmap.html')

@app.route("/about")
def about():
    return _serve_page('about.html')


# ── API Routes (used by Vercel frontend) ──────────────────────────────────

def _mask_email(email: str) -> str:
    """'23b1234@iitb.ac.in' -> '23b****@iitb.ac.in'"""
    local, _, domain = str(email).partition("@")
    return local[:3] + "*" * max(len(local) - 3, 0) + ("@" + domain if domain else "")


# OTP attempts per issued OTP (kept in memory, per server instance).
MAX_OTP_ATTEMPTS = 5
_otp_attempts = {}               # "sid|nonce" -> (attempts used, first seen epoch secs)
_otp_attempts_lock = threading.Lock()

def _otp_attempt_key(payload: dict) -> str:
    # Keyed on the signed payload, not the token string: differently encoded copies of
    # one token decode to the same payload and so share one attempt count.
    return f"{payload['sid']}|{payload.get('n', '')}"

def _reserve_otp_attempt(key: str):
    """Use up one attempt for this OTP. Returns attempts used including this one, or None if none are left."""
    now = time.time()
    with _otp_attempts_lock:
        # drop entries whose tokens have expired anyway
        for k in [k for k, (_, t) in _otp_attempts.items() if now - t > OTP_EXPIRY_SEC]:
            del _otp_attempts[k]
        used, first_seen = _otp_attempts.get(key, (0, now))
        if used >= MAX_OTP_ATTEMPTS:
            return None
        _otp_attempts[key] = (used + 1, first_seen)
        return used + 1

def _close_otp(key: str):
    """A correct OTP is single-use: no attempts are left after it."""
    with _otp_attempts_lock:
        _otp_attempts[key] = (MAX_OTP_ATTEMPTS, _otp_attempts.get(key, (0, time.time()))[1])


@app.route("/api/send-otp", methods=["POST", "OPTIONS"])
def api_send_otp():
    if request.method == "OPTIONS":
        return jsonify({}), 200
    data       = request.get_json() or {}
    student_id = str(data.get("student_id") or "").strip().lower()
    
    # Check if student is suspended
    is_banned = False
    with _violations_lock:
        if student_id in _local_violations and _local_violations[student_id].get("banned"):
            is_banned = True
    if is_banned:
        return jsonify({"error": "Access Denied: Your account has been suspended due to repeated policy violations.", "is_banned": True}), 403

    try:
        resolved_email = resolve_student_email(student_id)   # always validate roll number
        if derive_degree(student_id) != 'B.Tech.':
           return jsonify({"error": "This tool currently supports Undergraduate students only."}), 403

        if DEV_BYPASS_OTP:
            # Skip email entirely - mark session as verified immediately
            
            # Return same shape as verify-otp so the frontend can pre-fill fields
            default_degree = derive_degree(student_id)
            default_year   = derive_batch_year(student_id)

            return jsonify({
                "status":         "ok",
                "bypassed":       True,
                "student_id":     student_id,
                "default_degree": default_degree,
                "default_year":   default_year,
                "token": _issue_auth_token(student_id)
            })

        otp, _ = send_otp(student_id)
        # The token is signed, not encrypted: never put the email (or the OTP) in it.
        otp_token = signer.dumps({
        "sid": student_id,
        "oh": _otp_hash(otp, student_id),
        "typ": "otp",
        "n": secrets.token_hex(8),   # makes every issued OTP unique (attempts are counted per OTP)
        })
        return jsonify({"status": "ok", "email": _mask_email(resolved_email), "otp_token": otp_token})

    except ValueError as e:          # unknown roll number: message is meant for the user
        return jsonify({"error": str(e)}), 400
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Could not send the OTP right now. Please try again later."}), 500



@app.route("/api/verify-otp", methods=["POST", "OPTIONS"])
def api_verify_otp():
    if request.method == "OPTIONS":
        return jsonify({}), 200

    data      = request.get_json() or {}
    entered   = str(data.get("otp_input") or "").strip()
    otp_token = data.get("otp_token") or ""

    try:
        payload = signer.loads(otp_token, max_age=OTP_EXPIRY_SEC)
    except SignatureExpired:
        return jsonify({"error": "OTP has expired. Please request a new one."}), 400
    except BadSignature:
        return jsonify({"error": "Invalid request. Please request a new OTP."}), 400

    if payload.get("typ") != "otp":
        return jsonify({"error": "Invalid request. Please request a new OTP."}), 400

    attempt_key = _otp_attempt_key(payload)
    used = _reserve_otp_attempt(attempt_key)   # counted before checking, so parallel guesses each use one
    if used is None:
        return jsonify({"error": "This OTP can no longer be used. Please request a new one."}), 400
    if not hmac.compare_digest(payload.get("oh", ""), _otp_hash(entered, payload["sid"])):
        left = MAX_OTP_ATTEMPTS - used
        if left <= 0:
            return jsonify({"error": "Too many incorrect attempts. Please request a new OTP."}), 400
        return jsonify({"error": f"Incorrect OTP. Please try again ({left} attempt{'s' if left != 1 else ''} left)."}), 400
    _close_otp(attempt_key)

    student_id = payload["sid"]

    # Check if student is suspended
    is_banned = False
    with _violations_lock:
        if student_id in _local_violations and _local_violations[student_id].get("banned"):
            is_banned = True
    if is_banned:
        return jsonify({"error": "Access Denied: Your account has been suspended due to repeated policy violations.", "is_banned": True}), 403

    # Auto-detect degree and year from student_id prefix so the frontend
    # can pre-fill the form fields without the student having to select them.
    default_degree = derive_degree(student_id)
    default_year   = derive_batch_year(student_id)

    return jsonify({
        "status":         "ok",
        "student_id":     student_id,
        "default_degree": default_degree,
        "default_year":   default_year,
        "token":          _issue_auth_token(student_id),
    })


@app.route("/api/auth/config", methods=["GET"])
def api_auth_config():
    """Public auth-method discovery so the frontend only shows IITB SSO when configured."""
    sso_ready = bool(SSO_ENABLED and SSO_CLIENT_ID and SSO_CLIENT_SECRET and SSO_REDIRECT_URI)
    return jsonify({
        "otp_enabled": True,
        "sso_enabled": sso_ready,
    })


def _sso_ready():
    return bool(SSO_ENABLED and SSO_CLIENT_ID and SSO_CLIENT_SECRET and SSO_REDIRECT_URI)


def _sso_error_redirect(message):
    return redirect(f"{FRONTEND_ORIGIN.rstrip('/')}/#sso_error={quote(str(message))}", code=302)


def _extract_sso_student_id(profile):
    """Map an IITB SSO userinfo payload to a normalized lowercase roll number / student ID."""
    if not isinstance(profile, dict):
        return ""
    for field in (SSO_ROLL_FIELD, "roll_number", "username"):
        val = str(profile.get(field) or "").strip().lower()
        if val:
            return val
    email = str(profile.get(SSO_EMAIL_FIELD) or profile.get("email") or "").strip().lower()
    if "@" in email:
        return email.split("@", 1)[0].strip()
    return ""


@app.route("/api/auth/sso/login", methods=["GET"])
def api_sso_login():
    """Start the IITB SSO (OAuth 2.0 Authorization Code) flow."""
    if not _sso_ready():
        return _sso_error_redirect("IITB SSO is not enabled on this server yet.")

    state_payload = {"typ": "sso_state", "n": secrets.token_urlsafe(12)}
    params = {
        "client_id":     SSO_CLIENT_ID,
        "redirect_uri":  SSO_REDIRECT_URI,
        "response_type": "code",
        "scope":         SSO_SCOPE,
    }
    if SSO_USE_PKCE:
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        state_payload["cv"] = verifier
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"

    params["state"] = signer.dumps(state_payload)
    sep = "&" if "?" in SSO_AUTH_URL else "?"
    return redirect(f"{SSO_AUTH_URL}{sep}{urlencode(params)}", code=302)


@app.route("/api/auth/sso/callback", methods=["GET"])
def api_sso_callback():
    """Exchange the SSO authorization code, verify identity, and issue the app's Bearer token."""
    if not _sso_ready():
        return _sso_error_redirect("IITB SSO is not enabled on this server yet.")

    err = request.args.get("error")
    if err:
        return _sso_error_redirect(request.args.get("error_description") or "SSO sign-in was cancelled.")

    code = (request.args.get("code") or "").strip()
    raw_state = (request.args.get("state") or "").strip()
    if not code or not raw_state:
        return _sso_error_redirect("Missing authorization code or state from SSO.")

    try:
        state_payload = signer.loads(raw_state, max_age=SSO_STATE_MAX_AGE)
    except SignatureExpired:
        return _sso_error_redirect("SSO sign-in timed out. Please try again.")
    except BadSignature:
        return _sso_error_redirect("Invalid SSO state. Please try again.")

    if state_payload.get("typ") != "sso_state":
        return _sso_error_redirect("Invalid SSO state payload.")

    token_data = {
        "grant_type":    "authorization_code",
        "code":          code,
        "redirect_uri":  SSO_REDIRECT_URI,
        "client_id":     SSO_CLIENT_ID,
        "client_secret": SSO_CLIENT_SECRET,
    }
    if SSO_USE_PKCE and state_payload.get("cv"):
        token_data["code_verifier"] = state_payload["cv"]

    try:
        tok_resp = http_requests.post(SSO_TOKEN_URL, data=token_data, timeout=15)
        tok_resp.raise_for_status()
        access_token = (tok_resp.json() or {}).get("access_token", "")
        if not access_token:
            return _sso_error_redirect("SSO did not return an access token.")

        prof_resp = http_requests.get(
            SSO_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        prof_resp.raise_for_status()
        profile = prof_resp.json() or {}
    except Exception as e:
        print(f"[SSO ERROR] {e}")
        return _sso_error_redirect("Could not complete IITB SSO sign-in. Please try Webmail OTP instead.")

    student_id = _extract_sso_student_id(profile)
    if not student_id:
        return _sso_error_redirect("SSO profile did not include a roll number or email.")

    with _violations_lock:
        if student_id in _local_violations and _local_violations[student_id].get("banned"):
            return _sso_error_redirect("Access Denied: Your account has been suspended due to repeated policy violations.")

    token = _issue_auth_token(student_id)
    # Deliver via URL fragment (#) so the token is never sent to server access logs or Referer headers.
    return redirect(f"{FRONTEND_ORIGIN.rstrip('/')}/#sso_token={quote(token)}&sid={quote(student_id)}", code=302)


@app.route("/api/guest", methods=["POST", "OPTIONS"])
def api_guest():
    """Start a guest session: no roll number, no OTP, no history, and nothing stored on the server."""
    if request.method == "OPTIONS":
        return jsonify({}), 200
    if not ALLOW_GUEST:
        return jsonify({"error": "Guest access is turned off right now. Please sign in with your roll number."}), 403
    return jsonify({
        "status":      "ok",
        "token":       _issue_guest_token(),
        "years":       guest_batch_years(),
        "degrees":     list(_UG_DEGREES),
        "expires_in":  GUEST_SESSION_SEC,
    })


@app.route("/api/semesters", methods=["GET"])
def api_semesters():
    return jsonify({
        "default_key": DEFAULT_SEMESTER_KEY,
        "catalogue_semesters": list_semesters(require_faiss=False),
        "recommender_semesters": list_semesters(require_faiss=True),
    })


@app.route("/api/core-slot-options", methods=["POST", "OPTIONS"])
@require_auth_or_guest
def api_core_slot_options():
    data       = request.get_json() or {}
    student_id = request.student_id
    degree     = data.get("degree", "")
    year       = data.get("year", "")
    department = canonical_department(data.get("department", ""))
    sem_key    = resolve_semester_key(data.get("semester"), require_faiss=True)
    if not degree or not year or not department:
        return jsonify({"courses": []})
    automated_history = [] if request.is_guest else (fetch_automatic_student_history(student_id) or [])
    with rules_mod.use_semester(sem_key):
        courses = get_ambiguous_core_slot_options(degree, department, year, course_hist=automated_history)
    return jsonify({"courses": courses, "semester": sem_key})


@app.route("/api/recommend", methods=["POST", "OPTIONS"])
@require_auth_or_guest
def api_recommend():

    # --- 1. EXTRACT FROM INPUTS AND SLIDER PARAMETERS FIRST ---
    data       = request.get_json() or {}
    student_id = request.student_id
    is_guest   = request.is_guest   # guest: no history, no usage/violation records, nothing stored
    
    # Check if student is suspended
    is_banned = False
    with _violations_lock:
        if not is_guest and student_id in _local_violations and _local_violations[student_id].get("banned"):
            is_banned = True
    if is_banned:
        return jsonify({"error": "Access Denied: Your account has been suspended due to repeated policy violations.", "is_banned": True}), 403

    degree     = data.get("degree", "")
    year       = data.get("year", "")
    department = canonical_department(data.get("department", ""))
    interest   = data.get("interest", "")
    sem_key    = resolve_semester_key(data.get("semester"), require_faiss=True)
    sem_cfg    = get_semester_config(sem_key)

    if not degree or not year or not department:
        return jsonify({"error": "Please select the Department."}), 400
    if is_guest:
        problem = _guest_profile_error(degree, year)
        if problem:
            return jsonify({"error": problem}), 400

    # --- 2. AUTOMATED BACKGROUND LOOKUP ---
    automated_history = [] if is_guest else (fetch_automatic_student_history(student_id) or [])
    print(f"[AUTOMATION] Resolved history for {student_id}: {automated_history}")

    # Students outside their 2nd year, plus the roll-number groups in MANUAL_ENTRY_ID_PREFIXES: this semester's
    # courses are not on file (only the core courses are filled in), so ask for the electives once before
    # generating anything. Nothing is counted yet.
    if not is_guest and not data.get("manual_submitted"):
        _yos = year_of_study(year)
        if (_yos is not None and _yos != 2) or student_id.lower().startswith(MANUAL_ENTRY_ID_PREFIXES):
            return jsonify({
                "need_manual_history": True,
                "manual_reason": "electives" if automated_history else "history_missing",
                "term_label": current_term_label(),
            })

    # Log usage count for active student
    if not is_guest:
        record_query_use(student_id)

    manual_history_raw = "" if is_guest else data.get("manual_history", "")
    full_history = merge_course_history(automated_history, manual_history_raw)

    query_fallback   = False
    _processed = None

    try:
        if interest:
            _llm = LLMService()
            _processed = _llm.rephrase_and_extract_intent(interest)
    except Exception:
        _processed = None

    # Derive weights dynamically based on parsed intent
    w_ps = 0.0
    w_rrf = 1.0
    if _processed:
        constraints = _processed.get("constraints", {})
        easy_grading = constraints.get("easy_grading", False)
        popular = constraints.get("popular", False)
        primary_keywords = _processed.get("primary", [])
        
        if not primary_keywords:
            if easy_grading and popular:
                w_rrf = 0.00
                w_ps = 0.50
            elif popular:
                w_rrf = 0.00
                w_ps = 1.00
            elif easy_grading:
                w_rrf = 0.00
                w_ps = 0.00
            else:
                w_rrf = 0.00
                w_ps = 1.00
        else:
            if easy_grading and popular:
                w_rrf = 0.60
                w_ps = 0.20
            elif popular:
                w_rrf = 0.70
                w_ps = 0.30
            elif easy_grading:
                w_rrf = 0.70
                w_ps = 0.00

    # Check if the user left the text field blank
    if not interest:
        w_rrf = 0.0
        w_ps  = 1.0
        query_fallback = True

    desired_courses = []
    is_valid = True
    is_minor_query = False
    minor_type_map = {}
    core_slot_choices = data.get("core_slot_choices") or None
    with rec_mod.use_semester(sem_key):
        try:
            desired_courses, is_valid, reject_reason, is_minor_query, minor_type_map = get_candidate_courses(
                query=interest,
                student_history=full_history,
                top_k=60,
                w_rrf=w_rrf,
                w_ps=w_ps,
                degree=degree,
                year=year,
                department=department,
                processed_query=_processed
            )
        except Exception as api_err:
            print(f"[OFFLINE FALLBACK] Token exhaustion detected. Trace: {api_err}")
        if is_valid == False:
            count, banned = (0, False) if is_guest else record_violation(student_id)
            return jsonify({
                "eligible":           [],
                "i_a_r":              [],
                "t_s_c":              [],
                "rejected":           [],
                "course_history":     [],
                "w_ps":               0,
                "w_rrf":              0,
                "query_fallback":     query_fallback,
                "need_manual_history": False,
                "is_valid" : False,
                "reject_reason": reject_reason,
                "violation_warning": True if count == 3 else False,
                "violation_count": count,
                "is_banned": banned,
                "semester": sem_key,
                "semester_label": sem_cfg["label"],
            })

        # --- 4. ELIGIBILITY GATEWAY & SCORING ---
        output = eligibility_recommender(
            student_id=student_id,
            Degree=degree,
            year=year,
            department=department,
            desired_courses=desired_courses,
            manual_course_history=full_history,
            w_rrf=w_rrf,
            w_ps=w_ps,
            prefer_minor_division = is_minor_query,
            core_slot_choices=core_slot_choices,
            history_known=not is_guest,
        )
        pop_mode = is_sophomore(year)

    # --- 5. COMPILING DATA OUTPUT ARRAYS ---
    if "need_manual_history" in output:
        return jsonify({"need_manual_history": True})

    course_history = output.get("course_history", full_history)
    eligible = output.get("eligible", [])
    i_a_r    = output.get("i_a_r", [])
    t_s_c    = output.get("t_s_c", [])
    rejected = output.get("rejected", [])

    if is_minor_query:
        eligible = _apply_minor_type_override(eligible, minor_type_map)
        i_a_r    = _apply_minor_type_override(i_a_r, minor_type_map)
        t_s_c    = _apply_minor_type_override(t_s_c, minor_type_map)
        rejected = _apply_minor_type_override(rejected, minor_type_map)
    if is_guest:
        with rules_mod.use_semester(sem_key):
            for lst in (eligible, i_a_r, t_s_c, rejected):
                _annotate_for_guest(lst, degree, department)

    return jsonify({
        "guest":              is_guest,
        "semester":           sem_key,
        "semester_label":     sem_cfg["label"],
        "eligible":           eligible,
        "i_a_r":              i_a_r,
        "t_s_c":              t_s_c,
        "rejected":           rejected,
        "course_history":     course_history,
        "w_ps":               w_ps,
        "w_rrf":              w_rrf,
        "query_fallback":     query_fallback,
        "need_manual_history": False,
        "is_valid": True,
        "reject_reason": "",
        "is_minor_mode": is_minor_query,
        "minor_type_map": minor_type_map,
        "popularity_mode": pop_mode,   # people score is department popularity, not co-enrolment
    })


@app.route("/api/recheck-clashes", methods=["POST", "OPTIONS"])
@require_auth_or_guest
def api_recheck_clashes():
    data       = request.get_json() or {}
    student_id = request.student_id
    degree     = data.get("degree", "")
    year       = data.get("year", "")
    department = canonical_department(data.get("department", ""))
    courses    = data.get("courses", [])
    is_minor_mode  = bool(data.get("is_minor_mode", False))
    minor_type_map = data.get("minor_type_map") or {}
    core_slot_choices = data.get("core_slot_choices") or None
    sem_key        = resolve_semester_key(data.get("semester"), require_faiss=True)

    if not degree or not year or not department or not courses:
        return jsonify({"eligible": [], "i_a_r": [], "t_s_c": [], "rejected": [], "is_valid": True})
    is_guest = request.is_guest
    if is_guest and _guest_profile_error(degree, year):
        return jsonify({"error": _guest_profile_error(degree, year)}), 400

    automated_history = [] if is_guest else (fetch_automatic_student_history(student_id) or [])
    manual_history_raw = "" if is_guest else data.get("manual_history", "")
    full_history = merge_course_history(automated_history, manual_history_raw)

    desired_courses = [
        {
            "code":         c.get("code", ""),
            "name":         c.get("name", ""),
            "raw_rrf":      c.get("raw_rrf"),
            "raw_ps":       c.get("raw_ps"),
            "norm_rrf":     c.get("norm_rrf"),
            "norm_ps":      c.get("norm_ps"),
            "raw_ts":       c.get("final_score", c.get("raw_ts", 0)),
            "minor_remark": c.get("minor_remark"),
        }
        for c in courses if c.get("code")
    ]

    with rules_mod.use_semester(sem_key):
        output = eligibility_recommender(
            student_id=student_id,
            Degree=degree,
            year=year,
            department=department,
            desired_courses=desired_courses,
            manual_course_history=full_history,
            w_rrf=0.0,
            w_ps=0.0,
            prefer_minor_division=is_minor_mode,
            core_slot_choices=core_slot_choices,
            history_known=not is_guest,
        )

        eligible = output.get("eligible", [])
        i_a_r    = output.get("i_a_r", [])
        t_s_c    = output.get("t_s_c", [])
        rejected = output.get("rejected", [])

        if is_minor_mode and minor_type_map:
            eligible = _apply_minor_type_override(eligible, minor_type_map)
            i_a_r    = _apply_minor_type_override(i_a_r, minor_type_map)
            t_s_c    = _apply_minor_type_override(t_s_c, minor_type_map)
            rejected = _apply_minor_type_override(rejected, minor_type_map)
        if is_guest:
            for lst in (eligible, i_a_r, t_s_c, rejected):
                _annotate_for_guest(lst, degree, department)

    return jsonify({
        "guest":          is_guest,
        "eligible":       eligible,
        "i_a_r":          i_a_r,
        "t_s_c":          t_s_c,
        "rejected":       rejected,
        "is_valid":       True,
        "reject_reason":  "",
        "is_minor_mode":  is_minor_mode,
        "minor_type_map": minor_type_map,
    })

@app.route("/api/favourites-info", methods=["POST", "OPTIONS"])
@require_auth_or_guest
def api_favourites_info():
    data = request.get_json() or {}
    student_id = request.student_id
    degree     = data.get("degree", "")
    year       = data.get("year", "")
    department = canonical_department(data.get("department", ""))
    codes      = data.get("codes", [])

    if not degree or not year or not department:
        return jsonify({"error": "Profile details (degree, year, department) are required."}), 400

    is_guest = request.is_guest
    if is_guest and _guest_profile_error(degree, year):
        return jsonify({"error": _guest_profile_error(degree, year)}), 400

    # Retrieve student history (guests have none)
    automated_history = [] if is_guest else (fetch_automatic_student_history(student_id) or [])
    manual_history_raw = "" if is_guest else data.get("manual_history", "")
    history = merge_course_history(automated_history, manual_history_raw)

    # Clean and filter codes
    clean_codes = list({str(c).strip().upper() for c in codes if c})
    if not clean_codes:
        return jsonify({
            "eligible": [],
            "i_a_r": [],
            "t_s_c": [],
            "rejected": []
        })

    # Prepare desired_courses shape for eligibility_recommender
    desired_courses = [{"code": code, "raw_rrf": 0.0, "raw_ps": 0.0, "raw_ts": 0.0} for code in clean_codes]

    core_slot_choices = data.get("core_slot_choices") or None
    try:
        # Run standard eligibility checks
        output = eligibility_recommender(
            student_id=student_id,
            Degree=degree,
            year=year,
            department=department,
            desired_courses=desired_courses,
            manual_course_history=history,
            w_rrf=0.0,
            w_ps=0.0,
            prefer_minor_division = False,
            core_slot_choices=core_slot_choices,
            history_known=not is_guest,
        )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"Eligibility analysis failed: {str(e)}"}), 500

    eligible = output.get("eligible", [])
    i_a_r    = output.get("i_a_r", [])
    t_s_c    = output.get("t_s_c", [])
    rejected = output.get("rejected", [])

    # Group all active/potential courses to evaluate mutual clashes
    active_courses = eligible + i_a_r + t_s_c
    
    # Map slot_num -> list of favorite course codes
    fav_slot_map = {}
    for c in active_courses:
        code = c["code"]
        for div in c.get("divisions", []):
            sn = div.get("slot_num")
            if sn and sn not in ("N/A", "L", "X"):
                fav_slot_map.setdefault(sn, []).append(code)

    # Re-evaluate clashes for each course considering both core courses and other favorites
    new_eligible = []
    new_i_a_r    = []
    new_t_s_c    = []

    for c in active_courses:
        code = c["code"]
        divs_updated = []
        
        for div in c.get("divisions", []):
            sn = div.get("slot_num")
            core_clashes = div.get("clashes_with", [])
            fav_clashes = []
            if sn and sn not in ("N/A", "L", "X"):
                fav_clashes = [fc for fc in fav_slot_map.get(sn, []) if fc != code]
            
            combined_clashes = [f"{cc} (Core)" for cc in core_clashes] + [f"{fc} (Favourite)" for fc in fav_clashes]
            
            divs_updated.append({
                **div,
                "clashes_with": combined_clashes
            })
            
        # Check if all non-minor divisions clash
        non_m = [d for d in divs_updated if not d.get('is_minor')] or divs_updated
        all_clash = all(bool(d.get('clashes_with')) for d in non_m)
        
        # Choose a default division (prefer one with fewer/no clashes)
        default_div = next((d for d in non_m if not d.get('clashes_with')), non_m[0])
        default_idx = next(i for i, d in enumerate(divs_updated) if d is default_div)
        
        # Update the course dictionary details
        c["divisions"] = divs_updated
        c["default_idx"] = default_idx
        c["slot"] = default_div.get("slot", c.get("slot", "N/A"))
        c["instructor"] = default_div.get("instructor", c.get("instructor", "N/A"))
        
        if all_clash:
            c["clashing_with"] = default_div["clashes_with"]
            new_t_s_c.append(c)
        else:
            # Check if it was in i_a_r originally
            if code in {x["code"] for x in i_a_r}:
                new_i_a_r.append(c)
            else:
                new_eligible.append(c)

    if is_guest:
        for lst in (new_eligible, new_i_a_r, new_t_s_c, rejected):
            _annotate_for_guest(lst, degree, department)

    return jsonify({
        "eligible": new_eligible,
        "i_a_r":    new_i_a_r,
        "t_s_c":    new_t_s_c,
        "rejected": rejected
    })

# ── Course catalogue (browse page) ─────────────────────────────────────────
_static_json = {}   # name -> (json bytes, gzipped bytes, etag); the catalogue only changes on restart

def _cached_json_response(name, build):
    if name not in _static_json:
        raw = json.dumps(build(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _static_json[name] = (raw, gzip.compress(raw, 6), '"' + hashlib.sha256(raw).hexdigest()[:16] + '"')
    raw, packed, etag = _static_json[name]
    if request.headers.get("If-None-Match") == etag:
        return Response(status=304, headers={"ETag": etag})
    use_gzip = "gzip" in request.headers.get("Accept-Encoding", "")
    resp = Response(packed if use_gzip else raw, mimetype="application/json")
    if use_gzip:
        resp.headers["Content-Encoding"] = "gzip"
    resp.headers["Vary"] = "Accept-Encoding"
    resp.headers["ETag"] = etag
    resp.headers["Cache-Control"] = "public, max-age=0, must-revalidate"
    return resp

@app.route("/api/catalogue", methods=["GET"])
def api_catalogue():
    sem_key = resolve_semester_key(request.args.get("sem"))
    return _cached_json_response(f"catalogue:{sem_key}", lambda: catalogue.build_catalogue(sem_key))

@app.route("/api/catalogue/descriptions", methods=["GET"])
def api_catalogue_descriptions():
    sem_key = resolve_semester_key(request.args.get("sem"))
    return _cached_json_response(f"descriptions:{sem_key}", lambda: catalogue.course_descriptions(sem_key))

_UG_DEGREES = ("B.Tech.", "Dual Degree (B.Tech. + M.Tech.)", "B.S.")

@app.route("/api/catalogue/eligibility", methods=["POST", "OPTIONS"])
@require_auth
def api_catalogue_eligibility():
    data = request.get_json() or {}
    student_id = request.student_id
    degree     = str(data.get("degree") or "").strip()
    department = str(data.get("department") or "").strip()
    sem_key    = resolve_semester_key(data.get("semester"))
    if degree not in _UG_DEGREES or not department:
        return jsonify({"error": "Please choose your degree and department."}), 400
    year = derive_batch_year(student_id)
    history = fetch_automatic_student_history(student_id) or []
    try:
        statuses = catalogue.student_statuses(degree, year, department, history, sem_key=sem_key)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": "Could not check eligibility right now. Please try again."}), 500
    return jsonify({"year": year, "semester": sem_key, "statuses": statuses})


# ── Roadmap Planner API ───────────────────────────────────────────────────
_VALID_ACAD_CATS = ("cat1", "cat2", "cat5", "cat6")
_EDITABLE_TARGET_KEYS = ("de", "stem", "hasmed", "ie", "honours")


def _clean_academic_category(raw):
    val = str(raw or "cat1").strip().lower()
    return val if val in _VALID_ACAD_CATS else "cat1"


def _clean_credit_targets(raw):
    out = {}
    if isinstance(raw, dict):
        for k in _EDITABLE_TARGET_KEYS:
            if k in raw and raw[k] not in (None, ""):
                try:
                    v = int(raw[k])
                    if 0 <= v <= 120:
                        out[k] = v
                except (TypeError, ValueError):
                    pass
    return out


@app.route("/api/roadmap/bootstrap", methods=["POST", "OPTIONS"])
@require_auth_or_guest
def api_roadmap_bootstrap():
    data = request.get_json() or {}
    student_id = request.student_id
    is_guest = request.is_guest

    saved = None if is_guest else get_saved_roadmap(student_id)
    degree = str(data.get("degree") or (saved or {}).get("degree") or "B.Tech.").strip()
    department = canonical_department(str(data.get("department") or (saved or {}).get("department") or "").strip())
    if degree not in _UG_DEGREES:
        degree = "B.Tech."
    batch_year = str(data.get("year") or "").strip() if is_guest else derive_batch_year(student_id)
    if not batch_year:
        batch_year = str(ACADEMIC_YEAR_START - 2)

    history = [] if is_guest else (fetch_automatic_student_history(student_id) or [])
    structured_history = [] if is_guest else (fetch_structured_student_history(student_id) or [])
    goals = (saved or {}).get("goals") or {"minors": []}
    semesters_plan = (saved or {}).get("semesters_plan") or {}
    extra_completed = (saved or {}).get("extra_completed") or []
    completed_assignments = (saved or {}).get("completed_assignments") or {}
    completed_tags = (saved or {}).get("completed_tags") or {}
    completed_minor_target = (saved or {}).get("completed_minor_target") or {}
    start_sem = (saved or {}).get("start_sem")
    academic_category = _clean_academic_category((saved or {}).get("academic_category"))
    credit_targets = _clean_credit_targets((saved or {}).get("credit_targets"))

    master = roadmap_mod.get_master_index()
    courses_list = _cached_roadmap_courses()

    evaluation = None
    if department:
        evaluation = roadmap_mod.evaluate_roadmap(
            degree=degree,
            batch_year=batch_year,
            department=department,
            history=history,
            structured_history=structured_history,
            extra_completed=extra_completed,
            goals=goals,
            semesters_plan=semesters_plan,
            completed_assignments=completed_assignments,
            completed_tags=completed_tags,
            completed_minor_target=completed_minor_target,
            start_sem_override=start_sem,
            academic_category=academic_category,
            credit_targets=credit_targets,
        )

    return jsonify({
        "student_id": student_id,
        "guest": is_guest,
        "profile": {"degree": degree, "year": batch_year, "department": department},
        "advisory": roadmap_mod.ADVISORY_TEXT,
        "minor_policy_note": roadmap_mod.MINOR_POLICY_NOTE,
        "minors_list": master["minors_list"],
        "courses": courses_list,
        "saved_roadmap": saved,
        "evaluation": evaluation,
    })


_roadmap_courses_cache = None


def _cached_roadmap_courses():
    global _roadmap_courses_cache
    if _roadmap_courses_cache is None:
        _roadmap_courses_cache = roadmap_mod.get_client_course_catalog()
    return _roadmap_courses_cache


@app.route("/api/roadmap/evaluate", methods=["POST", "OPTIONS"])
@require_auth_or_guest
def api_roadmap_evaluate():
    data = request.get_json() or {}
    student_id = request.student_id
    is_guest = request.is_guest

    degree = str(data.get("degree") or "B.Tech.").strip()
    department = canonical_department(str(data.get("department") or "").strip())
    if degree not in _UG_DEGREES or not department:
        return jsonify({"error": "Please choose your degree and department."}), 400
    batch_year = str(data.get("year") or "").strip() if is_guest else derive_batch_year(student_id)
    if not batch_year:
        batch_year = str(ACADEMIC_YEAR_START - 2)

    history = [] if is_guest else (fetch_automatic_student_history(student_id) or [])
    structured_history = [] if is_guest else (fetch_structured_student_history(student_id) or [])
    extra_completed = data.get("extra_completed") or []
    goals = data.get("goals") or {"minors": []}
    semesters_plan = data.get("semesters_plan") or {}
    completed_assignments = data.get("completed_assignments") or {}
    completed_tags = data.get("completed_tags") or {}
    completed_minor_target = data.get("completed_minor_target") or {}
    start_sem = data.get("start_sem")
    academic_category = _clean_academic_category(data.get("academic_category"))
    credit_targets = _clean_credit_targets(data.get("credit_targets"))

    try:
        result = roadmap_mod.evaluate_roadmap(
            degree=degree,
            batch_year=batch_year,
            department=department,
            history=history,
            structured_history=structured_history,
            extra_completed=extra_completed,
            goals=goals,
            semesters_plan=semesters_plan,
            completed_assignments=completed_assignments,
            completed_tags=completed_tags,
            completed_minor_target=completed_minor_target,
            start_sem_override=start_sem,
            academic_category=academic_category,
            credit_targets=credit_targets,
        )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"Could not evaluate roadmap: {e}"}), 500
    return jsonify(result)


@app.route("/api/roadmap/save", methods=["POST", "OPTIONS"])
@require_auth
def api_roadmap_save():
    data = request.get_json() or {}
    if len(json.dumps(data)) > 120_000:
        return jsonify({"error": "Roadmap payload is too large."}), 400

    raw_extra = data.get("extra_completed") or []
    clean_extra = []
    for item in raw_extra[:100]:
        if isinstance(item, dict):
            code = str(item.get("code") or item.get("id") or "").strip().upper()
            if code:
                clean_extra.append({
                    "code": code,
                    "sem": item.get("sem"),
                    "tag": str(item.get("tag") or "").strip().lower(),
                })
        elif str(item).strip():
            clean_extra.append(str(item).strip().upper())

    clean = {
        "degree": str(data.get("degree") or "B.Tech.").strip(),
        "department": canonical_department(str(data.get("department") or "").strip()),
        "goals": {"minors": [canonical_department(str(m)) for m in ((data.get("goals") or {}).get("minors") or []) if m][:4]},
        "semesters_plan": data.get("semesters_plan") if isinstance(data.get("semesters_plan"), dict) else {},
        "extra_completed": clean_extra,
        "completed_assignments": data.get("completed_assignments") if isinstance(data.get("completed_assignments"), dict) else {},
        "completed_tags": data.get("completed_tags") if isinstance(data.get("completed_tags"), dict) else {},
        "completed_minor_target": data.get("completed_minor_target") if isinstance(data.get("completed_minor_target"), dict) else {},
        "start_sem": data.get("start_sem"),
        "academic_category": _clean_academic_category(data.get("academic_category")),
        "credit_targets": _clean_credit_targets(data.get("credit_targets")),
    }
    stamp = save_roadmap(request.student_id, clean)
    return jsonify({"status": "ok", "updated_at": stamp})


@app.route("/api/roadmap/load", methods=["GET"])
@require_auth
def api_roadmap_load():
    return jsonify({"roadmap": get_saved_roadmap(request.student_id)})

@app.route("/api/feedback", methods=["POST", "OPTIONS"])
@require_auth
def api_feedback():
    data       = request.get_json() or {}
    student_id = request.student_id
    email      = resolve_student_email(student_id) if student_id else ''
    timestamp  = pd.Timestamp.now(tz = 'Asia/Kolkata').strftime('%Y-%m-%d %H:%M:%S')

    try:
        if _feedback_sheet is None:
            raise RuntimeError("Feedback sheet not connected at startup.")
        _feedback_sheet.append_row([email, data.get('rating', ''), data.get('feedback_text', ''), timestamp])
        return jsonify({"status": "ok"})
    except Exception as e:
        print(f"[FEEDBACK ERROR] {e}")
        return jsonify({"error": str(e)}), 500
    
#import resource
#print(f"[MEM] Peak RSS at boot: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB")

@app.route("/api/sign-out", methods=["POST", "OPTIONS"])
def api_sign_out():
    if request.method == "OPTIONS":
        return jsonify({}), 200
    return jsonify({"status": "ok"})

@app.route("/api/onboarding/status", methods=["POST", "OPTIONS"])
@require_auth
def api_onboarding_status():
    """Has this student already seen (finished or skipped) the current first-login tour?"""
    return jsonify({
        "tour_seen":    has_seen_tour(request.student_id),
        "tour_version": ONBOARDING_TOUR_VERSION,
    })


@app.route("/api/onboarding/complete", methods=["POST", "OPTIONS"])
@require_auth
def api_onboarding_complete():
    """Record that the student finished or skipped the tour, so it is never offered again."""
    data    = request.get_json(silent=True) or {}
    outcome = str(data.get("outcome") or "completed").strip().lower()
    if outcome not in _ONBOARDING_OUTCOMES:
        return jsonify({"error": "Invalid outcome"}), 400
    record_tour_seen(request.student_id, outcome)
    return jsonify({"status": "ok"})


def _warm_roadmap_cache():
    try:
        roadmap_mod.get_master_index()
        _cached_roadmap_courses()
        print("[SUCCESS] Warmed roadmap master index in background.")
    except Exception as _we:
        print(f"[WARNING] Roadmap cache warmup skipped: {_we}")


if os.environ.get("SKIP_ROADMAP_WARMUP") != "1":
    threading.Thread(target=_warm_roadmap_cache, daemon=True).start()


if __name__ == "__main__":
    app.run(debug=True)

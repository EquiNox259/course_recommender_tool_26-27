import os
import json, tempfile
from dotenv import load_dotenv
load_dotenv()

# Absolute path to project root
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Raw datasets (manual / academic data)
DATASET_DIR = os.path.join(BASE_DIR, "dataset")

# ── Semester selection ────────────────────────────────────────────────────
# Set SEMESTER ('Autumn' or 'Spring') and ACADEMIC_YEAR_START (e.g. 2026 for 2026-27) in the
# environment to switch semesters; data file names below are derived from them.
# Any single file name can still be overridden with its own environment variable.
SEMESTER = os.environ.get("SEMESTER", "Spring").strip().capitalize()
if SEMESTER not in ("Autumn", "Spring"):
    raise ValueError(f"SEMESTER must be 'Autumn' or 'Spring', got {SEMESTER!r}")
ACADEMIC_YEAR_START = int(os.environ.get("ACADEMIC_YEAR_START", "2026"))

_AY_LONG  = f"{ACADEMIC_YEAR_START}-{ACADEMIC_YEAR_START + 1}"                # 2026-2027
_AY_SHORT = f"{ACADEMIC_YEAR_START}-{(ACADEMIC_YEAR_START + 1) % 100:02d}"    # 2026-27

# Previous semester (fallback course sheet): Autumn Y -> Spring of (Y-1)-Y; Spring Y -> Autumn of Y-(Y+1)
if SEMESTER == "Autumn":
    _PREV_SEM_FILE = f"courses_spring_{ACADEMIC_YEAR_START - 1}-{ACADEMIC_YEAR_START}.csv"
    _PREREQ_FILE = f"Prerequisite_{_AY_SHORT}.xlsx"                          # Prerequisite_2026-27.xlsx
else:
    _PREV_SEM_FILE = f"courses_autumn_{_AY_LONG}.csv"
    _PREREQ_FILE = f"Prerequisite_spring_{_AY_LONG}.xlsx"                    # Prerequisite_spring_2026-2027.xlsx
# Year tags of the last two grade files of the same semester (Grades2024Spring.csv, Grades2025Spring.csv for 2026-27)
_GRADE_YEARS = (ACADEMIC_YEAR_START - 2, ACADEMIC_YEAR_START - 1)


def _data_path(env_name, default_file):
    return os.path.join(DATASET_DIR, os.environ.get(env_name, default_file))


COURSES_HISTORY_PATH = os.path.join(DATASET_DIR, "Student_data_combined.csv")
RUNNING_COURSES_PATH = _data_path("RUNNING_COURSES_FILE", f"courses_{SEMESTER.lower()}_{_AY_LONG}.csv")
RUNNING_COURSES_PATH_ALT = _data_path("PREVIOUS_COURSES_FILE", _PREV_SEM_FILE)
PREREQ_PATH = _data_path("PREREQ_FILE", _PREREQ_FILE)
CORE_COURSES_PATH = os.path.join(DATASET_DIR, "ASC_Core_Courses.csv")
MINOR_COURSES_PATH = os.path.join(DATASET_DIR, "ASC_Minor_Courses.csv")
HIGH_DEMAND_COURSES_PATH = _data_path("HIGH_DEMAND_COURSES_FILE", f"high_demand_courses_{_AY_SHORT}.csv")
HIGH_DEMAND_CRITERIA_PATH = _data_path("HIGH_DEMAND_CRITERIA_FILE", f"high_demand_criteria_{_AY_SHORT}.csv")
PREREG_MINOR_PATH = _data_path("PREREG_MINOR_FILE", f"ASC_Prereg_Minor_{_AY_SHORT}.csv")
PREREG_CRITERIA_PATH = _data_path("PREREG_CRITERIA_FILE", f"ASC_Prereg_Criteria_{_AY_SHORT}.csv")   # HASMED + Minor rounds of the External ASC page
# Grade statistics: (label, path) for the last two offerings of this semester, oldest first,
# e.g. Grades2024Spring.csv and Grades2025Spring.csv for Spring 2026-27.
GRADES_SOURCES = [
    (f"{yr} {SEMESTER}", os.path.join(DATASET_DIR, f"Grades{yr}{SEMESTER}.csv")) for yr in _GRADE_YEARS
]
GRADES_2024_PATH, GRADES_2025_PATH = (path for _, path in GRADES_SOURCES)   # older names, still accepted


# Guest sessions (no sign-in, no history, nothing stored). Set ALLOW_GUEST=false to turn them off.
ALLOW_GUEST = os.environ.get("ALLOW_GUEST", "false").strip().lower() == "true"
GUEST_SESSION_SEC = int(os.environ.get("GUEST_SESSION_SEC", 4 * 3600))

# Roll-number prefixes (comma separated, any case) whose students are asked for their current electives
# even though they are in their 2nd year, because their latest courses are not on file.
MANUAL_ENTRY_ID_PREFIXES = tuple(
    p.strip().lower() for p in os.environ.get("MANUAL_ENTRY_ID_PREFIXES", "25b18").split(",") if p.strip()
)


def year_of_study(batch_year):
    """Year of study in this academic year for a batch (joining year), e.g. 2025 -> 2 in 2026-27; None if unknown."""
    try:
        return ACADEMIC_YEAR_START - int(batch_year) + 1
    except (TypeError, ValueError):
        return None
FEEDBACK_PATH = os.path.join(DATASET_DIR, "feedback.csv")

# Model artifacts
MODEL_DIR = os.path.join(BASE_DIR, "model")
MODEL_DATA_DIR = os.path.join(MODEL_DIR, "data")
MODEL_ASSETS_DIR = os.path.join(MODEL_DIR, "models")

# Authentication
SMTP_HOST     = os.environ["SMTP_HOST"]
SMTP_PORT     = int(os.environ["SMTP_PORT"])
SMTP_USER     = os.environ["SMTP_USER"]
SMTP_PASS     = os.environ["SMTP_PASS"]
FLASK_SECRET  = os.environ["FLASK_SECRET"]
OTP_EXPIRY_SEC = int(os.environ.get("OTP_EXPIRY_SEC", 600))                    # 10 minutes
DEV_BYPASS_OTP  = os.environ.get("DEV_BYPASS_OTP", "false").lower() == "true"

# IITB SSO (Gymkhana OAuth 2.0 / OIDC) - runs in parallel to Webmail OTP when enabled.
# Defaults are safe placeholders; set SSO_ENABLED=true and fill credentials to activate.
SSO_ENABLED       = os.environ.get("SSO_ENABLED", "false").strip().lower() == "true"
SSO_CLIENT_ID     = os.environ.get("SSO_CLIENT_ID", "").strip()
SSO_CLIENT_SECRET = os.environ.get("SSO_CLIENT_SECRET", "").strip()
SSO_REDIRECT_URI  = os.environ.get("SSO_REDIRECT_URI", "").strip()
SSO_AUTH_URL      = os.environ.get("SSO_AUTH_URL", "https://gymkhana.iitb.ac.in/profiles/oauth/authorize/").strip()
SSO_TOKEN_URL     = os.environ.get("SSO_TOKEN_URL", "https://gymkhana.iitb.ac.in/profiles/oauth/token/").strip()
SSO_USERINFO_URL  = os.environ.get("SSO_USERINFO_URL", "https://gymkhana.iitb.ac.in/profiles/user/api/user/?fields=first_name,last_name,email,roll_number,username").strip()
SSO_SCOPE         = os.environ.get("SSO_SCOPE", "basic profile ldap").strip()
SSO_ROLL_FIELD    = os.environ.get("SSO_ROLL_FIELD", "roll_number").strip()
SSO_EMAIL_FIELD   = os.environ.get("SSO_EMAIL_FIELD", "email").strip()
SSO_USE_PKCE      = os.environ.get("SSO_USE_PKCE", "false").strip().lower() == "true"
SSO_STATE_MAX_AGE = int(os.environ.get("SSO_STATE_MAX_AGE", 300))              # 5 minutes

# Feedback Google Sheet
_gsheets_json = os.environ.get("GSHEETS_SERVICE_ACCOUNT_JSON")
if _gsheets_json:
    _tmp = tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False)
    _tmp.write(_gsheets_json)
    _tmp.close()
    GSHEETS_CREDENTIALS_PATH = _tmp.name
else:
    GSHEETS_CREDENTIALS_PATH = os.environ.get("GSHEETS_CREDENTIALS_PATH", 
                                os.path.join(BASE_DIR, "gsheets_service_account.json"))
    
GSHEETS_SPREADSHEET_NAME = os.environ.get("GSHEETS_SPREADSHEET_NAME", "Course Recommender Feedback")

# Frontend
FRONTEND_ORIGIN = os.environ.get("FRONTEND_ORIGIN", "http://127.0.0.1:5000")

# ── Multi-semester registry ───────────────────────────────────────────────
# Ordered newest-first. 'has_faiss' marks semesters with prebuilt FAISS indexes for the recommender.
SEMESTER_REGISTRY = {
    "2026-spring": {
        "key": "2026-spring",
        "label": "Spring 2026–27",
        "short_label": "Spr 26–27",
        "semester": "Spring",
        "academic_year_start": 2026,
        "courses": "courses_spring_2026-2027.csv",
        "alt_courses": "courses_autumn_2026-2027.csv",
        "prereq": "Prerequisite_spring_2026-2027.xlsx",
        "grades": [
            ("2024 Spring", "Grades2024Spring.csv"),
            ("2025 Spring", "Grades2025Spring.csv"),
        ],
        "prereg": True,
        "has_faiss": True,
        "faiss": "course_index_spring.faiss",
        "faiss_meta": "courses_metadata_spring.csv",
        "is_archive": False,
    },
    "2026-autumn": {
        "key": "2026-autumn",
        "label": "Autumn 2026–27",
        "short_label": "Aut 26–27",
        "semester": "Autumn",
        "academic_year_start": 2026,
        "courses": "courses_autumn_2026-2027.csv",
        "alt_courses": "courses_spring_2025-2026.csv",
        "prereq": "Prerequisite_2026-27.xlsx",
        "grades": [
            ("2024 Autumn", "Grades2024Autumn.csv"),
            ("2025 Autumn", "Grades2025Autumn.csv"),
        ],
        "prereg": True,
        "has_faiss": True,
        "faiss": "course_index_autumn.faiss",
        "faiss_meta": "courses_metadata_autumn.csv",
        "is_archive": False,
    },
    "2025-spring": {
        "key": "2025-spring",
        "label": "Spring 2025–26",
        "short_label": "Spr 25–26",
        "semester": "Spring",
        "academic_year_start": 2025,
        "courses": "courses_spring_2025-2026.csv",
        "alt_courses": "courses_autumn_2025-2026.csv",
        "prereq": "Prerequisite_new.xlsx",
        "grades": [
            ("2024 Spring", "Grades2024Spring.csv"),
            ("2025 Spring", "Grades2025Spring.csv"),
        ],
        "prereg": False,
        "has_faiss": False,
        "faiss": None,
        "faiss_meta": None,
        "is_archive": True,
    },
    "2025-autumn": {
        "key": "2025-autumn",
        "label": "Autumn 2025–26",
        "short_label": "Aut 25–26",
        "semester": "Autumn",
        "academic_year_start": 2025,
        "courses": "courses_autumn_2025-2026.csv",
        "alt_courses": "Autumn 2024-25 Running Courses.csv",
        "prereq": "Prerequisite.xlsx",
        "grades": [
            ("2024 Autumn", "Grades2024Autumn.csv"),
            ("2025 Autumn", "Grades2025Autumn.csv"),
        ],
        "prereg": False,
        "has_faiss": False,
        "faiss": None,
        "faiss_meta": None,
        "is_archive": True,
    },
}

_env_default_key = f"{ACADEMIC_YEAR_START}-{SEMESTER.lower()}"
DEFAULT_SEMESTER_KEY = _env_default_key if _env_default_key in SEMESTER_REGISTRY else "2026-spring"


def resolve_semester_key(raw=None, require_faiss=False):
    """Return a valid key from SEMESTER_REGISTRY, falling back to DEFAULT_SEMESTER_KEY."""
    key = str(raw or "").strip().lower()
    if key in SEMESTER_REGISTRY:
        if not require_faiss or SEMESTER_REGISTRY[key].get("has_faiss"):
            return key
    if require_faiss and not SEMESTER_REGISTRY[DEFAULT_SEMESTER_KEY].get("has_faiss"):
        return next((k for k, v in SEMESTER_REGISTRY.items() if v.get("has_faiss")), "2026-spring")
    return DEFAULT_SEMESTER_KEY


def get_semester_config(sem_key=None):
    return SEMESTER_REGISTRY[resolve_semester_key(sem_key)]


def list_semesters(require_faiss=False):
    out = []
    for k, cfg in SEMESTER_REGISTRY.items():
        if require_faiss and not cfg.get("has_faiss"):
            continue
        out.append({
            "key": k,
            "label": cfg["label"],
            "short_label": cfg["short_label"],
            "semester": cfg["semester"],
            "academic_year_start": cfg["academic_year_start"],
            "is_archive": bool(cfg["is_archive"]),
            "has_faiss": bool(cfg["has_faiss"]),
            "is_default": k == DEFAULT_SEMESTER_KEY,
        })
    return out


# Pre-registration
PREREG_MODE = True
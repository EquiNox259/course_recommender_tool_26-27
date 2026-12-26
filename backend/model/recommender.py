import os
import json
import pickle
import traceback
from contextlib import contextmanager
import numpy as np
import pandas as pd
import faiss
import re
from sentence_transformers import SentenceTransformer
from model.people_score import clean_student_course_string
from config import (
    MODEL_ASSETS_DIR, MODEL_DATA_DIR, RUNNING_COURSES_PATH, RUNNING_COURSES_PATH_ALT,
    CORE_COURSES_PATH, MINOR_COURSES_PATH, SEMESTER, year_of_study,
    DEFAULT_SEMESTER_KEY, SEMESTER_REGISTRY, resolve_semester_key,
)
from model.llm_service import LLMService
from departments import resolve_department_prefixes, resolve_minor_branches, DEPT_CODE_TO_NAME, LEGACY_DEPT_NAMES, canonical_department
import eligibility.rules as _rules
import time


MODEL_PATH = os.path.join(MODEL_ASSETS_DIR, "course_encoder_new")

if SEMESTER.lower() == 'autumn':
    FAISS_INDEX_PATH = os.path.join(MODEL_DATA_DIR, "course_index_autumn.faiss")
    COURSE_META_PATH = os.path.join(MODEL_DATA_DIR, "courses_metadata_autumn.csv")
else:
    FAISS_INDEX_PATH = os.path.join(MODEL_DATA_DIR, "course_index_spring.faiss")
    COURSE_META_PATH = os.path.join(MODEL_DATA_DIR, "courses_metadata_spring.csv")

# Load the people score matrix asset globally when the server boots up
PEOPLE_SCORE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "people_score_matrix.pkl")
# Department name -> primary course prefix. Built from the shared abbreviation table in
# departments.py (current ASC names); the older / dropdown spellings stay as aliases.
DEPARTMENT_TO_CODE = {}
for _code, _name in DEPT_CODE_TO_NAME.items():
    if _code in ("ESE", "IEOR", "MEMS", "HSS", "DEP", "IDC", "MG", "GS"):
        continue            # alternative spellings, not the primary prefix
    DEPARTMENT_TO_CODE.setdefault(_name, _code)
for _old, _cur in LEGACY_DEPT_NAMES.items():
    if _cur in DEPARTMENT_TO_CODE:
        DEPARTMENT_TO_CODE.setdefault(_old, DEPARTMENT_TO_CODE[_cur])

CODE_TO_DEPT: dict = dict(DEPT_CODE_TO_NAME)

# ── Comprehensive remark-abbreviation → full department name ──────────────
_DEPT_TO_ABBREVS: dict = {}
for _abbr, _full in CODE_TO_DEPT.items():
    _DEPT_TO_ABBREVS.setdefault(_full, set()).add(_abbr)


def _sentence_applies(sentence: str, student_dept: str) -> bool:
    s = sentence.strip()
    positive = set(re.findall(r'\b([A-Z]{2,6})\s+students\b', s)) & set(CODE_TO_DEPT)
    negated  = set(re.findall(r'[Nn]on-([A-Z]{2,6})', s)) & set(CODE_TO_DEPT)
    positive -= negated
    if not positive and not negated:
        return True
    student_abbrevs = _DEPT_TO_ABBREVS.get(student_dept)
    if not student_abbrevs:
        return True
    if negated and not positive:
        return not bool(student_abbrevs & negated)
    if positive and not negated:
        return bool(student_abbrevs & positive)
    return True


def parse_minor_remark(remark: str, course_hist: list, department: str = '') -> dict:
    out = {'prereq_unmet': None, 'warning': None, 'note': None}
    if not remark or str(remark).strip().lower() in ('nan', 'none', ''):
        return out
    remark = str(remark).strip()

    sentences = re.split(r'(?<=\.)\s+', remark)
    kept = [s for s in sentences if _sentence_applies(s, department)]
    if not kept:
        return out
    remark = ' '.join(kept)
    rl = remark.lower()

    prereq_m = re.search(
        r'([A-Z]{2,3}\s?\d{3,4})\s+(?:is\s+(?:a\s+)?)?(?:mandatory\s+)?prerequisite\s+for'
        r'|must\s+(?:first\s+)?complete\s+([A-Z]{2,3}\s?\d{3,4})\s+before'
        r'|([A-Z]{2,3}\s?\d{3,4})\s+is\s+(?:a\s+)?pre-?req(?:uisite)?',
        remark, re.IGNORECASE
    )
    if prereq_m:
        codes = re.findall(r'[A-Z]{2,3}\s?\d{3,4}', prereq_m.group(0))
        norm_hist = {c.replace(' ', '').upper() for c in course_hist}
        missing = [c for c in codes if c.replace(' ', '').upper() not in norm_hist]
        if missing:
            out['prereq_unmet'] = f"Minor requirement not met. Complete {', '.join(missing)} first"
        out['note'] = remark
        return out

    if re.search(r'cannot\s+be\s+counted|not\s+be\s+counted|excluded|not\s+allowed|cannot\s+count|will\s+not\s+count', rl):
        out['warning'] = remark
        return out

    out['note'] = remark
    return out


def _flatten_minor_remark(parsed: dict) -> str:
    """Collapse the classified remark back to a single display string,
    prioritising the most actionable message. Keeps the existing
    frontend contract (c.minor_remark as a plain string) unchanged."""
    return parsed.get('prereq_unmet') or parsed.get('warning') or parsed.get('note') or ''

DEPT_TO_DIC = {
    "AE": "AE 103",
    "CE": "CE 103",
    "CL": "CL 102",
    "CH": "CH 105",
    "CS": "CS 108",
    "EE": "EE 103",
    "EN": "EN 110",
    "ES": "ES 101",
    "IE": "IE 101",
    "GP": "GP 101",
    "MA": "MA 105",
    "ME": "ME 103",
    "MM": "MM 105",
    "PH": "PH 110",
}

try:
    with open(PEOPLE_SCORE_PATH, "rb") as f:
        semester = SEMESTER.lower()
        ps_matrix_data = pickle.load(f)
        department_popularity = ps_matrix_data["external_popularity"]
    print("[SUCCESS] Loaded People Score similarity matrix asset.")
except Exception as e:
    print(f"[WARNING] Could not load People Score matrix: {e}")
    ps_matrix_data = None
    department_popularity = None

model = SentenceTransformer(MODEL_PATH)
index = faiss.read_index(FAISS_INDEX_PATH)

def extract_department(course_code):
    code = re.sub(r'\s+', '', str(course_code)).upper()
    m = re.match(r'^([A-Z]+)\d+', code)
    return m.group(1) if m else None

df_minor_courses = pd.read_csv(MINOR_COURSES_PATH)
df_minor_courses["Branch"] = (
    df_minor_courses["Branch"]
    .astype(str)
    .str.strip()
)
df_minor_courses["Course Code"] = (
    df_minor_courses["Course Code"]
    .astype(str)
    .str.strip()
    .str.upper()
)
minor_lookup = (
    df_minor_courses
    .groupby("Branch")["Course Code"]
    .apply(lambda x: set(x.str.strip().str.upper()))
    .to_dict()
)

minor_type_lookup = (
    df_minor_courses
    .assign(Type=df_minor_courses["Type"].fillna("").astype(str).str.strip())
    .groupby("Branch")
    .apply(lambda g: dict(zip(g["Course Code"], g["Type"])))
    .to_dict()
)

all_minor_courses = set(
    df_minor_courses["Course Code"]
    .dropna()
    .astype(str)
    .str.strip()
    .str.upper()
)

minor_remark_lookup = (
    df_minor_courses
    .assign(
        **{
            "Course Code": df_minor_courses["Course Code"]
                .astype(str)
                .str.strip()
                .str.upper(),
            "Remarks": df_minor_courses["Remarks"]
                .fillna("")
                .astype(str)
                .str.strip()
        }
    )
    .groupby("Branch")
    .apply(lambda g: dict(zip(g["Course Code"], g["Remarks"])))
    .to_dict()
)
df_courses = pd.read_csv(COURSE_META_PATH)

df_courses.columns = (
    df_courses.columns
    .str.replace(r'^\ufeff', '', regex=True)
    .str.strip()
)
column_mapping = {
    "code": "Course Code",
    "course code": "Course Code",
    "Course code": "Course Code",
    "COURSE CODE": "Course Code",
    "description": "Description",
    "course description": "Description",
    "Course description": "Description"
}

df_courses.rename(columns=column_mapping, inplace=True)

df_courses["Department"] = df_courses["Course Code"].apply(extract_department)

df_courses["Course Code"] = (
    df_courses["Course Code"]
    .astype(str)
    .str.strip()
    .str.upper()
)

df_core = pd.read_csv(CORE_COURSES_PATH)

core_course_codes = set(
    df_core["Course Code"]
    .dropna()
    .astype(str)
    .str.strip()
    .str.upper()
)

description_lookup = (
    df_courses
    .set_index("Course Code")["Description"]
    .fillna("")
    .to_dict()
)

_UG_LEVELS = {100, 200, 300, 400}
_PG_LEVELS = {600, 700, 800}

def _course_level_info(course_code):
    """Return (kind, level): kind is 'UG', 'PG' or 'BOTH'; level is the hundreds value or None.
    - 1xx-4xx  -> UG;  6xx-8xx -> PG
    - 4-digit codes (e.g. CE 3618, AE 6104) -> PG with no hundred-level (they are not 600/700/800-level courses)
    - everything else (5xx, GNRS02, ...) can't be classified -> BOTH (UG and PG)"""
    m = re.search(r'(\d+)', str(course_code))
    if not m:
        return ('BOTH', None)
    digits = m.group(1)
    if len(digits) >= 4:
        return ('PG', None)
    lvl = (int(digits) // 100) * 100
    if lvl in _UG_LEVELS:
        return ('UG', lvl)
    if lvl in _PG_LEVELS:
        return ('PG', lvl)
    return ('BOTH', lvl if lvl else None)

def _extract_course_level(course_code):
    return _course_level_info(course_code)[1]

def _level_matches(course_code, requested_levels):
    req = {int(x) for x in requested_levels if x is not None}
    if not req:
        return True
    kind, lvl = _course_level_info(course_code)
    if lvl is not None and lvl in req:
        return True
    asks_ug = _UG_LEVELS <= req
    asks_pg = _PG_LEVELS <= req
    if kind == 'BOTH':
        return asks_ug or asks_pg
    if kind == 'PG' and lvl is None:          # 4-digit PG codes: only match a general "PG" request, not "600-level"
        return asks_pg
    return False


def _parse_credit_val(val):
    if pd.isna(val):
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


# ── Deterministic query parsing (slots / course codes) ────────────────────────
# The LLM intent parser is not reliable for these, so we parse them ourselves as well.
_SLOT_TOKEN = r'(?:1[0-2]|[1-9])[A-C]?|X[123ABE]?|XE|L[1-6X]'
_SLOT_TOKEN_NEG = r'(?!\s*(?:credits?|cr\b|level|hours?|hrs?\b|%))'
_SLOT_LIST_RE = re.compile(
    r'\bslots?\s*[:\-]?\s*((?:%s)%s(?:\s*(?:,|/|&|\+|\band\b|\bor\b)\s*(?:%s)%s)*)(?![A-Za-z0-9])'
    % (_SLOT_TOKEN, _SLOT_TOKEN_NEG, _SLOT_TOKEN, _SLOT_TOKEN_NEG), re.I)
_SLOT_EXCL_CUE = re.compile(
    r'(?:\bno\b|\bnot\b|\bavoid(?:ing)?\b|\bexcept\b|\bexclud(?:e|ing)\b|\bwithout\b|\bother than\b|\bskip\b)[^.;]{0,20}$', re.I)

def _norm_slot_token(s):
    return re.sub(r'^SLOTS?', '', str(s).replace(' ', '').upper()).strip()

def _parse_slots_from_query(query):
    """Return (include_slots, exclude_slots) found in phrases like 'slot 6', 'slots 5 or 6', 'not in slot 1'."""
    inc, exc = [], []
    q = str(query or '')
    for m in _SLOT_LIST_RE.finditer(q):
        toks = [_norm_slot_token(t) for t in re.split(r'\s*(?:,|/|&|\+|\band\b|\bor\b)\s*', m.group(1), flags=re.I) if t.strip()]
        target = exc if _SLOT_EXCL_CUE.search(q[max(0, m.start() - 30):m.start()]) else inc
        for t in toks:
            if t and t not in target:
                target.append(t)
    return inc, exc

_EXCL_CODE_CUE = re.compile(
    r'(?:\b(?:NO|NOT|EXCEPT|EXCLUDING|EXCLUDE|WITHOUT|AVOID|SKIP|BESIDES)\b|\bOTHER THAN\b)\s+(?:(?:COURSES?|CODES?)\s+)?'
    r'(?:[A-Z]{2,4}[\s\-_]?\d{3,4}[A-Z]?\s*(?:,|/|&|\bAND\b|\bOR\b)?\s*)*$')
_CODE_RE = re.compile(r'\b([A-Z]{2,4})[\s\-_]?(\d{3,4})([A-Z]?)\b')

_CODE_ALIASES = {'MEMS': 'MM', 'ESE': 'ES', 'IEOR': 'IE'}

def _query_with_dept_codes(query):
    """Upper-cased query with full department names replaced by their course prefix."""
    temp = str(query or '').upper()
    for full_name, code in sorted(DEPARTMENT_TO_CODE.items(), key=lambda kv: -len(kv[0])):
        temp = temp.replace(full_name.upper(), code)
    for code, full_name in sorted(CODE_TO_DEPT.items(), key=lambda kv: -len(kv[1])):
        temp = temp.replace(full_name.upper(), _CODE_ALIASES.get(code, code))
    return temp

def _extract_exact_codes(query):
    """Course codes the user named (e.g. 'CS 747', 'cs747', 'MEMS 210'), minus ones they asked to exclude."""
    if not query:
        return []
    temp = _query_with_dept_codes(query)
    found = []
    for m in _CODE_RE.finditer(temp):
        if _EXCL_CODE_CUE.search(temp[max(0, m.start() - 60):m.start() + 0].rstrip() + ' '):
            continue
        norm = f"{_CODE_ALIASES.get(m.group(1), m.group(1))}{m.group(2)}{m.group(3)}"
        if norm not in found:
            found.append(norm)
    return found

_QUERY_FILLER = {
    'a','an','the','of','for','to','me','my','i','is','are','was','be','can','could','would','will','do','does','am',
    'show','give','tell','list','find','get','about','info','information','details','detail','regarding','on','in',
    'course','courses','class','classes','please','pls','what','whats','which','how','take','taking','offered','offer',
    'available','eligible','eligibility','check','whether','if','and','or','with','also','this','that','these','those',
    'it','its','there','any','some','want','need','know','see','look','looking','search','semester','sem'}

def _is_code_only_query(query, codes):
    if not codes:
        return False
    t = _CODE_RE.sub(' ', _query_with_dept_codes(query)).lower()
    t = re.sub(r"(?:would|'d|\bi)\s+like(?:\s+to)?|\blike\s+to\b", ' ', t)    # "I'd like to take CS 747" is not a similarity query
    words = re.findall(r"[a-z]+", t)
    return not [w for w in words if w not in _QUERY_FILLER]

def _slot_parts(label):
    from eligibility.rules import SLOT_COMPOSITE
    lab = _norm_slot_token(label)
    if lab == 'X':                      # slot-group X = X1-X3 (Wed pm), XA (Wed 5:05 pm), XB (Fri 5:05 pm), XE (Mon 8 am)
        return {'X1', 'X2', 'X3', 'XA', 'XB', 'XE'}
    return set(SLOT_COMPOSITE[lab]) if lab in SLOT_COMPOSITE else {lab}

def _slot_is(label, requested):
    """'Slot 6' means 6 / 6A / 6B exactly -- not every slot that merely overlaps it in time (e.g. lab slot L5)."""
    lab, req = _norm_slot_token(label), _norm_slot_token(requested)
    return lab == req or bool(_slot_parts(lab) & _slot_parts(req))


_DAY_RE = r'(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?)s?'
_DAY_LIST_RE = r'%s(?:\s*(?:,|/|&|\band\b|\bor\b)\s*%s)*' % (_DAY_RE, _DAY_RE)
_NEG_CUE = r'(?:\bno\b|\bnothing\b|\bnot\b|\bavoid(?:ing)?\b|\bwithout\b|\bexcept\b|\bexcluding\b|\bskip\b|\bother than\b)'
_DAY_EXCL_RE = re.compile(_NEG_CUE + r'\s+(?:any\s+)?(?:classes\s+|lectures\s+|courses\s+)?(?:on\s+)?(' + _DAY_LIST_RE + r')', re.I)
_DAY_FREE_RE = re.compile(r'(?:\bfree\s+on\s+|\boff\s+on\s+)(' + _DAY_LIST_RE + r')|(' + _DAY_LIST_RE + r')\s+(?:off|free)\b', re.I)
_DAY_ONLY_RE = re.compile(r'\b(?:only|just)\s+(?:on\s+)?(' + _DAY_LIST_RE + r')', re.I)
_DAY_INC_RE = re.compile(r'\b(?:on|having|with|has|have)\s+(?:classes\s+(?:on\s+)?)?(' + _DAY_LIST_RE + r')', re.I)

def _day_tokens(text):
    out = []
    for w in re.findall(r'[A-Za-z]+', str(text)):
        d = w[:3].upper()
        if d in ('MON', 'TUE', 'WED', 'THU', 'FRI') and d not in out:
            out.append(d)
    return out

def _parse_days_from_query(query):
    """Return (exclude_days, include_days, only_days) found in phrases like 'no Friday classes',
    'free on Mondays', 'only Tue/Thu', 'courses on Monday'."""
    q = str(query or '')
    exc, only, inc = [], [], []
    spans = []
    for m in _DAY_EXCL_RE.finditer(q):
        exc += [d for d in _day_tokens(m.group(1)) if d not in exc]; spans.append(m.span(1))
    for m in _DAY_FREE_RE.finditer(q):
        g = m.group(1) or m.group(2)
        exc += [d for d in _day_tokens(g) if d not in exc]; spans.append(m.span(1) if m.group(1) else m.span(2))
    for m in _DAY_ONLY_RE.finditer(q):
        only += [d for d in _day_tokens(m.group(1)) if d not in only]; spans.append(m.span(1))
    for m in _DAY_INC_RE.finditer(q):
        if any(a <= m.start(1) < b for a, b in spans):
            continue                      # already consumed as exclusion / only
        # 'no classes on Monday' style negation just before the cue
        if re.search(_NEG_CUE + r'\s*(?:\w+\s+){0,2}$', q[max(0, m.start()-25):m.start()], re.I):
            continue
        inc += [d for d in _day_tokens(m.group(1)) if d not in inc]
    return exc, inc, only

_TIME_TOKEN = r'(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?'
_EARLY_RE = re.compile(_NEG_CUE + r'\s+(?:any\s+)?(?:8\s*(?:am|a\.m\.)|8:00|8:30|early[\s-]*morning|morning\s+8)', re.I)
_EVENING_RE = re.compile(_NEG_CUE + r'\s+(?:any\s+)?(?:evening|late(?:\s+evening)?|5\s*pm|5:00\s*pm|after[\s-]*5(?:\s*pm)?)\b', re.I)
_BEFORE_RE = re.compile(_NEG_CUE + r'\s+(?:any\s+)?(?:classes\s+|lectures\s+|slots\s+)?(?:before|earlier\s+than)\s+' + _TIME_TOKEN, re.I)
_AFTER_RE = re.compile(_NEG_CUE + r'\s+(?:any\s+)?(?:classes\s+|lectures\s+|slots\s+)?(?:after|later\s+than)\s+' + _TIME_TOKEN, re.I)

def _to_minutes(h, mnt, ap):
    h = int(h); mnt = int(mnt or 0)
    ap = (ap or '').lower().replace('.', '')
    if ap == 'pm' and h < 12: h += 12
    elif ap == 'am' and h == 12: h = 0
    elif not ap and 1 <= h <= 7: h += 12     # "after 5" -> 5 pm, "before 9" -> 9 am
    return h * 60 + mnt

def _slots_by_time(start_before=None, end_after=None):
    """Atomic timetable slots that have a meeting starting before / ending after the given minute of day."""
    from eligibility.rules import SLOT_MEETINGS, SLOT_COMPOSITE
    out = []
    for tok, meetings in SLOT_MEETINGS.items():
        if tok in SLOT_COMPOSITE:
            continue
        for mt in meetings:
            if (start_before is not None and mt[1] < start_before) or (end_after is not None and mt[2] > end_after):
                out.append(tok); break
    return out

def _parse_time_exclusions(query):
    """Slots to exclude for phrases like 'no 8am', 'no early morning', 'no evening', 'no classes before 10', 'nothing after 4 pm'."""
    q = str(query or '')
    exc = []
    def add(slots):
        for t in slots:
            if t not in exc:
                exc.append(t)
    if _EARLY_RE.search(q):
        add(_slots_by_time(start_before=9 * 60))
    if _EVENING_RE.search(q):
        add(_slots_by_time(end_after=17 * 60))
    for m in _BEFORE_RE.finditer(q):
        add(_slots_by_time(start_before=_to_minutes(*m.groups())))
    for m in _AFTER_RE.finditer(q):
        add(_slots_by_time(end_after=_to_minutes(*m.groups())))
    return exc

# ── Course type ─────────────────────────────────────────────────────────────
def _canon_course_type(raw):
    t = str(raw or '').strip().lower()
    if t.startswith('theory'): return 'theory'
    if t.startswith('lab'): return 'lab'
    if 'project' in t: return 'project'
    if 'seminar' in t: return 'seminar'
    if 'non' in t and 'credit' in t: return 'non-credit'
    return t

def _norm_type_list(vals):
    out = []
    for v in (vals or []):
        c = _canon_course_type(v)
        if c and c not in out:
            out.append(c)
    return out

def _course_type_set(course_code, raw_type):
    """Canonical types of a course. A course that has a lab slot (L1-L6, LX) counts as 'lab' too,
    even if it is typed Theory."""
    types = {_canon_course_type(raw_type)}
    from eligibility.rules import course_divisions
    code_norm = str(course_code).replace(" ", "").upper().strip()
    for d in course_divisions.get(code_norm, []):
        labels = d.get("slot_labels") or ([d["slot_num"]] if d.get("slot_num") else [])
        if any(str(l).upper().startswith('L') for l in labels):
            types.add('lab')
            break
    return types


# ── Semester duration (full / first half / second half) ──────────────────────
_DUR_PHRASE_RE = re.compile(
    r"(?P<neg>%s\s+(?:any\s+)?)?"
    r"(?:(?P<which>first|second|1st|2nd)[\s-]*half(?:[\s-]*sem(?:ester)?s?)?"
    r"|(?P<kind>half|full)[\s-]*sem(?:ester)?s?)\b" % _NEG_CUE, re.I)
_DUR_KW_RE = re.compile(r"^\s*(?:(?:first|second|1st|2nd)[\s-]*half|(?:half|full)[\s-]*sem(?:ester)?s?)(?:\s+courses?)?\s*$", re.I)

def _parse_duration_from_query(query):
    """Return the set of wanted durations among {'full','first','second'}, or None if the query
    doesn't mention any. 'half semester' = first or second half; negations ('no half sem') are honoured."""
    q = str(query or "")
    pos, neg = set(), set()
    found = False
    for m in _DUR_PHRASE_RE.finditer(q):
        found = True
        if m.group('which'):
            vals = {'first'} if m.group('which').lower() in ('first', '1st') else {'second'}
        elif m.group('kind').lower() == 'full':
            vals = {'full'}
        else:
            vals = {'first', 'second'}
        (neg if m.group('neg') else pos).update(vals)
    if not found:
        return None
    want = (pos or {'full', 'first', 'second'}) - neg
    if want == {'full', 'first', 'second'}:
        return None
    return want

def _course_durations(course_code):
    """Durations a course runs in: {'full'}, {'first'}, {'second'} or {'first','second'} (halves differ / unknown)."""
    from eligibility.rules import half_semester_map
    h = half_semester_map.get(str(course_code).replace(' ', '').upper().strip())
    if h is None:
        return {'full'}
    if h == 'first':
        return {'first'}
    if h == 'second':
        return {'second'}
    return {'first', 'second'}


def _norm_schedule_filters(include_slots=None, exclude_slots=None, exclude_days=None, include_days=None, only_days=None):
    from eligibility.rules import _DAY
    daynums = lambda L: {_DAY[d.strip().upper()[:3]] for d in (L or []) if d.strip().upper()[:3] in _DAY}
    return (
        {_norm_slot_token(s) for s in (include_slots or []) if _norm_slot_token(s)},
        {_norm_slot_token(s) for s in (exclude_slots or []) if _norm_slot_token(s)},
        daynums(exclude_days), daynums(include_days), daynums(only_days),
    )

def _division_fits(d, inc_norm, exc_norm, exc_day_nums, inc_day_nums, only_day_nums):
    """Does one division (a dict from course_divisions) satisfy the slot / day filters?"""
    from eligibility.rules import _slot_meetings, slots_clash
    labels = d.get("slot_labels") or ([d["slot_num"]] if d.get("slot_num") else [])
    if inc_norm:
        if not any(any(_slot_is(lab, req) for req in inc_norm) for lab in labels):
            return False
    if exc_norm:
        if any(any(slots_clash(lab, bad) or lab.upper() == bad or _slot_is(lab, bad) for bad in exc_norm) for lab in labels):
            return False
    if exc_day_nums or inc_day_nums or only_day_nums:
        days_used = {mt[0] for lab in labels for mt in _slot_meetings(lab)}
        if exc_day_nums and days_used & exc_day_nums:
            return False
        if inc_day_nums and not (days_used & inc_day_nums):
            return False
        if only_day_nums and (not days_used or days_used - only_day_nums):
            return False
    return True

# ── Instructor filters ───────────────────────────────────────────────────────
# The Instructor column looks like "A (Instructor); B (Assistant)" or "C (C)". Only people who
# are not listed as Assistant count as the course's instructors.
_TITLE_WORDS = {"prof", "professor", "dr", "mr", "mrs", "ms", "sir", "madam", "shri", "sri", "smt"}
_STAFF_RE = re.compile(r"^(.*?)\s*\(([^)]*)\)\s*$")

def _name_tokens(s):
    s = re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower())
    return [t for t in s.split() if t not in _TITLE_WORDS]

def division_instructors(d):
    """Names of the instructors (not assistants) of one division dict."""
    raw = str((d or {}).get("instructor", "") or "")
    out = []
    for part in raw.split(";"):
        part = part.strip()
        if not part or part.upper() == "N/A" or part.lower() == "nan":
            continue
        m = _STAFF_RE.match(part)
        name, role = (m.group(1).strip(), m.group(2).strip().lower()) if m else (part, "instructor")
        name = name.lstrip("-\u2013 ").strip()
        if role != "assistant" and name:
            out.append(name)
    return out

def instructor_name_matches(query_name, staff_name, fuzzy=False):
    """True if every word of query_name matches a distinct word of staff_name.
    Strict mode: exact word or a prefix (>=3 letters); initials (P = Pradeep) may fill in the remaining
    words but never carry a match on their own. fuzzy=True also allows a close spelling (>=5 letters)."""
    import difflib
    qt, st = _name_tokens(query_name), _name_tokens(staff_name)
    if not qt or not st:
        return False
    used, anchored, pending = set(), False, []
    for q in qt:
        hit = None
        for i, t in enumerate(st):
            if i in used or len(q) < 2 or len(t) < 2:
                continue
            if t == q or (len(q) >= 3 and t.startswith(q)) or \
               (fuzzy and len(q) >= 5 and len(t) >= 5 and difflib.SequenceMatcher(None, q, t).ratio() >= 0.86):
                hit = i
                break
        if hit is None:
            pending.append(q)
        else:
            used.add(hit)
            anchored = True
    if not anchored:
        return False
    for q in pending:                      # initials: 'P' ~ 'Pradeep', 'Pradeep' ~ 'P'
        hit = next((i for i, t in enumerate(st) if i not in used and
                    ((len(q) == 1 and t[0] == q) or (len(t) == 1 and q[0] == t))), None)
        if hit is None:
            return False
        used.add(hit)
    return True

_INSTR_CATALOGUE = {}
_INSTR_RESOLVE_CACHE = {}

def _catalogue_staff():
    """Every distinct instructor name (whitespace-normalised) teaching in this semester's CSV."""
    if not _INSTR_CATALOGUE:
        from eligibility.rules import course_divisions
        for divs in course_divisions.values():
            for d in divs:
                for n in division_instructors(d):
                    _INSTR_CATALOGUE[" ".join(n.split())] = True
    return list(_INSTR_CATALOGUE)

def resolve_instructor(query_name):
    """Catalogue names that the typed name refers to. Exact/prefix matches win; a close-spelling
    match is used only when nothing matches exactly (so 'Sunthar' never turns into 'Suthar')."""
    key = " ".join(_name_tokens(query_name))
    if key not in _INSTR_RESOLVE_CACHE:
        names = _catalogue_staff()
        hits = frozenset(n for n in names if instructor_name_matches(query_name, n))
        if not hits:
            hits = frozenset(n for n in names if instructor_name_matches(query_name, n, fuzzy=True))
        _INSTR_RESOLVE_CACHE[key] = hits
    return _INSTR_RESOLVE_CACHE[key]

def _clean_name_list(names):
    return [str(n).strip() for n in (names or []) if n and str(n).strip()]

def instructor_fits(d, include_instructors=None, exclude_instructors=None):
    """Does this division's instructor list satisfy the include / exclude instructor filters?"""
    inc, exc = _clean_name_list(include_instructors), _clean_name_list(exclude_instructors)
    if not inc and not exc:
        return True
    staff = {" ".join(n.split()) for n in division_instructors(d)}
    if inc and not any(staff & resolve_instructor(q) for q in inc):
        return False
    if exc and any(staff & resolve_instructor(q) for q in exc):
        return False
    return True

def instructor_known(query_name):
    """Is there any instructor in this semester's catalogue that the typed name refers to?"""
    return bool(resolve_instructor(query_name))

_INSTR_STOP = {"and", "or", "in", "on", "for", "with", "who", "that", "which", "courses", "course", "classes",
               "class", "slot", "slots", "from", "at", "to", "of", "the", "a", "an", "not", "no", "but", "also",
               "please", "easy", "grading", "credits", "credit", "minor", "labs", "lab", "offered", "taught",
               "teaches", "teaching", "by", "except", "excluding", "other", "than", "only", "preferably"}
_INSTR_EXC_RE = re.compile(
    r"(?:\b(?:not|never|nothing|n't)\s+(?:be\s+)?(?:taught|taken|handled|given)\s+by|\bavoid(?:ing)?(?:\s+courses)?(?:\s+(?:by|taught\s+by|with))?|"
    r"\bexcept(?:ing)?(?:\s+(?:those\s+)?(?:by|taught\s+by))?|\bexcluding(?:\s+(?:by|taught\s+by))?|\bother\s+than|\bwithout)\s+"
    r"((?:(?:prof(?:essor)?|dr|mr|ms|mrs)\.?\s+)?[A-Za-z.\-']+(?:\s+[A-Za-z.\-']+){0,3})", re.I)
_INSTR_INC_RE = re.compile(
    r"(?:\btaught\s+by|\bby\s+(?:prof(?:essor)?|dr)\.?|\bwith\s+(?:prof(?:essor)?|dr)\.?|\b(?:prof(?:essor)?|dr)\.?|\binstructor\s+(?:is|named)?|\bunder)\s+"
    r"([A-Za-z.\-']+(?:\s+[A-Za-z.\-']+){0,3})", re.I)

def _trim_instr_name(raw):
    words = []
    for w in str(raw).replace("'s", "").split():
        wl = w.strip(".,;:'-").lower()
        if not wl or wl in _INSTR_STOP:
            break
        words.append(w.strip(".,;:"))
    return " ".join(words)

def _scan_names(regex, q, skip=None):
    """All names after a cue; scanning resumes right after each trimmed name so 'prof A or prof B' yields both."""
    out, pos = [], 0
    while True:
        m = regex.search(q, pos)
        if not m:
            return out
        raw = m.group(1)
        n = _trim_instr_name(raw)
        end = m.start(1) + (len(raw) if not n else raw.lower().find(n.split()[-1].lower()) + len(n.split()[-1]))
        pos = max(end, m.end(0) if not n else end)
        if n and not (skip and skip(m)):
            out.append(n)

def _parse_instructors_from_query(query):
    """Fallback when the LLM gave no instructor names: find 'taught by X', 'prof X', 'avoid prof Y'.
    A name is only accepted if it refers to somebody who teaches this semester."""
    q = str(query or "")
    exc = [n for n in _scan_names(_INSTR_EXC_RE, q) if instructor_known(n)]
    exc_spans = [m.span() for m in _INSTR_EXC_RE.finditer(q)]
    def _skip(m):
        if any(a <= m.start() < b or a < m.end() <= b for a, b in exc_spans):
            return True
        return bool(re.search(r"(?:\bnot|\bnever|\bno|n't|\bavoid|\bexcept|\bexcluding|\bwithout|\bthan)\s+(?:\w+\s+){0,2}$",
                              q[max(0, m.start() - 30):m.start()], re.I))
    inc = [n for n in _scan_names(_INSTR_INC_RE, q, _skip) if instructor_known(n)]
    exc = list(dict.fromkeys(exc))
    inc = [n for n in dict.fromkeys(inc) if n not in exc]
    return inc, exc

def division_matches_filters(d, filt):
    """Used by the eligibility step to open a card on the division that satisfies the query's slot/day/instructor filters.
    filt is the 'division_filter' dict attached to each recommended course."""
    if not filt:
        return True
    f = _norm_schedule_filters(filt.get("include_slots"), filt.get("exclude_slots"), filt.get("exclude_days"),
                               filt.get("include_days"), filt.get("only_days"))
    return _division_fits(d, *f) and instructor_fits(d, filt.get("include_instructors"), filt.get("exclude_instructors"))

def _course_matches_schedule_filters(course_code, include_slots, exclude_slots, exclude_days, include_days=None, only_days=None,
                                     include_instructors=None, exclude_instructors=None):
    from eligibility.rules import course_divisions
    code_norm = str(course_code).replace(" ", "").upper().strip()
    divs = course_divisions.get(code_norm, [])
    if not divs:
        return not (include_slots or include_days or only_days or include_instructors)
    f = _norm_schedule_filters(include_slots, exclude_slots, exclude_days, include_days, only_days)
    return any(_division_fits(d, *f) and instructor_fits(d, include_instructors, exclude_instructors) for d in divs)


def build_candidate_pool(student_history=None,
                         include_departments=None,
                         exclude_departments=None,
                         exclude_courses=None,
                         minor=None,
                         degree=None,
                         department=None,
                         common_only=False,
                         credits_exact=None,
                         credits_min=None,
                         credits_max=None,
                         course_levels=None,
                         include_slots=None,
                         exclude_slots=None,
                         exclude_days=None,
                         course_type=None,
                         include_days=None,
                         only_days=None,
                         course_types=None,
                         exclude_course_types=None,
                         durations=None,
                         include_instructors=None,
                         exclude_instructors=None,
                         ):
    if student_history is None:
        student_history = []

    own_core_codes = set()
    if department and degree:
        dept_core = df_core[
            (df_core['Branch'] == department) &
            (df_core['Degree'] == degree)
        ]
        own_core_codes = {
            str(c).strip().upper()
            for c in dept_core['Course Code']
            if pd.notna(c)
        }

    exclusions = own_core_codes.union(
        {
            str(c).strip().upper()
            for c in student_history
            if c
        }
    )

    minor = set(resolve_minor_branches(minor))
    include_departments = resolve_department_prefixes(include_departments)
    exclude_departments = resolve_department_prefixes(exclude_departments)
    exclude_courses = {
        c.strip().upper().replace(" ", "")
        for c in (exclude_courses or [])
    }
    pool = df_courses[
        ~df_courses["Course Code"]
        .astype(str)
        .str.strip()
        .str.upper()
        .isin(exclusions)
    ].copy()

    # Include department filter (extract prefix ignoring spaces e.g. "SOM" from "SOM101")
    if include_departments:
        pool = pool[
            pool["Course Code"]
            .str.extract(r'^([A-Za-z]+)', expand=False)
            .str.upper()
            .isin(include_departments)
        ]
    # Exclude department filter
    if exclude_departments:
        pool = pool[
            ~pool["Course Code"]
            .str.extract(r'^([A-Za-z]+)', expand=False)
            .str.upper()
            .isin(exclude_departments)
        ]

    # Exclude individual courses
    if exclude_courses:
        pool = pool[
            ~pool["Course Code"]
            .str.replace(" ", "", regex=False)
            .str.upper()
            .isin(exclude_courses)
        ]
    if minor:
        if common_only and len(minor) >= 2:
            allowed_courses = None
            for m in minor:
                courses_for_m = minor_lookup.get(m, set())
                courses_for_m_norm = {c.replace(" ", "").upper() for c in courses_for_m if c}
                if allowed_courses is None:
                    allowed_courses = courses_for_m_norm
                else:
                    allowed_courses &= courses_for_m_norm
            if allowed_courses is None:
                allowed_courses = set()
        else:
            allowed_courses_raw = set()
            for m in minor:
                allowed_courses_raw |= minor_lookup.get(m, set())
            allowed_courses = {
                c.replace(" ", "").upper()
                for c in allowed_courses_raw
                if c
            }

        pool = pool[
            pool["Course Code"]
            .astype(str)
            .str.replace(" ", "", regex=False)
            .str.upper()
            .isin(allowed_courses)
        ]

    # Credit filters (exact / min / max)
    if (credits_exact or credits_min is not None or credits_max is not None) and "Credits" in pool.columns:
        cred_series = pool["Credits"].apply(_parse_credit_val)
        mask = cred_series.notna()
        if credits_exact:
            exact_set = {int(c) for c in credits_exact if c is not None}
            mask &= cred_series.isin(exact_set)
        if credits_min is not None:
            mask &= (cred_series >= int(credits_min))
        if credits_max is not None:
            mask &= (cred_series <= int(credits_max))
        pool = pool[mask]

    # Course level filter (e.g. [200, 300] or [600, 700, 800])
    #   1xx-4xx = UG, 6xx-8xx = PG, 4-digit codes = PG, anything else (5xx etc.) = both UG and PG
    if course_levels:
        level_set = {int(lv) for lv in course_levels if lv is not None}
        if level_set:
            pool = pool[pool["Course Code"].apply(lambda c: _level_matches(c, level_set))]

    # Course type filter: theory / lab / project / seminar / non-credit (include and exclude).
    # A course with a lab slot also counts as 'lab', even if it is typed Theory.
    want_types = _norm_type_list(list(course_types or []) + ([course_type] if course_type else []))
    skip_types = _norm_type_list(exclude_course_types)
    if (want_types or skip_types) and "Course Type" in pool.columns:
        def _type_ok(row):
            ts = _course_type_set(row["Course Code"], row["Course Type"])
            if want_types and not (ts & set(want_types)):
                return False
            if skip_types and (ts & set(skip_types)):
                return False
            return True
        pool = pool[pool.apply(_type_ok, axis=1)]

    # Semester duration filter (full / first half / second half)
    if durations:
        _want = set(durations)
        pool = pool[pool["Course Code"].apply(lambda c: bool(_course_durations(c) & _want))]

    # Slot and day filters
    if include_slots or exclude_slots or exclude_days or include_days or only_days or include_instructors or exclude_instructors:
        pool = pool[pool["Course Code"].apply(
            lambda c: _course_matches_schedule_filters(c, include_slots, exclude_slots, exclude_days, include_days, only_days,
                                                       include_instructors, exclude_instructors)
        )]

    return pool


def is_sophomore(year):
    """True for the batch in its 2nd year in the active academic year: it has little
    history, so it is scored by department popularity."""
    try:
        return (_rules.ACADEMIC_YEAR_START - int(year) + 1) == 2
    except (TypeError, ValueError):
        return year_of_study(year) == 2


def calculate_people_score(
    student_history,
    target_course_code,
    student_department,
    year=None,
):
    """
    If use_department_popularity=True (recommended for browse mode),
    returns department popularity instead of similarity score.

    target_course_code can be:
        - "CS 419"
        - ["CS 419", "EE 782", ...]
    """
    if "department_popularity" in ps_matrix_data:
        dp = ps_matrix_data["department_popularity"]

    if not ps_matrix_data:
        if isinstance(target_course_code, (list, tuple, set)):
            return {c: 0.0 for c in target_course_code}
        return 0.0

    # Sophomore browse mode
    if is_sophomore(year):
        dept_pop = ps_matrix_data.get("sophomore_popularity", {}).get(student_department, {})
        def popularity(course):
            clean = str(course).strip().upper()
            score = dept_pop.get(clean, 0)
            if dept_pop:
                max_score = max(dept_pop.values())
                if max_score > 0:
                    score /= max_score
            return float(score)

        if isinstance(target_course_code, (list, tuple, set)):
            return {
                str(c).strip().upper(): popularity(c)
                for c in target_course_code
            }
        return popularity(target_course_code)
    # ---------------------------------------------------------
    # ORIGINAL PEOPLE SCORE
    # ---------------------------------------------------------
    if not student_history:
        if isinstance(target_course_code, (list, tuple, set)):
            return {c: 0.0 for c in target_course_code}
        return 0.0

    course_to_idx = ps_matrix_data["course_to_idx"]
    similarity_matrix = ps_matrix_data["similarity_matrix"]

    def score_one(course):
        clean_target = str(course).strip().upper()

        if clean_target not in course_to_idx:
            return 0.0

        target_idx = course_to_idx[clean_target]
        final_score = 0.0

        clean_history = []

        for c in student_history:
            cleaned = clean_student_course_string(c)
            if cleaned:
                clean_history.append(cleaned)

        for i, hist_course in enumerate(reversed(clean_history), start=1):
            if hist_course in course_to_idx:
                hist_idx = course_to_idx[hist_course]
                sim = similarity_matrix[hist_idx, target_idx]
                final_score += sim / i

        return float(final_score)

    # ---------- list input ----------
    if isinstance(target_course_code, (list, tuple, set)):
        return {
            str(c).strip().upper(): score_one(c)
            for c in target_course_code
        }

    # ---------- single course ----------
    return score_one(target_course_code)


def get_semantic_rankings(query, student_history = None, candidate_pool = None, top_k=80, full_window=False):
    """Runs raw FAISS semantic search and matches against unfiltered rows before exclusions."""
    if student_history is None:
        student_history = []
        
    query_emb = model.encode(query, normalize_embeddings=True).astype(np.float32)
    
    # Pull an expanded candidate window to ensure we satisfy top_k after core exclusions
    expansion_factor = len(df_courses) if full_window else top_k + len(core_course_codes) + len(student_history)
    scores, indices = index.search(query_emb.reshape(1, -1), min(expansion_factor, len(df_courses)))
   
    # FIX: Map via df_courses which perfectly retains positional alignment with FAISS indexes
    semantic_results = df_courses.iloc[indices[0]].copy()

    allowed_codes = set(
        candidate_pool["Course Code"]
        .astype(str)
        .str.strip()
        .str.upper()
    )

    semantic_results = semantic_results[
        semantic_results["Course Code"]
        .astype(str)
        .str.strip()
        .str.upper()
        .isin(allowed_codes)
    ]
    
    # Build complete exclusions criteria (Core courses + Student academic history)

    
    return semantic_results["Course Code"].tolist()[:top_k]


def get_keyword_rankings(primary_keywords, secondary_keywords, student_history = None, candidate_pool = None, top_k=40):
    """Runs phrase-boundary keyword matching using LLM-extracted n-grams on core-excluded data."""
    if student_history is None:
        student_history = []
    
    df_electives = candidate_pool.copy()
    
    if df_electives.empty:
        return []
    
    match_score = np.zeros(len(df_electives))

    # Expecting lists directly from get_candidate_courses
    query_tiers = [
        {"phrases": primary_keywords, "weight_multiplier": 3.0},
        {"phrases": secondary_keywords, "weight_multiplier": 1.0}
    ]
    
    for tier in query_tiers:
        phrases = tier["phrases"]
        multiplier = tier["weight_multiplier"]
        
        for phrase in phrases:
            # Clean and normalize spaces within the n-gram phrase
            clean_phrase = re.sub(r'\s+', ' ', phrase.lower().strip())
            if not clean_phrase:
                continue
            
            # Escape the phrase for regex safeness but enforce word boundaries around the phrase
            # This correctly matches "machine learning" as a complete block
            pattern = rf"\b{re.escape(clean_phrase)}\b"
            
            # Match against Course Code (Base 3.0) scaled by tier multiplier
            match_score += df_electives["Course Code"].str.lower().str.contains(pattern, na=False, regex=True).astype(float) * 3.0 * multiplier
            
            # Match against Course Name (Base 2.0) scaled by tier multiplier
            match_score += df_electives["Course Name"].str.lower().str.contains(pattern, na=False, regex=True).astype(float) * 2.0 * multiplier
            
            # Match against Course Description (Base 1.0) scaled by tier multiplier
            if "Description" in df_electives.columns:
                match_score += df_electives["Description"].str.lower().str.contains(pattern, na=False, regex=True).astype(float) * 1.0 * multiplier

    # Assign the calculated composite score back to the DataFrame
    df_electives["keyword_score"] = match_score
    df_filtered = df_electives[df_electives["keyword_score"] > 0]

    if df_filtered.empty:
        return []

    # Sort and return the top_k course codes
    keyword_results = df_filtered.sort_values(by="keyword_score", ascending=False)
    return keyword_results["Course Code"].tolist()[:top_k]
    
def compute_rrf(semantic_codes, keyword_codes, k=60):
    """Applies Reciprocal Rank Fusion formula to merge input streams."""
    rrf_scores = {}
    for rank, code in enumerate(semantic_codes):
        clean_code = str(code).strip().upper()
        rrf_scores[clean_code] = rrf_scores.get(clean_code, 0.0) + (1.0 / (k + (rank + 1)))

    for rank, code in enumerate(keyword_codes):
        clean_code = str(code).strip().upper()
        rrf_scores[clean_code] = rrf_scores.get(clean_code, 0.0) + (1.0 / (k + (rank + 1)))

    return sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)


import threading
_filter_ctx = threading.local()

_MINOR_FILLER_WORDS = {
    "minor", "minors", "course", "courses", "program", "programme", "pursue", "pursuing",
    "want", "to", "in", "a", "an", "the", "for", "of", "and", "my", "i", "on", "with", "list",
    "show", "me", "all", "basket", "requirements", "required", "requirement",
}


def _keywords_only_restate_minor(phrases, minor_branches):
    """True if every keyword phrase is just the name/alias of a requested minor
    (plus filler such as 'minor' or 'courses'), i.e. carries no topical intent."""
    try:
        from departments import MINOR_BRANCH_ALIASES
    except Exception:
        return False
    vocab = set()
    names = set()
    for b in minor_branches:
        for a in list(MINOR_BRANCH_ALIASES.get(b, [])) + [str(b)]:
            a = re.sub(r"[^a-z0-9 ]+", " ", str(a).lower()).strip()
            if a:
                names.add(a)
                vocab.update(a.split())
    if not names:
        return False
    for ph in phrases:
        norm = re.sub(r"[^a-z0-9 ]+", " ", str(ph).lower())
        toks = [t for t in norm.split() if t not in _MINOR_FILLER_WORDS]
        if not toks:
            continue
        if " ".join(toks) in names:
            continue
        if all(t in vocab for t in toks):
            continue
        return False
    return True


def get_candidate_courses(*args, **kwargs):
    """Unified entrypoint called by app.py. Attaches the slot/day filters used for this query to every
    recommended course (as 'division_filter') so the eligibility step can open each card on the division that fits."""
    _filter_ctx.value = None
    try:
        result = _get_candidate_courses_impl(*args, **kwargs)
        f = getattr(_filter_ctx, "value", None)
        if f and result and isinstance(result[0], list):
            for o in result[0]:
                if isinstance(o, dict):
                    o["division_filter"] = f
        return result
    finally:
        _filter_ctx.value = None


def _get_candidate_courses_impl(query, student_history=None, top_k=40, w_rrf=0.0, w_ps=1.0, degree=None, year=None, department=None, processed_query=None):
    """Unified entrypoint called by app.py."""
    llm = LLMService()
    query = str(query or "").strip()
    clean_query = query.lower().strip()
    department = canonical_department(department)
    student_dept = DEPARTMENT_TO_CODE.get(
        str(department).strip(),
        str(department).strip().upper()
    )

    print(f"[PRE-PROCESSING] Original Query: '{query}'")
    try:
        if processed_query is None and clean_query:
            processed_query = llm.rephrase_and_extract_intent(query)
            print("intent detected")
        if processed_query is None and not clean_query:
            processed_query = {
                "is_valid": True,
                "combined": [],
                "primary": [],
                "secondary": [],
                "expanded": [],
                "constraints": {
                    "include_departments": [],
                    "exclude_departments": [],
                    "exclude_courses": [],
                    "minor": [],
                    "easy_grading": False,
                    "popular": False
                }
            }
        
        print(f"[PRE-PROCESSING] LLM Optimized Query: '{processed_query}'")

        # Garbage-query short circuit
        if not processed_query.get("is_valid", True):
            print(
                f"[QUERY REJECTED] {processed_query.get('reject_reason', 'Invalid query')}"
            )
            return [], False, processed_query.get("reject_reason", "Invalid query"), False, {}
    
        semantic_query = processed_query.get("combined", [])
        primary_keywords = processed_query.get("primary", [])
        secondary_keywords = processed_query.get("secondary", [])
        expanded_keywords = processed_query.get("expanded", [])
        constraints = processed_query.get("constraints") or {}
        include_courses = constraints.get("include_courses", [])
        minor = resolve_minor_branches(constraints.get("minor", []))
        include_departments = constraints.get("include_departments", [])
        exclude_courses = constraints.get("exclude_courses", [])
        exclude_departments = constraints.get("exclude_departments", [])
        easy_grading = constraints.get("easy_grading", False)
        popular = constraints.get("popular", False)
        common_only = constraints.get("common_only", False)
        credits_exact = constraints.get("credits_exact", [])
        credits_min = constraints.get("credits_min", None)
        credits_max = constraints.get("credits_max", None)
        course_levels = constraints.get("course_levels", [])
        include_slots = constraints.get("include_slots", [])
        exclude_slots = constraints.get("exclude_slots", [])
        exclude_days = constraints.get("exclude_days", [])
        include_days = constraints.get("include_days", [])
        only_days = constraints.get("only_days", [])
        include_instructors = constraints.get("include_instructors", [])
        exclude_instructors = constraints.get("exclude_instructors", [])
        course_types = constraints.get("course_types", [])
        exclude_course_types = constraints.get("exclude_course_types", [])
        course_type = constraints.get("course_type", None)
        if not common_only and query:
            q_lower = str(query).lower()
            if any(w in q_lower for w in ["common", "shared", "overlap", "intersection", "both"]):
                common_only = True

        print(f"[PRE-PROCESSING] LLM Optimized Query: '{processed_query}'")
    except Exception as e:
        print(f"[WARNING] LLM query optimization failed: {e}. Falling back to baseline query.")
        processed_query = {
            "is_valid": True,
            "combined": [clean_query],
            "primary": [clean_query],
            "secondary": [],
            "expanded": [],
            "constraints": {
                "include_departments": [],
                "exclude_departments": [],
                "exclude_courses": [],
                "minor": [],
                "easy_grading": False,
                "popular": False,
                "common_only": False,
                "credits_exact": [],
                "credits_min": None,
                "credits_max": None,
                "course_levels": [],
                "include_slots": [],
                "exclude_slots": [],
                "exclude_days": [],
                "course_type": None,
            }
        }
        is_valid = processed_query["is_valid"]
        semantic_query = processed_query["combined"]
        primary_keywords = processed_query["primary"]
        secondary_keywords = processed_query["secondary"]
        expanded_keywords = processed_query["expanded"]
        constraints = processed_query["constraints"]
        minor = []
        include_departments = []
        exclude_departments = []
        exclude_courses = []
        easy_grading = False
        popular = False
        common_only = False
        credits_exact = []
        credits_min = None
        credits_max = None
        course_levels = []
        include_slots = []
        exclude_slots = []
        exclude_days = []
        include_days = []
        only_days = []
        include_instructors = []
        exclude_instructors = []
        course_types = []
        exclude_course_types = []
        course_type = None
    
    # ── Deterministic slot / day / time / course-code handling (does not rely on the LLM) ──
    exact_codes = _extract_exact_codes(query)
    code_only_query = _is_code_only_query(query, exact_codes)
    _q_inc, _q_exc = _parse_slots_from_query(query)
    include_slots = [_norm_slot_token(x) for x in (include_slots or []) if _norm_slot_token(x)]
    exclude_slots = [_norm_slot_token(x) for x in (exclude_slots or []) if _norm_slot_token(x)]
    for _t in _q_inc:
        if _t not in include_slots:
            include_slots.append(_t)
    for _t in _q_exc:
        if _t not in exclude_slots:
            exclude_slots.append(_t)
    include_slots = [t for t in include_slots if t not in set(_q_exc)]
    for _t in _parse_time_exclusions(query):          # 'no 8am', 'no evening', 'nothing after 4 pm'
        if _t not in exclude_slots:
            exclude_slots.append(_t)
    _d_exc, _d_inc, _d_only = _parse_days_from_query(query)
    exclude_days = list(dict.fromkeys([str(x).strip().upper()[:3] for x in (exclude_days or [])] + _d_exc))
    include_days = list(dict.fromkeys([str(x).strip().upper()[:3] for x in (include_days or [])] + _d_inc))
    only_days = list(dict.fromkeys([str(x).strip().upper()[:3] for x in (only_days or [])] + _d_only))
    include_days = [d for d in include_days if d not in set(exclude_days)]
    # Instructors: names from the LLM, plus a conservative text fallback ('taught by Prof X', 'avoid Dr Y').
    # The fallback only accepts names that match someone teaching this semester.
    include_instructors = _clean_name_list(include_instructors)
    exclude_instructors = _clean_name_list(exclude_instructors)
    if not include_instructors and not exclude_instructors:
        include_instructors, exclude_instructors = _parse_instructors_from_query(query)
    # A name in both lists is a contradiction; the exclusion wins.
    include_instructors = [n for n in include_instructors
                           if not any(instructor_name_matches(n, e) or instructor_name_matches(e, n) for e in exclude_instructors)]
    # Instructor names are not topics: keep them out of the semantic / keyword search.
    _instr_names = include_instructors + exclude_instructors
    if _instr_names:
        for _k in ("primary", "secondary", "combined", "expanded"):
            if isinstance(processed_query.get(_k), list):
                processed_query[_k] = [ph for ph in processed_query[_k]
                                       if not any(instructor_name_matches(ph, n) for n in _instr_names)]
        primary_keywords = processed_query.get("primary", [])
        secondary_keywords = processed_query.get("secondary", [])
    # Half / full semester: parsed here (the LLM used to map it to 3 credits, which is not reliable)
    durations = _parse_duration_from_query(query)
    if durations:
        if credits_exact and not re.search(r'credit', str(query), re.I):
            credits_exact = []                     # the LLM's "half semester -> 3 credits" guess
        from eligibility.rules import half_semester_known
        if not half_semester_known:
            return [], True, ("This semester's course data doesn't say which courses are half-semester "
                              "(the scraped Venue column has no FullSemester / FirstHalf / SecondHalf line), "
                              "so I can't filter by it yet."), bool(minor), {}
    if include_slots:
        print(f"[PRE-PROCESSING] include_slots={include_slots} exclude_slots={exclude_slots}")

    # Drop slot / course-code / filler terms the LLM may have put into the topic keywords
    # (otherwise "courses in Slot 6" becomes a semantic search for the words "slot 6").
    _scrub_slots = bool(_q_inc or _q_exc)
    _code_keys = {c.replace(' ', '') for c in exact_codes}
    def _is_noise_kw(kw):
        k = str(kw).strip().lower()
        if re.sub(r'[\s\-_]', '', k).upper() in _code_keys:
            return True
        if _scrub_slots and (re.search(r'\bslots?\b', k) or _norm_slot_token(k) in set(_q_inc + _q_exc)):
            return True
        if _DUR_KW_RE.match(k) or (durations and k in {'half', 'full', 'semester'}):
            return True
        return k in {'list', 'courses', 'course', 'list of courses', 'courses list', 'classes'}
    if isinstance(processed_query, dict):
        _had_primary = bool(processed_query.get("primary"))
        for _k in ("combined", "primary", "secondary", "expanded"):
            if isinstance(processed_query.get(_k), list):
                processed_query[_k][:] = [w for w in processed_query[_k] if not _is_noise_kw(w)]
        if _had_primary and not processed_query.get("primary"):
            for _k in ("combined", "secondary", "expanded"):
                if isinstance(processed_query.get(_k), list):
                    processed_query[_k][:] = []

    # "courses like / similar to CS 747": use that course's name and description for the semantic search
    if exact_codes and isinstance(processed_query, dict) and re.search(
            r"(?<!would\s)(?<!'d\s)\blike\b(?!\s+to\b)|\b(similar|related|alternatives?|equivalents?|same\s+as|comparable|resembl\w*|instead\s+of)\b", str(query), re.I):
        for _c in exact_codes[:2]:
            _m = df_courses[df_courses["Course Code"].str.replace(" ", "", regex=False).str.upper() == _c]
            if _m.empty:
                continue
            _name = str(_m.iloc[0].get("Course Name", "")).strip()
            _desc = re.sub(r'\s+', ' ', str(_m.iloc[0].get("Description", "") or "")).strip()
            if _desc.lower() == 'nan':
                _desc = ''
            for _k, _v in (("primary", _name), ("combined", _name), ("combined", _desc[:300]), ("expanded", _desc[300:600])):
                if _v and isinstance(processed_query.get(_k), list) and _v not in processed_query[_k]:
                    processed_query[_k].append(_v)

    if (include_slots or exclude_slots or exclude_days or include_days or only_days
            or include_instructors or exclude_instructors):
        _filter_ctx.value = {"include_slots": list(include_slots), "exclude_slots": list(exclude_slots),
                             "exclude_days": list(exclude_days), "include_days": list(include_days),
                             "only_days": list(only_days),
                             "include_instructors": list(include_instructors),
                             "exclude_instructors": list(exclude_instructors)}

    candidate_pool = build_candidate_pool(
        student_history=student_history,
        include_departments=include_departments,
        exclude_departments=exclude_departments,
        exclude_courses=exclude_courses,
        minor=minor,
        degree=degree,
        department=department,
        common_only=common_only,
        credits_exact=credits_exact,
        credits_min=credits_min,
        credits_max=credits_max,
        course_levels=course_levels,
        include_slots=include_slots,
        exclude_slots=exclude_slots,
        exclude_days=exclude_days,
        course_type=course_type,
        include_days=include_days,
        only_days=only_days,
        course_types=course_types,
        exclude_course_types=exclude_course_types,
        durations=durations,
        include_instructors=include_instructors,
        exclude_instructors=exclude_instructors,
    )

    # A plain minor request ("I want to pursue a minor in CMInDS") has nothing to
    # rank by relevance: the whole basket of the minor must go through the
    # eligibility checks. Gemini still echoes the minor's own name as a keyword
    # (e.g. "cminds"), which would switch on semantic search + the LLM relevance
    # filter and silently drop basket courses that rank low in the global index.
    # So when every keyword merely restates the requested minor(s), treat it as
    # keyword-free. Real topical keywords ("minor in CMInDS with computer vision")
    # still use semantic search.
    if minor and primary_keywords and _keywords_only_restate_minor(
            list(primary_keywords) + list(secondary_keywords or []), minor):
        print(f"[MINOR] Keywords {primary_keywords} only restate the minor -> no semantic search, full basket.")
        primary_keywords = []
        secondary_keywords = []
        processed_query["primary"] = []
        processed_query["secondary"] = []
        processed_query["combined"] = []
        processed_query["expanded"] = []

    is_minor_query = bool(minor)

    # Curriculum-mandated Type ('Minor'/'Elective') per requested minor branch,
    # merged across all requested branches for this query.
    requested_minor_types = {}
    for m in minor:
        for k, v in minor_type_lookup.get(m.strip(), {}).items():
            requested_minor_types[k.replace(" ", "")] = v

    requested_minor_remarks = {}
    for m in minor:
        requested_minor_remarks.update(minor_remark_lookup.get(m.strip(), {}))

    if student_history is None:
        student_history = []
    
    try:
        description_lookup = (
            df_courses
            .set_index("Course Code")["Description"]
            .fillna("")
            .to_dict()
        )

        # 1. Generate the initial candidate list (RRF of semantic & keyword search)
        if primary_keywords:
            semantic_query_text = " ".join(
                processed_query["combined"] +
                processed_query["expanded"]
            )
            
            semantic_list = get_semantic_rankings(semantic_query_text, student_history, candidate_pool, top_k=100, full_window=is_minor_query)
            keyword_list = get_keyword_rankings(
                processed_query["primary"],
                processed_query["secondary"],
                student_history,
                candidate_pool,
                top_k=100
            )
            all_fused_candidates = compute_rrf(semantic_list, keyword_list, k=60)[:100]

        else:
            all_fused_candidates = []

        # Dynamic weights assignment
        if not primary_keywords:
            if easy_grading and popular:
                w_rrf = 0.00
                w_ps = 0.50
                w_grade = 0.50
            elif popular:
                w_rrf = 0.00
                w_ps = 1.00
                w_grade = 0.00
            elif easy_grading:
                w_rrf = 0.00
                w_ps = 0.00
                w_grade = 1.00
            else:
                # Default empty search: 100% peer history (same as baseline)
                w_rrf = 0.00
                w_ps = 1.00
                w_grade = 0.00
        else:
            if easy_grading and popular:
                w_rrf = 0.60
                w_ps = 0.20
                w_grade = 0.20
            elif popular:
                w_rrf = 0.70
                w_ps = 0.30
                w_grade = 0.00
            elif easy_grading:
                w_rrf = 0.70
                w_ps = 0.00
                w_grade = 0.30
            else:
                w_rrf = 1.00
                w_ps = 0.00
                w_grade = 0.00

        # Build initial candidate pool
        candidates_enriched = []
        seen_codes = set()
        
        # Helper to get course details
        course_lookup = (
            df_courses
            .assign(
                _code=lambda x:
                x["Course Code"]
                .astype(str)
                .str.strip()
                .str.upper()
            )
            .drop_duplicates("_code")                
            .set_index("_code")
            .to_dict("index")
        )
        # Exact course codes named in the query (computed above)
        exact_match_courses = []
        for normalized_code in exact_codes:
            matching_rows = df_courses[df_courses["Course Code"].str.replace(" ", "", regex=False).str.upper() == normalized_code]
            if not matching_rows.empty:
                exact_match_courses.append(matching_rows.iloc[0]["Course Code"])

        # Explicitly add exact match courses first
        for exact_code in exact_match_courses:
            clean_code = str(exact_code).strip().upper()
            if clean_code in seen_codes:
                continue
            seen_codes.add(clean_code)
            row = course_lookup.get(clean_code)
            if row:
                ps_score = calculate_people_score(student_history, clean_code, student_dept, year) if (w_ps > 0.0 or not primary_keywords) else 0.0
                candidates_enriched.append({
                    "code": clean_code,
                    "name": str(row["Course Name"]),
                    "description": description_lookup.get(clean_code, ""),
                    "raw_rrf": 2.0,  # Make it higher than normal top RRF
                    "raw_ps": ps_score,
                })

        if primary_keywords:
            for code, rrf_score in all_fused_candidates:
                clean_code = str(code).strip().upper()
                if clean_code in seen_codes:
                    continue
                seen_codes.add(clean_code)
                
                ps_score = calculate_people_score(student_history, clean_code, student_dept, year) if (w_ps > 0.0 or not primary_keywords) else 0.0
                
                row = course_lookup.get(clean_code)
                if row:
                    candidates_enriched.append({
                        "code": clean_code,
                        "name": str(row["Course Name"]),
                        "description": description_lookup.get(clean_code, ""),
                        "raw_rrf": rrf_score,
                        "raw_ps": ps_score,
                    })

            # 2. Enrich with top popular courses if w_ps > 0 (popular is active)
            if w_ps > 0.0:
                exclusions = core_course_codes.union(set(str(c).strip().upper() for c in student_history if c))
                df_electives = df_courses[~df_courses["Course Code"].astype(str).str.strip().str.upper().isin(exclusions)]
                
                ps_vals_2 = {}
                for code in df_electives["Course Code"].unique():
                    clean_code = str(code).strip().upper()
                    # Check if it is in candidate_pool
                    if clean_code in candidate_pool["Course Code"].astype(str).str.strip().str.upper().values:
                        ps_vals_2[clean_code] = calculate_people_score(student_history, clean_code, student_dept, year)
                    
                top_50_ps = sorted(ps_vals_2.items(), key=lambda item: item[1], reverse=True)[:50]

                master_pool = {c["code"]: c for c in candidates_enriched}
                text_fused_dict = {str(code).strip().upper(): score for code, score in all_fused_candidates}

                for code, calculated_ps in top_50_ps:
                    clean_code = str(code).strip().upper()
                    if clean_code in master_pool:
                        master_pool[clean_code]["raw_ps"] = calculated_ps
                    else:
                        row = course_lookup.get(clean_code)
                        if row:
                            calculated_rrf = text_fused_dict.get(clean_code, 0.0)
                            master_pool[clean_code] = {
                                "code": clean_code,
                                "name": str(row["Course Name"]),
                                "description": description_lookup.get(clean_code, ""),
                                "raw_rrf": calculated_rrf,
                                "raw_ps": calculated_ps
                            }
                candidates_enriched = list(master_pool.values())
        else:
            # If no primary keywords (e.g. "cminds minor courses"), populate from candidate_pool directly (all of them)
            for code in candidate_pool["Course Code"].unique():
                clean_code = str(code).strip().upper()
                row = course_lookup.get(clean_code)
                if row:
                    ps_score = calculate_people_score(student_history, clean_code, student_dept, year) if (w_ps > 0.0 or not primary_keywords) else 0.0
                    candidates_enriched.append({
                        "code": clean_code,
                        "name": str(row["Course Name"]),
                        "description": description_lookup.get(clean_code, ""),
                        "raw_rrf": 0.0,
                        "raw_ps": ps_score
                    })

        # 3. Apply standard filters (remove completed, restricted, and LLM constraints)
        from eligibility.rules import check_restriction, in_prereg_html
        filtered_candidates = []
        seen = set()
        history_set = {str(ch).strip().upper() for ch in student_history if ch}
        exclude_depts = resolve_department_prefixes(constraints.get("exclude_departments", []))
        exclude_codes = set(str(c).strip().upper() for c in constraints.get("exclude_courses", []) if c)
        exclude_codes_clean = {c.replace(" ", "") for c in exclude_codes}

        for c in candidates_enriched:
            clean_code = c["code"].strip().upper()
            clean_code_nospace = clean_code.replace(" ", "")
            
            # Remove duplicates
            if clean_code in seen:
                continue
            seen.add(clean_code)
            
            # Remove completed
            if clean_code in history_set:
                continue
                
            # Exclude departments and courses
            match_dept = re.match(r'^([A-Z]+)', clean_code)
            if match_dept:
                dept_prefix = match_dept.group(1)
                if dept_prefix in exclude_depts:
                    continue
            if clean_code in exclude_codes or clean_code_nospace in exclude_codes_clean:
                continue
                
            # Restricted courses check
            if degree and year and department and not in_prereg_html(clean_code):
                r_status_reg = check_restriction(degree, year, department, clean_code, is_minor=False)
                r_status_min = check_restriction(degree, year, department, clean_code, is_minor=True)
                
                def is_candidate_eligible(r):
                    return r == 'Valid' or 'year students' in r or r == 'Restricted'
                
                if not is_candidate_eligible(r_status_reg) and not is_candidate_eligible(r_status_min):
                    continue
            
            filtered_candidates.append(c)
        candidates_enriched = filtered_candidates

        # 4. Integrate grading statistics early & filter
        from eligibility.rules import grade_stats_db
        grade_filter_ran = False
        grade_killed = 0
        initial_pool_len = len(candidates_enriched)

        for c in candidates_enriched:
            clean_code = c["code"].strip().upper()
            clean_code_nospace = clean_code.replace(" ", "")
            # Look up grading stats (fix space-mismatch bug)
            grade_stats = grade_stats_db.get(clean_code_nospace)
            
            if not grade_stats:
                c["avg_grade_score"] = 0.303629  # default neutral
                continue
                
            scores = []
            for _, entries in grade_stats.items():
                for entry in entries:
                    scores.append(entry["score_aa_ab"])
            if not scores:
                c["avg_grade_score"] = 0.303629  # default neutral
            else:
                c["avg_grade_score"] = sum(scores) / len(scores)

        if easy_grading:
            grade_filter_ran = True
            filtered_candidates = []
            for c in candidates_enriched:
                if c["avg_grade_score"] < 0.303629:
                    continue
                filtered_candidates.append(c)
            candidates_enriched = filtered_candidates
            grade_killed = initial_pool_len - len(candidates_enriched)

        # 5. Integrate popularity statistics early & filter
        pop_filter_ran = False
        pop_killed = 0
        post_grade_len = len(candidates_enriched)

        if popular:
            pop_filter_ran = True
            
            # Determine threshold dynamically based on year and department
            if is_sophomore(year):
                dept_pop = ps_matrix_data.get("sophomore_popularity", {}).get(student_dept, {})
                non_zero_pops = [v for v in dept_pop.values() if v > 0]
                threshold = np.percentile(non_zero_pops, 30) if non_zero_pops else 1.0
            else:
                ext_pop = ps_matrix_data.get("external_popularity", {})
                non_zero_pops = [v for v in ext_pop.values() if v > 0]
                threshold = np.percentile(non_zero_pops, 30) if non_zero_pops else 1.0

            filtered_candidates = []
            for c in candidates_enriched:
                clean_code = c["code"].strip().upper()
                if is_sophomore(year):
                    pop_score = ps_matrix_data.get("sophomore_popularity", {}).get(student_dept, {}).get(clean_code, 0)
                else:
                    pop_score = ps_matrix_data.get("external_popularity", {}).get(clean_code, 0)
                
                if pop_score < threshold:
                    continue
                filtered_candidates.append(c)
            candidates_enriched = filtered_candidates
            pop_killed = post_grade_len - len(candidates_enriched)

        # Handle empty candidate pool without flagging a policy violation
        if len(candidates_enriched) == 0:
            if grade_killed > 0 and pop_killed > 0:
                reject_reason = "No courses matching your interest satisfy both easy grading and popularity constraints."
            elif grade_killed > 0:
                reject_reason = "No courses matching your interest satisfy the easy grading constraint."
            elif pop_killed > 0:
                reject_reason = "No courses matching your interest satisfy the popularity constraint."
            elif include_instructors and not any(instructor_known(n) for n in include_instructors):
                reject_reason = ("No instructor matching " + ", ".join(f"'{n}'" for n in include_instructors) +
                                 " is teaching a course this semester. Check the spelling or try the surname only.")
            elif code_only_query:
                reject_reason = ("No course matching " + ", ".join(exact_codes) +
                                 " is available to you this semester (not offered, already completed, or not open to your program).")
            else:
                reject_reason = "No courses found matching your filters. Try relaxing your credit, slot, or department constraints."
            return [], True, reject_reason, is_minor_query, requested_minor_types

        # 6. Normalize and Rank
        valid_rrf_vals = [c["raw_rrf"] for c in candidates_enriched if c["raw_rrf"] > 0.0]
        valid_ps_vals = [c["raw_ps"] for c in candidates_enriched if c["raw_ps"] > 0.0]
        valid_grade_vals = [c["avg_grade_score"] for c in candidates_enriched if c["avg_grade_score"] > 0.0]

        max_rrf, min_rrf = (max(valid_rrf_vals), min(valid_rrf_vals)) if valid_rrf_vals else (1.0, 0.0)
        max_ps, min_ps = (max(valid_ps_vals), min(valid_ps_vals)) if valid_ps_vals else (1.0, 0.0)
        max_grade, min_grade = (max(valid_grade_vals), min(valid_grade_vals)) if valid_grade_vals else (1.0, 0.0)

        for c in candidates_enriched:
            if c["raw_rrf"] == 0.0:
                norm_rrf = 0.0
            else:
                norm_rrf = (c["raw_rrf"] - min_rrf) / (max_rrf - min_rrf) if max_rrf != min_rrf else 1.0
                
            if c["raw_ps"] == 0.0:
                norm_ps = 0.0
            else:
                norm_ps = (c["raw_ps"] - min_ps) / (max_ps - min_ps) if max_ps != min_ps else 0.0

            if c["avg_grade_score"] == 0.0:
                norm_grade = 0.0
            else:
                norm_grade = (c["avg_grade_score"] - min_grade) / (max_grade - min_grade) if max_grade != min_grade else 1.0
            
            c["norm_rrf"] = norm_rrf
            c["norm_ps"] = norm_ps
            c["norm_grade"] = norm_grade
            
            # Early weighted combined score
            c["combined_score"] = (w_rrf * norm_rrf) + (w_ps * norm_ps) + (w_grade * norm_grade)

        candidates_enriched = sorted(candidates_enriched, key=lambda x: x["combined_score"], reverse=True)
        llm_input_pool = candidates_enriched[:30]

        # Courses the user named by code are always returned, first -- they must not be ranked
        # by popularity or dropped by the LLM relevance filter.
        _cand_by_code = {c["code"]: c for c in candidates_enriched}
        pinned_codes = []
        for _ec in exact_match_courses:
            _ec = str(_ec).strip().upper()
            if _ec in _cand_by_code and _ec not in pinned_codes:
                pinned_codes.append(_ec)

        def _mk_out(c):
            code = c["code"]
            return {
                "code": code,
                "name": c["name"],
                "description": c["description"],
                "raw_rrf": c["raw_rrf"],
                "raw_ps": c["raw_ps"],
                "norm_rrf": c["norm_rrf"],
                "norm_ps": c["norm_ps"],
                "raw_ts": c["combined_score"],
                "easy_grading": easy_grading,
                "popular": popular,
                "minor_remark": _flatten_minor_remark(
                    parse_minor_remark(requested_minor_remarks.get(code, ""), student_history, department))
            }

        def _apply_pins(output):
            if not pinned_codes:
                return output
            by_code = {o["code"]: o for o in output}
            front = [by_code.pop(c) if c in by_code else _mk_out(_cand_by_code[c]) for c in pinned_codes]
            return front + [o for o in output if o["code"] in by_code]

    except Exception as e:
        print(f"\n[CRITICAL LOCAL PIPELINE EXCEPTION]: {e}")
        import traceback
        traceback.print_exc()
        return [], True, "", is_minor_query, requested_minor_types
  
    try:
        if clean_query:
            # Query is just course code(s) (e.g. "CS 747"): return exactly those courses
            if code_only_query:
                if pinned_codes:
                    return _apply_pins([]), True, "", is_minor_query, requested_minor_types
                return [], True, ("No course matching " + ", ".join(exact_codes) +
                                  " is available to you this semester (not offered, already completed, or not open to your program)."), is_minor_query, requested_minor_types

            # If there are no primary keywords, we bypass the LLM filter and return all candidates directly
            if not primary_keywords:
                fallback_output = []
                for c in candidates_enriched:
                    code = c["code"]
                    fallback_output.append({
                        "code": code,
                        "name": c["name"],
                        "description": c["description"],
                        "raw_rrf": c["raw_rrf"],
                        "raw_ps": c["raw_ps"],
                        "norm_rrf": c["norm_rrf"],  
                        "norm_ps": c["norm_ps"], 
                        "raw_ts" : c["combined_score"],
                        "easy_grading": easy_grading,
                        "popular": popular,
                        "minor_remark": _flatten_minor_remark(
                        parse_minor_remark(requested_minor_remarks.get(code, ""), student_history, department))
                    })
                return _apply_pins(fallback_output), True, "", is_minor_query, requested_minor_types

            cleaned_json_string = llm.filter_courses(query, processed_query, llm_input_pool)
            parsed_data = json.loads(cleaned_json_string)
            valid_codes = set(str(c).strip().upper() for c in parsed_data.get("valid_course_codes", []))
            
            final_output = []
            for c in llm_input_pool:
                code = c["code"]
                if code in valid_codes:
                    final_output.append({
                        "code": code,
                        "name": c["name"],
                        "description": c["description"],
                        "raw_rrf": c["raw_rrf"],
                        "raw_ps": c["raw_ps"],
                        "norm_rrf": c["norm_rrf"],
                        "norm_ps": c["norm_ps"], 
                        "raw_ts" : c["combined_score"],
                        "easy_grading": easy_grading,
                        "popular": popular,
                        "minor_remark": _flatten_minor_remark(
                        parse_minor_remark(requested_minor_remarks.get(code, ""), student_history, department))
                    })
                    if len(final_output) == top_k:
                        break
            return _apply_pins(final_output), True, "", is_minor_query, requested_minor_types
        else:
        # No query text at all -- nothing to filter by, return the ranked pool directly
            fallback_output = []
            for c in candidates_enriched:
                code = c["code"]
                fallback_output.append({
                    "code": code,
                    "name": c["name"],
                    "description": c["description"],
                    "raw_rrf": c["raw_rrf"],
                    "raw_ps": c["raw_ps"],
                    "norm_rrf": c["norm_rrf"],
                    "norm_ps": c["norm_ps"],
                    "raw_ts": c["combined_score"],
                    "easy_grading": easy_grading,
                    "popular": popular,
                    "minor_remark": _flatten_minor_remark(
                        parse_minor_remark(requested_minor_remarks.get(code, ""), student_history, department))
                })
            return _apply_pins(fallback_output), True, "", is_minor_query, requested_minor_types

    except Exception as e:
        print(f"\n[WARNING - GEMINI FILTER FAILED]: {e}. Falling back to pre-filtered rank pool.")
        
        fallback_output = []
        for c in llm_input_pool[:top_k]:
            code = c["code"]
            fallback_output.append({
                "code": code,
                "name": c["name"],
                "description": c["description"],
                "raw_rrf": c["raw_rrf"],
                "raw_ps": c["raw_ps"],
                "norm_rrf": c["norm_rrf"],  
                "norm_ps": c["norm_ps"], 
                "raw_ts" : c["combined_score"],
                "easy_grading": easy_grading,
                "popular": popular,
                "minor_remark": _flatten_minor_remark(
                parse_minor_remark(requested_minor_remarks.get(code, ""), student_history, department))
            })
        return _apply_pins(fallback_output), True, "", is_minor_query, requested_minor_types


# ── Multi-semester FAISS switcher (Autumn / Spring 2026-27) ───────────────
_REC_SEM_KEYS = ('index', 'df_courses', 'description_lookup', '_INSTR_CATALOGUE', '_INSTR_RESOLVE_CACHE', 'SEMESTER', 'semester')


def _snapshot_rec_state():
    g = globals()
    return {k: g[k] for k in _REC_SEM_KEYS}


def _apply_rec_state(state):
    g = globals()
    for k in _REC_SEM_KEYS:
        g[k] = state[k]


def _load_rec_state(sem_key):
    key = resolve_semester_key(sem_key, require_faiss=True)
    sc = SEMESTER_REGISTRY[key]
    faiss_path = os.path.join(MODEL_DATA_DIR, sc['faiss'])
    meta_path = os.path.join(MODEL_DATA_DIR, sc['faiss_meta'])
    s_index = faiss.read_index(faiss_path)
    s_df = pd.read_csv(meta_path)
    s_df.columns = s_df.columns.str.replace(r'^\ufeff', '', regex=True).str.strip()
    s_df.rename(columns=column_mapping, inplace=True)
    s_df["Department"] = s_df["Course Code"].apply(extract_department)
    s_df["Course Code"] = s_df["Course Code"].astype(str).str.strip().str.upper()
    s_desc = s_df.set_index("Course Code")["Description"].fillna("").to_dict()
    return {
        'index': s_index,
        'df_courses': s_df,
        'description_lookup': s_desc,
        '_INSTR_CATALOGUE': {},
        '_INSTR_RESOLVE_CACHE': {},
        'SEMESTER': sc['semester'],
        'semester': sc['semester'].lower(),
    }


_ACTIVE_REC_SEM_KEY = resolve_semester_key(DEFAULT_SEMESTER_KEY, require_faiss=True)
_REC_STATES = {_ACTIVE_REC_SEM_KEY: _snapshot_rec_state()}


@contextmanager
def use_semester(sem_key=None):
    """Thread-safe switcher for both rules.py and recommender.py FAISS/metadata state."""
    global _ACTIVE_REC_SEM_KEY
    key = resolve_semester_key(sem_key, require_faiss=True)
    with _rules._SEMESTER_LOCK:
        prev_key = _ACTIVE_REC_SEM_KEY
        if key not in _REC_STATES:
            _REC_STATES[key] = _load_rec_state(key)
        if key != prev_key:
            _apply_rec_state(_REC_STATES[key])
            _ACTIVE_REC_SEM_KEY = key
        with _rules.use_semester(key):
            try:
                yield key
            finally:
                if _ACTIVE_REC_SEM_KEY != prev_key:
                    _apply_rec_state(_REC_STATES[prev_key])
                    _ACTIVE_REC_SEM_KEY = prev_key

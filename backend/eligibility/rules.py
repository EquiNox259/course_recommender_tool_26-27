import ast
import threading
from contextlib import contextmanager
import numpy as np
import re, os
import pandas as pd
from departments import DEPT_CODE_TO_NAME, LEGACY_DEPT_NAMES, canonical_department
import config as _cfg
from config import (
    RUNNING_COURSES_PATH, RUNNING_COURSES_PATH_ALT, PREREQ_PATH, COURSES_HISTORY_PATH,
    CORE_COURSES_PATH, PREREG_MODE, HIGH_DEMAND_COURSES_PATH, HIGH_DEMAND_CRITERIA_PATH,
    PREREG_MINOR_PATH, PREREG_CRITERIA_PATH, SEMESTER, ACADEMIC_YEAR_START,
    GRADES_2024_PATH, GRADES_2025_PATH, DATASET_DIR, DEFAULT_SEMESTER_KEY,
    SEMESTER_REGISTRY, resolve_semester_key,
)
from collections import defaultdict
from datetime import datetime

_RENAME_MAP = {
    "Restrictions": "Restriction",
    "Course Description": "Description",
    "Instructor(s)": "Instructor",
    "Biometric Attendance Enabled?": "Biometric Attendance Enabled",
    "Division Defined": "Session/Division Defined",
    "Self-Study": "Self Study",
}


def normalize_running_df(path):
    """Load a running-courses CSV and normalize column names across 2025-26 and 2026-27 schemas."""
    frame = pd.read_csv(path)
    frame.rename(columns=_RENAME_MAP, inplace=True)
    if 'Credits' not in frame.columns and 'Total Credits' in frame.columns:
        frame['Credits'] = frame['Total Credits']
    # Blank Division cells (regular/elective sections) are read as NaN; treat them as '' so they
    # are labelled "Elective" and match the restriction lookup the same way a blank did before.
    if 'Division' in frame.columns:
        frame['Division'] = frame['Division'].fillna('')
    return frame


data = pd.read_csv(COURSES_HISTORY_PATH)
df = normalize_running_df(RUNNING_COURSES_PATH)
df_alt = normalize_running_df(RUNNING_COURSES_PATH_ALT)
df_prereq = pd.read_excel(PREREQ_PATH)
df_prereq['CourseCode'] = df_prereq['CourseCode'].astype(str).str.replace(" ", "", regex=False).str.upper()
df_core = pd.read_csv(CORE_COURSES_PATH)
df_core['Branch'] = df_core['Branch'].replace(LEGACY_DEPT_NAMES)   # e.g. 'Applied Geophysics' -> 'Earth Sciences'
df_core_sem = df_core[df_core['Sem'] == SEMESTER].copy()

# Build slot-number lookup from running courses: course_code -> set of slot numbers
# (a course may appear in multiple divisions with different slots)
_SLOT_TOKEN_RE = re.compile(r'-(L[1-6X]|X[123ABE]|XE|[0-9]{1,2}[A-C]?)-')

def extract_slot_labels(slot_str):
    if pd.isna(slot_str) or not str(slot_str).strip():
        return frozenset()
    labels = set()
    lines = str(slot_str).strip().split('\n')
    head = lines[0].strip().replace(' ', '').upper()
    if head in SLOT_MEETINGS or head in SLOT_COMPOSITE:   # '11', '6B', 'X'… but not bare 'L'
        labels.add(head)
    found = set()
    for ln in lines[1:]:
        m = _SLOT_TOKEN_RE.search(ln)
        if m:
            found.add(m.group(1).upper())
    labels |= found
    # ASC prints "X" as the group name, but the real sessions can be X1/X2/X3 (Wed afternoon, not always
    # all three), XA (Wed 5:05 PM), XB (Fri 5:05 PM) or XE (Mon 8:00 AM). When the rows list their real
    # sessions, use those and drop the bare "X" (which would expand to all of X1-X3).
    if head == 'X' and found:
        labels.discard('X')
    return frozenset(labels)

def extract_slot_num(slot_str):
    labels = extract_slot_labels(slot_str)
    return next(iter(sorted(labels)), None)

# ── Slot timetable model ──────────────
''' Change the hard-coded dict as per the semester-wise time-table released by the Academic Office.'''
_DAY = {'MON': 0, 'TUE': 1, 'WED': 2, 'THU': 3, 'FRI': 4}
def _mt(day, start, end):
    return (_DAY[day], start, end)          # minutes since midnight

SLOT_MEETINGS = {
    # Monday
    'XE': [_mt('MON', 480, 565)],
    '1A': [_mt('MON', 570, 625)], '2A': [_mt('MON', 635, 690)], '3A': [_mt('MON', 695, 750)],
    '8A': [_mt('MON', 840, 925)], '9A': [_mt('MON', 930, 1015)],
    'L1': [_mt('MON', 840, 1015)], '12A': [_mt('MON', 1025, 1080)],
    # Tuesday
    '4A': [_mt('TUE', 480, 565)],
    '1B': [_mt('TUE', 570, 625)], '2B': [_mt('TUE', 635, 690)], '3B': [_mt('TUE', 695, 750)],
    '10A': [_mt('TUE', 840, 925)], '11A': [_mt('TUE', 930, 1015)],
    'L2': [_mt('TUE', 840, 1015)], '12B': [_mt('TUE', 1025, 1080)],
    # Wednesday
    '5A': [_mt('WED', 480, 565)],
    '6A': [_mt('WED', 570, 655)], '7A': [_mt('WED', 665, 750)], 'L5': [_mt('WED', 570, 750)],
    'X1': [_mt('WED', 840, 895)], 'X2': [_mt('WED', 900, 955)], 'X3': [_mt('WED', 960, 1015)],
    'LX': [_mt('WED', 840, 1015)], 'XA': [_mt('WED', 1025, 1080)],
    # Thursday
    '4B': [_mt('THU', 480, 565)],
    '1C': [_mt('THU', 570, 625)], '2C': [_mt('THU', 635, 690)], '3C': [_mt('THU', 695, 750)],
    '8B': [_mt('THU', 840, 925)], '9B': [_mt('THU', 930, 1015)],
    'L3': [_mt('THU', 840, 1015)], '12C': [_mt('THU', 1025, 1080)],
    # Friday
    '5B': [_mt('FRI', 480, 565)],
    '6B': [_mt('FRI', 570, 655)], '7B': [_mt('FRI', 665, 750)], 'L6': [_mt('FRI', 570, 750)],
    '10B': [_mt('FRI', 840, 925)], '11B': [_mt('FRI', 930, 1015)],
    'L4': [_mt('FRI', 840, 1015)], 'XB': [_mt('FRI', 1025, 1080)],
}

# A bare number means all its lettered sessions across the week
SLOT_COMPOSITE = {
    '1': ['1A','1B','1C'], '2': ['2A','2B','2C'], '3': ['3A','3B','3C'],
    '4': ['4A','4B'],  '5': ['5A','5B'],  '6': ['6A','6B'],  '7': ['7A','7B'],
    '8': ['8A','8B'],  '9': ['9A','9B'], '10': ['10A','10B'], '11': ['11A','11B'],
    '12': ['12A','12B','12C'], 'X': ['X1','X2','X3'],
}

def _slot_meetings(label):
    if not label:
        return []
    lab = str(label).replace(' ', '').upper()
    if lab in SLOT_MEETINGS:
        return SLOT_MEETINGS[lab]
    if lab in SLOT_COMPOSITE:
        return [m for sub in SLOT_COMPOSITE[lab] for m in SLOT_MEETINGS[sub]]
    return []   # unknown label ('N/A', bare 'L', free text) → cannot assert a clash

from functools import lru_cache
@lru_cache(maxsize=None)
def slots_clash(a, b):
    """True iff any meeting of slot-label a overlaps any meeting of slot-label b."""
    for d1, s1, e1 in _slot_meetings(a):
        for d2, s2, e2 in _slot_meetings(b):
            if d1 == d2 and s1 < e2 and s2 < e1:
                return True
    return False

def clashing_core(slot_labels, core_slot_to_courses):
    """All core courses whose slots overlap any of the given label(s) in time."""
    if not slot_labels:
        return []
    if isinstance(slot_labels, str):
        slot_labels = (slot_labels,)
    out = []
    for lab in slot_labels:
        for core_slot, courses in core_slot_to_courses.items():
            if slots_clash(lab, core_slot):
                out.extend(c for c in courses if c not in out)
    return out

running_slot_map = {}
for _, _row in df.iterrows():
    _code = str(_row['Course Code']).replace(" ", "").upper().strip()
    _sns = extract_slot_labels(_row['Slot'])
    for _sn in _sns:
        running_slot_map.setdefault(_code, set()).add(_sn)

# course_meta : one default entry per code (first non-minor row)
# course_divisions : all rows per code (for the division dropdown)

_raw = defaultdict(list)
for _, row in df.iterrows():
    code = str(row['Course Code']).replace(" ", "").upper().strip()
    div  = str(row.get('Division', '')).strip()
    _raw_cred = row.get('Credits', '')
    _cred_str = '' if pd.isna(_raw_cred) else str(_raw_cred).strip()
    try:
        _credits = int(float(_cred_str)) if _cred_str else 6
    except (ValueError, TypeError):
        _credits = 6
    _raw[code].append({
        "slot":        str(row.get('Slot',        'N/A')),
        "slot_num":    extract_slot_num(row.get('Slot', '')),
        "slot_labels": sorted(extract_slot_labels(row.get('Slot', ''))),
        "instructor":  ('N/A' if pd.isna(row.get('Instructor')) or not str(row.get('Instructor')).strip()
                        else str(row.get('Instructor')).strip()),
        # A blank description must stay blank ('' not the string 'nan') so the card shows no description.
        "description": ('' if pd.isna(row.get('Description')) else str(row.get('Description')).strip()),
        "credits":     _credits,
        "division":    div,
        "is_minor":    (div == 'M'),
        "label":       ("Minor"   if div == 'M'
                        else "Elective" if not div
                        else div.strip()),
    })

course_meta      = {}
course_divisions = {}

# ── Half-semester courses ────────────────────────────────────────────────────
# The running-courses CSV's "Venue" column ends with FullSemester / FirstHalf / SecondHalf
# (e.g. "Class Room : LC 202\nFirstHalf"). Courses whose divisions are all half-semester are
# mapped to 'first' / 'second' ('' if the half differs between divisions or is unknown).
# Full-semester courses are not in the map. If the CSV has no Venue column, a "Half Semester"
# Y/N column is used as a fallback (half known, which half unknown -> ''). If neither column
# exists, half_semester_known stays False and no course is flagged / filtered.
half_semester_map = {}
half_semester_known = False
if 'Venue' in df.columns:
    half_semester_known = True
    _hs_vals = {}
    for _hk, _hv in zip(df['Course Code'], df['Venue']):
        _hk = str(_hk).replace(' ', '').upper().strip()
        _hv = str(_hv).strip().split('\n')[-1].strip().lower().replace(' ', '')
        _hs_vals.setdefault(_hk, set()).add(_hv)
    # Only trust the Venue column if it actually carries a duration line. A scrape without it
    # (every row ends in the room name) would otherwise make every course look 'full semester'.
    half_semester_known = any(_v in ('fullsemester', 'firsthalf', 'secondhalf')
                              for _vs in _hs_vals.values() for _v in _vs)
    if not half_semester_known:
        print("[WARNING] The Venue column has no FullSemester/FirstHalf/SecondHalf line: "
              "half-semester banners and filters are switched off for this data.")
    for _hk, _vals in _hs_vals.items():
        if _vals <= {'firsthalf'}:
            half_semester_map[_hk] = 'first'
        elif _vals <= {'secondhalf'}:
            half_semester_map[_hk] = 'second'
        elif _vals & {'firsthalf', 'secondhalf'}:
            half_semester_map[_hk] = ''
elif 'Half Semester' in df.columns:
    half_semester_known = True
    for _hk, _hv in zip(df['Course Code'], df['Half Semester']):
        if str(_hv).strip().upper() in ('Y', 'YES', 'TRUE', '1'):
            half_semester_map[str(_hk).replace(' ', '').upper().strip()] = ''

for code, rows in _raw.items():
    course_divisions[code] = rows
    default = next((r for r in rows if not r['is_minor']), rows[0])
    course_meta[code] = {
        "slot":        default['slot'],
        "instructor":  default['instructor'],
        "description": default['description'],
        "credits":     default.get('credits', 6),
    }

# Courses that have both a regular and an M-tagged variant
historical_divisions = {}

for meta_df in (df, df_alt):

    for _, row in meta_df.iterrows():

        code = str(row["Course Code"]).strip()
        code_norm = code.replace(" ", "")

        division = str(row.get("Division", "")).strip()

        historical_divisions.setdefault(code_norm, set()).add(division)

courses_with_minor_variant = {
    code
    for code, divs in historical_divisions.items()
    if "M" in divs and any(d != "M" for d in divs)
}

# M-Tag course codes (no spaces) — for equiv filtering
m_tag_set = {
    str(row['Course Code']).strip().replace(' ', '')
    for _, row in df.iterrows()
    if str(row.get('Division', '')).strip() == 'M'
}

# Equivalent courses map: code → {regular: [...], minor: [...]}
_peq = re.compile(r'[A-Z]{2,3}\d{3,4}')
equiv_map = {}
for _, erow in df_prereq[df_prereq['Type'] == 'equivalent'].iterrows():
    code  = str(erow['CourseCode']).strip().replace(' ', '')
    raw   = re.sub(r'\s+(\d)', r'\1', str(erow['Courses'])).upper()
    codes = _peq.findall(raw)
    equiv_map[code] = {
        'regular': [c for c in codes if c not in m_tag_set],
        'minor':   [c for c in codes if c in m_tag_set],
    }

data_dict = {}

# Matches: MA105, CS101, PH227, BB101 etc.
course_code_pattern = r'[A-Z]{2,3}\s?\d{3}'

data_cleaned = data.dropna(subset=['Emails']).copy()

for _, row in data_cleaned.iterrows():
    student_id = row["Emails"][:7]
    raw_courses = row["Courses"]

    if not isinstance(raw_courses, str):
        continue

    # Extract course codes safely
    courses_list = re.findall(course_code_pattern, raw_courses)

    if courses_list:
        # Normalize spacing: "MA 105" → "MA105"
        normalized = [c.replace(" ", "") for c in courses_list]
        data_dict[student_id] = list(set(normalized))


''' this is to convert restriction from string to numpy array with transpose so that we can process it easily '''
df_restrictions = df['Restriction']
restrictions_modified = []

for i in df_restrictions:
    if pd.isna(i):
        i_array_np_T = 'No restrictions'
    elif isinstance(i, str):
        if i == 'No restrictions':
            i_array_np_T = i
        else:
            i_array = ast.literal_eval(i)
            i_array_np = np.array(i_array)
            i_array_np_T = np.transpose(i_array_np)
    elif isinstance(i, np.ndarray):
        # If it's already a numpy array, just transpose it
        i_array_np_T = np.transpose(i)
    else:
        # If it's neither string nor array, leave it as is
        i_array_np_T = i
        print('garbage')

    restrictions_modified.append(i_array_np_T)

df['Restriction'] = restrictions_modified
df['CourseCodeNorm'] = df['Course Code'].astype(str).str.replace(" ", "", regex=False).str.upper()

data_modified=df.copy()

# ── Grade statistics lookup (year-wise) ──────────────────────────
_GRADE_ORDER = ['AA', 'AB', 'AP', 'AU', 'BB', 'BC', 'CC', 'CD', 'DD', 'FF', 'FR', 'II', 'NP', 'PP']

def _build_grade_stats():
    sources = [
        (f'2024 {SEMESTER}', GRADES_2024_PATH),
        (f'2025 {SEMESTER}', GRADES_2025_PATH),
    ]
    year_data = {}
    for year_label, path in sources:
        try:
            df_g = pd.read_csv(path)
        except Exception:
            continue
        available = [c for c in _GRADE_ORDER if c in df_g.columns]
        num_cols  = available + ['Total']
        df_g[num_cols] = df_g[num_cols].apply(pd.to_numeric, errors='coerce').fillna(0)
        for _, row in df_g.iterrows():
            code     = str(row['Course Code']).replace(" ", "").upper().strip()
            division = str(row['Division']).strip() if 'Division' in df_g.columns else 'Main'
            total = row['Total']
            if total <= 0:
                continue
            grades = {col: int(row[col]) for col in available if row[col] > 0}
            if not grades:          # skip if grades are not mentioned
                continue
            entry = {
                'division':   division,
                'grades':     grades,
                'total':      int(total),
                'score_aa_ab': (row.get('AA', 0) + row.get('AB', 0)) / total,
                'pct_ap':     round(row.get('AP', 0) / total * 100, 1),
                'pct_aa':     round(row.get('AA', 0) / total * 100, 1),
                'pct_aa_ab':  round((row.get('AA', 0) + row.get('AB', 0)) / total * 100, 1),
            }
            year_data.setdefault(code, {}).setdefault(year_label, []).append(entry)
    return year_data

grade_stats_db = _build_grade_stats()

GRADE_WEIGHT = 0.30

def apply_grade_boost(courses, w_ps):
    """
    Boost recommendation scores based on historical AA+AB percentage.
    In the query-driven weights model, this is a no-op since grading
    filters and combined scores are calculated early in candidate generation.
    """
    if not courses:
        return courses
    courses.sort(key=lambda x: x.get("raw_ts", 0), reverse=True)
    return courses

def _build_year_restriction_msg(restrictions, department, Degree):
    """
    When a course is restricted by year (the student's dept/degree is eligible,
    but their batch year isn't), return a human-readable message listing which
    year(s) of students are actually allowed.
    Uses the same batch-year → year-in-program conversion as the recommender.
    """
    def _ordinal(n):
        if n == 1: return "1st"
        if n == 2: return "2nd"
        if n == 3: return "3rd"
        if n == 4: return "4th"
        if n == 5: return '5th'
        return f"{n}th"
    academic_year_start = ACADEMIC_YEAR_START

    def get_specificity(rule):
        score = 0
        if rule[0] != 'ALL': score += 1
        if rule[1] != 'ALL': score += 1
        if rule[2] != 'ALL': score += 1
        return score

    def test_single_year(Degree, year, department, restrictions):
        matching_rules = []
        for r in restrictions:
            if r[0] in (year, 'ALL') and r[1] in (department, 'ALL') and r[2] in (Degree, 'ALL'):
                matching_rules.append(r)
        
        if not matching_rules:
            has_allowed_rule = any(r[3] == 'Allowed' for r in restrictions)
            return 'Deny' if has_allowed_rule else 'Allowed'
        
        max_spec = max(get_specificity(r) for r in matching_rules)
        best_rules = [r for r in matching_rules if get_specificity(r) == max_spec]
        actions = [r[3] for r in best_rules]
        if 'Deny' in actions:
            return 'Deny'
        return 'Allowed'

    max_yip = 5 if Degree == 'Dual Degree (B.Tech. + M.Tech.)' else 4
    year_labels = []
    
    # Test each possible year in program (1 to max_yip) to see if it is Allowed
    for yip in range(1, max_yip + 1):
        batch_yr = academic_year_start - yip + 1
        status = test_single_year(Degree, str(batch_yr), department, restrictions)
        if status == 'Allowed':
            year_labels.append((_ordinal(yip), yip))

    year_labels.sort(key=lambda x: x[1])
    labels = [y[0] for y in year_labels]

    if not labels:
        return 'Restricted'
    if len(labels) == 1:
        return f"Available for {labels[0]} year students only"
    if len(labels) == 2:
        return f"Available for {labels[0]} and {labels[1]} year students only"
    return f"Available for {', '.join(labels[:-1])}, and {labels[-1]} year students only"

def check_restriction(Degree,year,department,course_code, data=None, is_minor=False, division=None):
    if data is None:
        data = data_modified
    year=str(year)
    course_code_norm = str(course_code).replace(" ", "").upper().strip()
    # Check if course_code exists in the data
    if course_code_norm not in data['CourseCodeNorm'].values:
        return 'Not in available data'

    subset = data[data['CourseCodeNorm'] == course_code_norm]
    if division is not None:
        div_row = subset[subset['Division'].astype(str).str.strip() == str(division).strip()]
        if not div_row.empty:
            rows_to_check = div_row
        else:
            rows_to_check = subset
    elif is_minor:
        minor_row = subset[subset['Division'].astype(str).str.strip() == 'M']
        if not minor_row.empty:
            rows_to_check = minor_row
        else:
            rows_to_check = subset
    else:
        regular_rows = subset[subset['Division'].astype(str).str.strip() != 'M']
        if not regular_rows.empty:
            rows_to_check = regular_rows
        else:
            return 'Restricted to minor students'

    def evaluate_single_row(restrictions):
        # If no restriction
        if (len(restrictions) == 0) or (isinstance(restrictions, float) and pd.isna(restrictions)) or (isinstance(restrictions, str) and restrictions.lower() == 'no restrictions'):
            return 'Valid'
        elif isinstance(restrictions, str):
            return 'Restricted'

        # Support all degrees! No hardcoded lists.
        allowed_groups = []
        for j in restrictions:
            if j[3] == 'Allowed':
                parts = []
                if j[2] != 'ALL': parts.append(j[2])
                if j[1] != 'ALL': parts.append(j[1])
                if j[0] != 'ALL': parts.append(f"{j[0]}")
                allowed_groups.append(', '.join(parts) if parts else 'specific students')
        if allowed_groups:
            restricted_msg = f"Open only to {' / '.join(allowed_groups)}"
        else:
            restricted_msg = 'Restricted'

        def get_specificity(rule):
            score = 0
            if rule[0] != 'ALL': score += 1
            if rule[1] != 'ALL': score += 1
            if rule[2] != 'ALL': score += 1
            return score

        def evaluate_rules(Degree, year, department, restrictions):
            matching_rules = []
            for r in restrictions:
                if r[0] in (year, 'ALL') and r[1] in (department, 'ALL') and r[2] in (Degree, 'ALL'):
                    matching_rules.append(r)
            
            if not matching_rules:
                has_allowed_rule = any(r[3] == 'Allowed' for r in restrictions)
                return 'Deny' if has_allowed_rule else 'Allowed'
            
            max_spec = max(get_specificity(r) for r in matching_rules)
            best_rules = [r for r in matching_rules if get_specificity(r) == max_spec]
            
            actions = [r[3] for r in best_rules]
            if 'Deny' in actions:
                return 'Deny'
            return 'Allowed'

        status = evaluate_rules(Degree, year, department, restrictions)
        
        if status == 'Allowed':
            return 'Valid'
            
        branch_allowed = False
        max_yip = 5 if Degree == 'Dual Degree (B.Tech. + M.Tech.)' else 4
        academic_year_start = ACADEMIC_YEAR_START
        for yip in range(1, max_yip + 1):
            batch_yr = academic_year_start - yip + 1
            if evaluate_rules(Degree, str(batch_yr), department, restrictions) == 'Allowed':
                branch_allowed = True
                break
                
        if branch_allowed:
            return _build_year_restriction_msg(restrictions, department, Degree)
            
        return restricted_msg

    results = []
    for _, row in rows_to_check.iterrows():
        res = evaluate_single_row(row['Restriction'])
        if res == 'Valid':
            return 'Valid'
        results.append(res)

    for r in results:
        if 'year students' in r or r == 'Restricted':
            return r
    return results[0] if results else 'Restricted'

#check prerequsite
def check_prereq(course_code,course_hist,degree = None, department=None, data=None, history_known=True):
    if data is None:
        data = df_prereq
    # history_known=False (guest session): there is no course record to check against, so course
    # prerequisites are treated as met; instructor-consent rules still apply.
    # Normalize course_code to a stripped uppercase code (without spaces)
    course_code = str(course_code).replace(" ", "").upper().strip()
    # Normalize course_hist to a set of stripped uppercase codes (without spaces)
    course_hist = {str(c).replace(" ", "").upper() for c in course_hist if c}
    # Check if course_code exists in the data
    #course_hist is course history of student
    if course_code not in data['CourseCode'].values: # No prereq
        return 'Valid', None, None

    # Fetch prerequsite course code and instructor approval status
    rows = data[data['CourseCode'] == course_code]

    # 1. Department applicability: Keep only rows whose scope covers this student
    if department is not None and 'Applicable forDepartment(s)' in data.columns:
        rows = rows[rows['Applicable forDepartment(s)'].apply(
            lambda s: _dept_scope_ok(s, course_code, department))]
        if rows.empty:
            return 'Valid', None, None

    # 2. Program applicability : Similar to Department applicability
    if degree and 'Applicable forprogram(s)' in data.columns:
        preferred = rows[rows['Applicable forprogram(s)'].str.contains(degree, na=False, regex=False)]
        if len(preferred) > 0:
            rows = preferred

    # 3. Prefer the prerequisite row when both Types survive scoping
    pr_rows = rows[rows['Type'] == 'prerequiste']
    eq_rows = rows[rows['Type'] == 'equivalent']

    _eqpat = r'(?:[A-Z]{2,3}\d{3,4})'
    for _, _erow in eq_rows.iterrows():
        _enorm  = re.sub(r'\s+(\d)', r'\1', str(_erow['Courses']).upper())
        for _ec in re.findall(_eqpat, _enorm):
            if _ec in course_hist:
                return f'Equivalent course already completed: {_ec}.', None, None

    # Several prerequisite rows can survive scoping: meeting ANY one of them is enough.
    # Rows that list no course are ignored when another row lists one (a blank row does not
    # waive the real prerequisite). If none is met, report the first row's result.
    candidate_rows = [r for _, r in pr_rows.iterrows()] if len(pr_rows) > 0 else [rows.iloc[0]]
    with_courses = [r for r in candidate_rows if _lists_courses(r['Courses'])]
    if with_courses:
        candidate_rows = with_courses
    first_result = None
    for row in candidate_rows:
        result = _check_prereq_row(row, course_code, course_hist, history_known)
        if not result[0].startswith('Prerequisite not met'):
            return result
        if first_result is None:
            first_result = result
    return first_result


def _lists_courses(prereq):
    """True if a prerequisite-sheet cell names at least one course code."""
    return not pd.isna(prereq) and bool(re.search(r'[A-Z]{2,3}\s?\d{3,4}', str(prereq).upper()))


def _approval_status(approval, extra_status):
    """Status once the course prerequisites are met: instructor approval, else any unmet remark prerequisite."""
    if approval == 'Required':
        return 'Instructor approval required'
    if approval == 'Conditional':
        return 'Instructor approval is conditional'
    return extra_status or 'Valid'


_PREREQ_TOKEN = re.compile(r'[A-Z]{2,3}\d{3,4}|AND|OR|\(|\)')


def _insert_implicit_operators(tokens):
    """
    The prerequisite sheet sometimes omits an operator ('( A OR B C OR D )').
    Insert the operator that bracket group uses everywhere else; if the group uses no
    operator or both, insert AND (the strictest reading: taking every course satisfies any reading).
    """
    group_ops = defaultdict(set)    # bracket group id -> explicit operators used in it
    token_group = []                 # group each token belongs to ('(' belongs to the enclosing group)
    stack, next_id = [0], 1
    for tok in tokens:
        if tok == '(':
            token_group.append(stack[-1])
            stack.append(next_id)
            next_id += 1
        elif tok == ')':
            if len(stack) > 1:
                stack.pop()
            token_group.append(stack[-1])
        else:
            token_group.append(stack[-1])
            if tok in ('AND', 'OR'):
                group_ops[stack[-1]].add(tok)

    out = []
    for i, tok in enumerate(tokens):
        prev = tokens[i - 1] if i else None
        if prev is not None and prev not in ('AND', 'OR', '(') and tok not in ('AND', 'OR', ')'):
            ops = group_ops[token_group[i]]
            out.append(next(iter(ops)) if len(ops) == 1 else 'AND')
        out.append(tok)
    return out


def _prereq_expression_met(expr, course_hist):
    """
    Evaluate a prerequisite expression such as 'PH110 AND PH114 AND ( PH217 OR PH251 )'
    against the set of completed course codes. AND binds tighter than OR; brackets group.
    Raises ValueError if the expression is not well formed (e.g. unbalanced brackets).
    """
    raw = _PREREQ_TOKEN.findall(expr)
    # A doubled operator is a typo in the sheet ('DS 604 OR OR CS 709'): read it once
    raw = [t for i, t in enumerate(raw) if not (t in ('AND', 'OR') and i and raw[i - 1] == t)]
    tokens = _insert_implicit_operators(raw)
    pos = 0

    def parse_or():
        nonlocal pos
        value = parse_and()
        while pos < len(tokens) and tokens[pos] == 'OR':
            pos += 1
            rhs = parse_and()
            value = value or rhs
        return value

    def parse_and():
        nonlocal pos
        value = parse_operand()
        while pos < len(tokens) and tokens[pos] == 'AND':
            pos += 1
            rhs = parse_operand()
            value = value and rhs
        return value

    def parse_operand():
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError(f"unexpected end of prerequisite expression: {expr!r}")
        tok = tokens[pos]
        pos += 1
        if tok == '(':
            value = parse_or()
            if pos >= len(tokens) or tokens[pos] != ')':
                raise ValueError(f"unbalanced brackets in prerequisite expression: {expr!r}")
            pos += 1
            return value
        if tok in ('AND', 'OR', ')'):
            raise ValueError(f"unexpected {tok!r} in prerequisite expression: {expr!r}")
        return tok in course_hist

    result = parse_or()
    if pos != len(tokens):
        raise ValueError(f"could not parse prerequisite expression: {expr!r}")
    return result


def _check_prereq_row(row, course_code, course_hist, history_known=True):
    """Prerequisite status of a single prerequisite-sheet row: (status, remark, minor_prereq)."""
    prereq   = row['Courses']
    approval = row['InstructorConsent']
    type_    = row['Type']
    remark_raw = row['Remark']

    remark = (None if (pd.isna(remark_raw) or str(remark_raw).strip().upper() == 'NA')
          else re.sub(r'(\w)â(\w)', r"\1'\2",
                      str(remark_raw).strip()
                      .replace('&gt;', '>').replace('&lt;', '<').replace('&amp;', '&')))
    minor_prereq = None
    extra_prereqs = []
    remark_has_approval = False

    if remark:
        m_match = re.search(
            r'((?:[A-Z]{2,3}\s?\d{3,4}M?(?:\s+and\s+)?)+)\s+(?:are|is)\s+(?:a\s+)?pre-?req',
            remark, re.IGNORECASE
        )
        if m_match:
            codes = re.findall(r'[A-Z]{2,3}\s?\d{3,4}M?', m_match.group(1))
            minor_prereq = ' AND '.join(c.replace(' ', '') for c in codes)

        raw_codes = re.findall(r'[A-Z]{2,3}\s?\d{3,4}M?', remark)
        remark_codes = [c.replace(' ', '') for c in raw_codes]
        existing_codes = ([] if pd.isna(prereq) else
            re.findall(r'[A-Z]{2,3}\d{3,4}M?',
                       re.sub(r'\s+(\d)', r'\1', str(prereq).upper())))
        extra_prereqs = [c for c in remark_codes
                         if c not in existing_codes and c.rstrip('M') not in existing_codes
                        and c != course_code.replace(' ', '')]

        remark_has_approval = bool(re.search(
            r"instructor'?s?\s+(?:approval|consent)|approval\s+required|requires?\s+.*consent",
            remark, re.IGNORECASE
        ))

        stripped = re.sub(r'[A-Z]{2,3}\s?\d{3,4}M?', '', remark)
        stripped = re.sub(r'\s+', ' ', stripped).strip(' .,')
        if extra_prereqs:
        # Sentence-level: strip whole approval-containing sentences
            after_approval = re.sub(r"[^.]*instructor'?s?\s+(?:approval|consent)[^.]*\.?",
                            '', stripped, flags=re.IGNORECASE)
            
        else:
           # Phrase-level: strip only the core approval phrase itself
            after_approval = re.sub(
                r"(?:\w+\s+)?(?:need\s+)?instructor'?s?\s+(?:approval|consent)(?:\s+required)?",
                '', stripped, flags=re.IGNORECASE
            )
        
        after_approval = re.sub(r'\s+', ' ', after_approval).strip(' .,')
        remark = remark if len(after_approval) > 20 else None

    extra_status = None
    if extra_prereqs:
        missing = [c for c in extra_prereqs
                   if c not in course_hist and c.rstrip('M') not in course_hist]
        if missing:
            extra_status = f'Prerequisite not met. You need to complete {" AND ".join(missing)}. Contact Department Office for more info.'

    if remark_has_approval and approval not in ('Required', 'Conditional'):
        approval = 'Required'

    if not history_known:
        extra_status = None
    
    if isinstance(prereq, str):
        prereq = re.sub(r'\s+(\d)', r'\1', prereq).upper()

    # Equivalent courses — inverted logic
    if type_ == 'equivalent':
        equiv_codes = re.findall(r'(?:[A-Z]{2,3}\d{3,4})', str(prereq).upper())
        for eq in equiv_codes:
            if eq in course_hist:
                return f'Equivalent course already completed: {eq}.', remark, minor_prereq
        return extra_status or 'Valid', remark, minor_prereq

    # Blank cells => Instructor approval required
    if pd.isna(prereq):
        if extra_status:
            return extra_status, remark, minor_prereq
        return 'Instructor approval required', remark, minor_prereq

    if not history_known:
        return _approval_status(approval, None), remark, minor_prereq

    try:
        met = _prereq_expression_met(str(prereq), course_hist)
    except ValueError:
        # Malformed expression: only certain to be met if every listed course has been taken
        listed = _PREREQ_TOKEN.findall(str(prereq))
        codes = [t for t in listed if t not in ('AND', 'OR', '(', ')')]
        met = bool(codes) and all(c in course_hist for c in codes)
    if not met:
        return f'Prerequisite not met. You need to complete {prereq}. Contact Department Office for more info.', remark, minor_prereq
    return _approval_status(approval, extra_status), remark, minor_prereq

def check_clash(course_code, core_slot_to_courses):
    labels = extract_slot_labels(course_meta.get(course_code, {}).get("slot", ""))
    return clashing_core(labels, core_slot_to_courses)
    
def norm_code(x):
    s = str(x).replace(" ", "").upper().strip()
    return re.sub(r'-\d{4}$', '', s)

# ── High-Demand courses ──────────────────────────────────
high_demand_codes = set()
if os.path.exists(HIGH_DEMAND_COURSES_PATH):
    _df_hd_courses = pd.read_csv(HIGH_DEMAND_COURSES_PATH)
    high_demand_codes = set(_df_hd_courses["Course Code"].apply(norm_code))
else:
    print(f"[WARNING] {HIGH_DEMAND_COURSES_PATH} not found -- no courses will be tagged high-demand.")

high_demand_criteria = {}
if os.path.exists(HIGH_DEMAND_CRITERIA_PATH):
    _df_hd_criteria = pd.read_csv(HIGH_DEMAND_CRITERIA_PATH)
    _df_hd_criteria["_code_norm"] = _df_hd_criteria["Course Code"].apply(norm_code)
    for code, group in _df_hd_criteria.groupby("_code_norm"):
        high_demand_criteria[code] = group[
            ["Batch Year", "Department", "Program", "Acad Category", "Lower CPI", "Upper CPI"]
        ].fillna("").to_dict("records")
else:
    print(f"[WARNING] {HIGH_DEMAND_CRITERIA_PATH} not found -- Path 4 will tag "
          f"courses as high-demand but won't enforce any Batch/Department/CPI "
          f"criteria until this file exists.")


def _criteria_list(cell):
    return [x.strip() for x in str(cell or "").split(",") if x.strip()]


def _compact_values(values, cap=12):
    """['2015', '2016', ..., '2024'] -> '2015-2024'; long lists are cut to `cap` entries."""
    vals = list(dict.fromkeys(values))
    if all(v.isdigit() for v in vals):
        nums = sorted({int(v) for v in vals})
        parts, start, prev = [], None, None
        for n in nums + [None]:
            if start is None:
                start = prev = n
            elif n is not None and n == prev + 1:
                prev = n
            else:
                if start == prev:
                    parts.append(str(start))
                elif prev == start + 1:
                    parts += [str(start), str(prev)]
                else:
                    parts.append(f"{start}-{prev}")
                start = prev = n
        vals = parts
    if len(vals) > cap:
        return ", ".join(vals[:cap]) + f" and {len(vals) - cap} more"
    return _join_and(vals)


def _join_and(items):
    items = list(dict.fromkeys(items))
    if not items:
        return ""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _criteria_rejection_detail(rows, degree, year, department):
    """
    One short sentence saying who the course IS open to, in the style of the other eligibility messages.
    Looks at the criteria rows that come closest to fitting the student (most of Batch / Department /
    Program fit) and names the field(s) that rule the student out:
        "Open only to students of batches 2015-2024 (B.Tech., Computer Science and Engineering)."
        "Open only to students of A, B and C (B.Tech., batch 2025)."
    When the closest rows miss in different ways, the closest open combinations are listed instead.
    """
    degree, year, department = str(degree).strip(), str(year).strip(), str(department).strip()
    cols = ("Batch Year", "Department", "Program")

    def flags(r):
        b = str(r.get("Batch Year", "")).strip().upper() in ("ALL", "") or _cell_has(r.get("Batch Year", ""), year)
        d = (not r.get("Department")) or _cell_has(r["Department"], department)
        g = (not r.get("Program")) or _cell_has(r["Program"], degree)
        return (b, d, g)

    scored = [(r, flags(r)) for r in rows]
    best = max(sum(f) for _, f in scored)
    closest = [(r, f) for r, f in scored if sum(f) == best]
    fail_sets = {tuple(c for c, ok in zip(cols, f) if not ok) for _, f in closest}

    def vals(col):
        return [v for r, _ in closest for v in _criteria_list(r.get(col))]

    if len(fail_sets) == 1:
        failing = list(next(iter(fail_sets)))
        who = f"{_join_and(vals('Program'))} students" if "Program" in failing else "students"
        if "Batch Year" in failing:
            bv = vals("Batch Year")
            who += f" of batch{'' if len(set(bv)) == 1 else 'es'} {_compact_values(bv).replace(' and ', ' and ')}".replace("-", "\u2013")
        if "Department" in failing:
            who += f" {'from' if 'Batch Year' in failing else 'of'} {_join_and(vals('Department'))}"
        ctx = []
        if "Program" not in failing and any(_criteria_list(r.get("Program")) for r, _ in closest):
            ctx.append(degree)
        if "Batch Year" not in failing and any(str(r.get("Batch Year") or "").strip().upper() not in ("", "ALL") for r, _ in closest):
            ctx.append(f"batch {year}")
        if "Department" not in failing and any(_criteria_list(r.get("Department")) for r, _ in closest):
            ctx.append(department)
        return f"Open only to {who}" + (f" ({', '.join(ctx)})" if ctx else "") + "."

    combos = []
    for r, _ in closest:
        prog = _join_and(_criteria_list(r.get("Program")))
        dept = _join_and(_criteria_list(r.get("Department")))
        batch = _compact_values(_criteria_list(r.get("Batch Year")), cap=6).replace("-", "\u2013")
        who = f"{prog} students" if prog else "students"
        if dept:
            who += f" of {dept}"
        if batch and batch.upper() != "ALL":
            who += f" (batch {batch})"
        combos.append(who)
    combos = list(dict.fromkeys(combos))
    shown = "; ".join(combos[:3]) + (f"; and {len(combos) - 3} more" if len(combos) > 3 else "")
    return f"Open only to {shown}."


def check_high_demand(course_code, degree, year, department):
    """
    Batch Year / Department / Degree eligibility for
    High-Demand courses, sourced from the Pre-Registration Criteria page.

    Returns:
        None    -- not a high-demand course.
        'Valid' -- eligible under at least one criteria row (or no data on file).
        <str>   -- a rejection reason, same convention as check_restriction/check_prereq.
    """
    code = norm_code(course_code)
    if code not in high_demand_codes:
        return None

    rows = high_demand_criteria.get(code, [])
    if not rows:
        return 'Valid'

    for row in rows:
        if _criteria_row_matches(row, degree, year, department):
            return 'Valid'

    _detail = _criteria_rejection_detail(rows, degree, year, department).strip()
    return _detail or 'Not eligible for this High-Demand course under the current Pre-Registration Criteria.'


def _cell_has(cell, value):
    """True if `value` is one of the ', '-separated entries of a criteria cell. Exact match: a plain
    substring test lets 'B.Tech.' match 'Dual Degree (B.Tech. + M.Tech.)' and 'Chemistry' match
    'Chemistry and Biochemistry'."""
    return str(value).strip() in [x.strip() for x in str(cell).split(",")]


def _criteria_row_matches(row, degree, year, department):
    batch_ok = str(row["Batch Year"]).strip().upper() in ("ALL", "") or _cell_has(row["Batch Year"], year)
    dept_ok  = not row["Department"] or _cell_has(row["Department"], department)
    prog_ok  = not row["Program"] or _cell_has(row["Program"], degree)
    return batch_ok and dept_ok and prog_ok


# ── HASMED and Minor rounds of the External ASC pre-registration page ──
# (same Batch / Department / Program columns as the High-Demand criteria; every row is an "Allow" row)
prereg_round_criteria = {}      # normalised code -> list of rows
prereg_round_of = {}            # normalised code -> "HASMED" / "Minor"
if os.path.exists(PREREG_CRITERIA_PATH):
    _df_prc = pd.read_csv(PREREG_CRITERIA_PATH, dtype=str)
    _df_prc["_code_norm"] = _df_prc["Course Code"].apply(norm_code)
    for _code, _grp in _df_prc.groupby("_code_norm"):
        prereg_round_criteria[_code] = _grp[["Batch Year", "Department", "Program", "Acad Category", "Lower CPI", "Upper CPI"]].fillna("").to_dict("records")
        prereg_round_of[_code] = str(_grp["Round"].iloc[0])
else:
    print(f"[WARNING] {PREREG_CRITERIA_PATH} not found -- HASMED / Minor round criteria will not be enforced.")


def check_prereg_round(course_code, degree, year, department):
    """
    Batch / Department / Degree eligibility for courses listed in the HASMED or Minor round of the
    External ASC pre-registration page.
    None -> not listed there; 'Valid' -> open to this student; <str> -> rejection reason.
    (Academic standing and CPI are shown on that page but this app has no such inputs, so they are not checked.)
    """
    code = norm_code(course_code)
    rows = prereg_round_criteria.get(code)
    if not rows:
        return None
    if any(_criteria_row_matches(r, degree, year, department) for r in rows):
        return 'Valid'

    _detail = _criteria_rejection_detail(rows, degree, year, department).strip()
    return _detail or f'Not eligible for this {prereg_round_of.get(code, "")} course under the current Pre-Registration Criteria.'.replace("  ", " ")


def in_prereg_html(course_code):
    """True when PREREG_MODE is on and the course is listed on the External ASC page
    (High-Demand table, HASMED round or Minor round). For those courses the page, not the
    regular course metadata, decides who may apply and whether prerequisites are enforced."""
    if not PREREG_MODE:
        return False
    code = norm_code(course_code)
    return code in high_demand_codes or code in prereg_round_criteria


def get_core_courses_for_bucket(degree, department, batch_year):
    """
    Returns core courses for the upcoming semester based on
    degree, department and batch year.
    Slot numbers are looked up from running_slot_map where available.
    """
    from datetime import datetime
    current_year = datetime.now().year
 
    # Compute year of study from batch year and current semester
    try:
        batch = int(batch_year)
    except (TypeError, ValueError):
        return []
 
    year_of_study = ACADEMIC_YEAR_START - batch + 1
 
    # CSV Degree → CSV Branch exact match required
    degree_map = {
        'B.Tech.':      'B.Tech.',
        'B.S.':         'B.S.',
        'Dual Degree':  'Dual Degree (B.Tech. + M.Tech.)',
    }
    csv_degree = degree_map.get(str(degree).strip(), str(degree).strip())
 
    mask = (
        (df_core_sem['Degree']  == csv_degree)  &
        (df_core_sem['Branch']  == str(department).strip()) &
        (df_core_sem['Year']    == year_of_study)
    )
    rows = df_core_sem[mask]
 
    if rows.empty:
        return []
 
    result = []
    for _, row in rows.iterrows():
        code = str(row['Course Code']).strip()
        # Look up slot from running courses; take first slot found
        slot_nums = running_slot_map.get(code.replace(" ", "").upper(), set())
        slot_num  = next(iter(slot_nums), 'N/A')
        try:
            credits = int(str(row.get('Credits', 6)).strip() or 6)
        except (ValueError, TypeError):
            credits = 6
        result.append({
            'code':        code,
            'name':        str(row['Course Name']).strip(),
            'credits':     credits,
            'slot_num':    slot_num,
            'course_type': str(row['Course Type']).strip(),
            'type':        'core',
            'is_minor':    False,
            'tag':         'core',
        })
    return result

# Minor courses support

# Build course name lookup from running courses + metadata CSV.
_course_name_map: dict = {}
_cn_col = next((c for c in df.columns if 'course name' in c.lower()), None)
if _cn_col:
    for _, _r in df.iterrows():
        _code = str(_r['Course Code']).replace(" ", "").upper().strip()
        _name = str(_r.get(_cn_col, '')).strip()
        if _code and _name and _name.lower() not in ('nan', ''):
            _course_name_map.setdefault(_code, _name)

# Courses listed on the External ASC minor pre-registration page WITHOUT the "Course has Pre-requisites/Equivalent" note 
# External ASC does not enforce prereqs for these in minor pre-registration, so neither do we.
if PREREG_MODE:
    try:
        _df_prereg = pd.read_csv(PREREG_MINOR_PATH)
        PREREG_PREREQ_EXEMPT = {
            str(r['Course Code']).replace(' ', '').upper().strip()
            for _, r in _df_prereg.iterrows()
            if str(r['Prereq_Note']).strip().lower() == 'no'
        }
        PREREG_MINOR_CODES = {str(c).replace(' ', '').upper().strip() for c in _df_prereg['Course Code']}
        print(f"[SUCCESS] Minor pre-reg prereq exemptions loaded: {len(PREREG_PREREQ_EXEMPT)} courses.")
    except Exception as e:
        print(f"[WARNING] Failed to load minor pre-reg exemptions: {e}")
        PREREG_PREREQ_EXEMPT = set()
        PREREG_MINOR_CODES = set()
else:
    PREREG_PREREQ_EXEMPT = set()
    PREREG_MINOR_CODES = set()


def prereg_prereq_exempt(course_code):
    """External ASC does not enforce prerequisites for the courses on its pre-registration page.
    Minor-round courses follow the Prereq_Note column of ASC_Prereg_Minor_2026-27.csv (set a course
    to 'Yes' there to enforce its prerequisites); High-Demand and HASMED courses are always exempt."""
    if not PREREG_MODE:
        return False
    code = norm_code(course_code)
    if code in PREREG_MINOR_CODES:
        return code in PREREG_PREREQ_EXEMPT
    return code in high_demand_codes or code in prereg_round_criteria

try:
    from config import MINOR_COURSES_PATH as _MINOR_PATH, RUNNING_COURSES_PATH as _META_PATH
    _df_meta_raw = pd.read_csv(_META_PATH)
    for _, _r in _df_meta_raw.iterrows():
        _code = str(_r.get('Course Code', '')).replace(" ", "").upper().strip()
        _name = str(_r.get('Course Name', '')).strip()
        if _code and _name and _name.lower() not in ('nan', ''):
            _course_name_map.setdefault(_code, _name)
    _df_minor = pd.read_csv(_MINOR_PATH)
    print(f"[SUCCESS] Minor courses loaded: {len(_df_minor)} rows, "
          f"name map: {len(_course_name_map)} entries.")
except Exception as _me:
    print(f"[WARNING] Minor courses/metadata load failed: {_me}")
    _df_minor = pd.DataFrame(
        columns=['Degree', 'Branch', 'Specialization', 'Type', 'Course Code', 'Remarks']
    )

_MINOR_DEPT_ALIASES: dict = {
    # CMInDS
    'cminds':                                  'Centre for Machine Intelligence and Data Science',
    'c-minds':                                 'Centre for Machine Intelligence and Data Science',
    'centre for machine intelligence':         'Centre for Machine Intelligence and Data Science',
    'centre for machine intelligence and data science':'Centre for Machine Intelligence and Data Science',
    'machine intelligence and data science':   'Centre for Machine Intelligence and Data Science',
    'machine intelligence':                    'Centre for Machine Intelligence and Data Science',
    'data science':                            'Centre for Machine Intelligence and Data Science',
    'ds':                                      'Centre for Machine Intelligence and Data Science',
    # CSE
    'cs':                                      'Computer Science and Engineering',
    'cse':                                     'Computer Science and Engineering',
    'comp sci':                                'Computer Science and Engineering',
    'computer science':                        'Computer Science and Engineering',
    'computer science and engineering':        'Computer Science and Engineering',
    # EE
    'ee':                                      'Electrical Engineering',
    'elec':                                    'Electrical Engineering',
    'electrical engineering':                  'Electrical Engineering',
    'electrical':                              'Electrical Engineering',
    # ME
    'me':                                      'Mechanical Engineering',
    'mechanical engineering':                  'Mechanical Engineering',
    'mechanical':                              'Mechanical Engineering',
    'mech':                                    'Mechanical Engineering',
    # MEMS
    'mm':                                      'Metallurgical Engineering and Materials Science',
    'metallurgical engineering and materials science':'Metallurgical Engineering and Materials Science',
    'metallurgical engineering':               'Metallurgical Engineering and Materials Science',
    'metallurgical':                           'Metallurgical Engineering and Materials Science',
    'metallurgy':                              'Metallurgical Engineering and Materials Science',
    'materials science':                       'Metallurgical Engineering and Materials Science',
    'mems':                                    'Metallurgical Engineering and Materials Science',
    # Chemistry
    'ch':                                      'Chemistry',
    'chem':                                    'Chemistry',
    'chemistry':                               'Chemistry',
    # Maths
    'ma':                                      'Mathematics',
    'mathematics':                             'Mathematics',
    'math':                                    'Mathematics',
    'maths':                                   'Mathematics',
    # Physics
    'ph':                                      'Physics',
    'phy':                                     'Physics',
    'ep':                                      'Physics',
    'engineering physics':                     'Physics',
    'physics':                                 'Physics',
    # Economics
    'ec':                                      'Economics',
    'eco':                                     'Economics',
    'econ':                                    'Economics',
    'economics':                               'Economics',
    # Management
    'mg':                                      'Shailesh J. Mehta School of Management',
    'som':                                     'Shailesh J. Mehta School of Management',
    'mgmt':                                    'Shailesh J. Mehta School of Management',
    'sjmsom':                                  'Shailesh J. Mehta School of Management',
    'shailesh j. mehta school of management':  'Shailesh J. Mehta School of Management',
    'management':                              'Shailesh J. Mehta School of Management',
    # Entrepreneurship
    'ent':                                     'Desai Sethi School of Entrepreneurship',
    'dsse':                                    'Desai Sethi School of Entrepreneurship',
    'desai sethi school of entrepreneurship':  'Desai Sethi School of Entrepreneurship',
    'entrepreneurship':                        'Desai Sethi School of Entrepreneurship',
    # Statistics
    'si':                                      'Statistics',
    'stat':                                    'Statistics',
    'stats':                                   'Statistics',
    'statistics':                              'Statistics',
    # Biosciences
    'bb':                                      'Biosciences and Bioengineering',
    'bio':                                     'Biosciences and Bioengineering',
    'bsbe':                                    'Biosciences and Bioengineering',
    'biosciences and bioengineering':          'Biosciences and Bioengineering',
    'biosciences':                             'Biosciences and Bioengineering',
    'bioengineering':                          'Biosciences and Bioengineering',
    # Aerospace
    'ae':                                      'Aerospace Engineering',
    'aero':                                    'Aerospace Engineering',
    'aerospace engineering':                   'Aerospace Engineering',
    'aerospace':                               'Aerospace Engineering',
    # Systems & Control
    'sc':                                      'Centre for Systems and Control',
    'syscon':                                  'Centre for Systems and Control',
    'centre for systems and control':          'Centre for Systems and Control',
    'systems and control':                     'Centre for Systems and Control',
    # GNR
    'csre':                                    'Centre of Studies in Resources Engineering',
    'geoinformatics':                          'Centre of Studies in Resources Engineering',
    'gnr':                                     'Centre of Studies in Resources Engineering',
    'centre of studies in resources engineering':'Centre of Studies in Resources Engineering',
    'resources engineering':                   'Centre of Studies in Resources Engineering',
    # Robotics
    'robotics':                                'Robotics',
    # IEOR
    'ie':                                      'Industrial Engineering and Operations Research',
    'ieor':                                    'Industrial Engineering and Operations Research',
    'industrial engineering and operations research':'Industrial Engineering and Operations Research',
    'industrial engineering':                  'Industrial Engineering and Operations Research',
    'operations research':                     'Industrial Engineering and Operations Research',
}


def detect_minor_intent(query):
    if not query:
        print("empty query")
        return None, None

    ql = query.lower()
    matched = None
    best_len = 0

    for alias, branch in _MINOR_DEPT_ALIASES.items():
        # whole-word match, so short abbreviations ('ae', 'ec', 'me', 'ie', ...) don't fire inside other words
        if not re.search(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])', ql):
            continue
        print("matched alias:", alias)
        if len(alias) > best_len:
            matched = branch
            best_len = len(alias)

    return matched, matched


def build_minor_candidates(branch: str, degree: str) -> list:
    """
    Return running-semester courses for the given
    branch, filtered to those offered this term.
    Each dict matches the desired_courses format expected by recommender().
    PS / Semantic scoring does not apply in minor mode.
    """
    if _df_minor.empty or not branch:
        return []

    mask_deg = _df_minor['Degree'] == degree
    if not mask_deg.any():
        mask_deg = _df_minor['Degree'] == 'B.Tech.'
    subset = _df_minor[mask_deg & (_df_minor['Branch'] == branch)]

    # Build a lookup of normalized running course codes -> actual course code in course_meta
    running_normalized = {k.replace(" ", "").upper(): k for k in course_meta.keys()}

    candidates, seen = [], set()
    for _, row in subset.iterrows():
        code = str(row['Course Code']).strip()
        if code.startswith('All ') or code in seen:
            continue
        seen.add(code)

        code_norm = code.replace(" ", "").upper()
        if code_norm not in running_normalized:          # not offered this semester → skip
            continue
        actual_code = running_normalized[code_norm]
        
        # Enforce Minor/Elective variant only for courses that have
        # historically had an M-tagged variant.

        # Running-semester divisions
        divs = course_divisions.get(actual_code, [])

        has_minor_division = any(d["is_minor"] for d in divs)
        has_regular_division = any(not d["is_minor"] for d in divs)

        # Curriculum requirement
        course_type = str(row["Type"]).strip().lower() if pd.notna(row["Type"]) else ""
        expects_minor = None
        if "minor" in course_type:
            expects_minor = True
        else:
            expects_minor = False

        # Only enforce variant matching if this course has ever existed as an M-tagged course.
        if code_norm in courses_with_minor_variant:

            if expects_minor and not has_minor_division:
                continue

            if not expects_minor and not has_regular_division:
                continue

        candidates.append({
            'code':         actual_code,
            'name':         _course_name_map.get(actual_code.replace(" ", "").upper(), _course_name_map.get(code.replace(" ", "").upper(), '')),
            'score':        0.0,
            'raw_rrf':      None,            # None → scores hidden in template
            'raw_ps':       None,
            'raw_ts':       None,
            'minor_type':   str(row['Type']).strip()    if pd.notna(row['Type'])    else 'Minor',
            'minor_remark': str(row['Remarks']).strip() if pd.notna(row['Remarks']) else '',
        })
    return candidates

# ── Comprehensive remark-abbreviation → full department name (dropdown value) ─
_REMARK_DEPT_ABBREVS: dict = dict(DEPT_CODE_TO_NAME)   # shared table in departments.py (current ASC names)

# Reverse map: full dept name → set of abbreviations used in remark text
_DEPT_TO_ABBREVS: dict = {}
for _abbr, _full in _REMARK_DEPT_ABBREVS.items():
    _DEPT_TO_ABBREVS.setdefault(_full, set()).add(_abbr)

def _dept_scope_ok(scope, course_code, student_department):
    s = str(scope or '').strip().lower()
    if not s or s.startswith('all') or s == 'nan':
        return True
    _m = re.match(r'[A-Za-z]+', str(course_code).strip())
    prefix = _m.group(0).upper() if _m else ''
    is_self = prefix in _DEPT_TO_ABBREVS.get(student_department, set())
    if s.startswith('self'):
        return is_self
    if s.startswith('other'):
        return not is_self
    return True


def _sentence_applies(sentence: str, student_dept: str) -> bool:
    """
    Returns True if this remark sentence is relevant to student_dept.

    1. Find all '[ABBREV] students' tokens  →  positive_depts
    2. Find all 'non-[ABBREV]' tokens       →  negated_depts
    3. Remove negated from positive (guards against 'non-IEOR students'
       putting IEOR in the positive set via the word-boundary match).
    4. No recognised abbreviations in either set → universal → True.
    5. Only negated  → True when student is in NONE of negated_depts.
    6. Only positive → True when student is in ONE of positive_depts.
    7. Mixed / unknown dept → True (safe default).
    """
    s = sentence.strip()

    positive = (
        set(re.findall(r'\b([A-Z]{2,6})\s+students\b', s))
        & set(_REMARK_DEPT_ABBREVS)
    )
    negated = (
        set(re.findall(r'[Nn]on-([A-Z]{2,6})', s))
        & set(_REMARK_DEPT_ABBREVS)
    )
    positive -= negated   # e.g. 'non-IEOR students' must not land in positive

    if not positive and not negated:
        return True       # no dept marker → universal

    student_abbrevs = _DEPT_TO_ABBREVS.get(student_dept)
    if not student_abbrevs:
        return True       # unknown dept → show everything (safe default)

    if negated and not positive:
        return not bool(student_abbrevs & negated)

    if positive and not negated:
        return bool(student_abbrevs & positive)

    return True           # mixed case → safe default


def parse_minor_remark(remark: str, course_hist: list, department: str = '') -> dict:
    """
    Classify a minor-program remark into actionable display categories,
    filtered to only the sentences relevant to the student's department.

    Returns a dict with keys:
      prereq_unmet  – explicit prerequisite language + course not yet done
      warning       – exclusion / cannot-count language
      note          – general informational text
    """
    out: dict = {'prereq_unmet': None, 'warning': None, 'note': None}
    if not remark or str(remark).strip().lower() in ('nan', 'none', ''):
        return out
    remark = str(remark).strip()

    # ── Department-aware sentence filtering ──────────────────────────────────
    sentences = re.split(r'(?<=\.)\s+', remark)
    kept = [s for s in sentences if _sentence_applies(s, department)]
    if not kept:
        return out          # nothing relevant for this student's department
    remark = ' '.join(kept)
    # ────────────────────────────────────────────────────────────────────────

    rl = remark.lower()

    # 1. Explicit prerequisite language
    prereq_m = re.search(
        r'([A-Z]{2,3}\s?\d{3,4})\s+(?:is\s+(?:a\s+)?)?(?:mandatory\s+)?prerequisite\s+for'
        r'|must\s+(?:first\s+)?complete\s+([A-Z]{2,3}\s?\d{3,4})\s+before'
        r'|([A-Z]{2,3}\s?\d{3,4})\s+is\s+(?:a\s+)?pre-?req(?:uisite)?',
        remark, re.IGNORECASE
    )
    if prereq_m:
        codes = re.findall(r'[A-Z]{2,3}\s?\d{3,4}', prereq_m.group(0))
        norm_hist = {c.replace(' ', '').upper() for c in course_hist}
        missing   = [c for c in codes if c.replace(' ', '').upper() not in norm_hist]
        if missing:
            out['prereq_unmet'] = (
                f"Minor requirement not met. Complete {', '.join(missing)} first"
            )
        out['note'] = remark
        return out

    # 2. Exclusion / cannot-count language → ⚠ warning
    if re.search(
        r'cannot\s+be\s+counted|not\s+be\s+counted|excluded|not\s+allowed|'
        r'cannot\s+count|will\s+not\s+count',
        rl
    ):
        out['warning'] = remark
        return out

    # 3. Everything else → ℹ note
    out['note'] = remark
    return out

_SLOT_HUMAN_LABELS = {
    'L1': 'Mon 2:00–5:00 PM (L1)',
    'L2': 'Tue 2:00–5:00 PM (L2)',
    'L3': 'Thu 2:00–5:00 PM (L3)',
    'L4': 'Fri 2:00–5:00 PM (L4)',
    'L5': 'Wed 9:30 AM–12:30 PM (L5)',
    'L6': 'Fri 9:30 AM–12:30 PM (L6)',
    'LX': 'Wed 2:00–5:00 PM (LX)',
    '1':  'Slot 1 (Mon/Tue/Thu 9:30 AM)',
    '2':  'Slot 2 (Mon/Tue/Thu 10:35 AM)',
    '3':  'Slot 3 (Mon/Tue/Thu 11:35 AM)',
    '4':  'Slot 4 (Tue/Thu 8:00 AM)',
    '5':  'Slot 5 (Wed/Fri 8:00 AM)',
    '6':  'Slot 6 (Wed/Fri 9:30 AM)',
    '7':  'Slot 7 (Wed/Fri 11:05 AM)',
    '8':  'Slot 8 (Mon/Thu 2:00 PM)',
    '9':  'Slot 9 (Mon/Thu 3:30 PM)',
    '10': 'Slot 10 (Tue/Fri 2:00 PM)',
    '11': 'Slot 11 (Tue/Fri 3:30 PM)',
    '12': 'Slot 12 (Mon/Tue/Thu 5:05 PM)',
    'X':  'Slot X (Wed 2:00–5:00 PM)',
    'X1': 'Wed 2:00 PM (X1)', 'X2': 'Wed 3:00 PM (X2)', 'X3': 'Wed 4:00 PM (X3)',
    'XA': 'Wed 5:05 PM (XA)', 'XB': 'Fri 5:05 PM (XB)', 'XE': 'Mon 8:00 AM (XE)',
}

# ── Branch-wise division allocation for multi-division core courses ─────────
CORE_DIVISION_BRANCHES = {
    'DE250': {
        'S1': {'EE', 'EP', 'ES', 'EC'},
        'S2': {'CL', 'ME'},
    },
    'EC101': {
        'S1': {'AE', 'CS', 'EN', 'CH'},
        'S2': {'CE', 'GP', 'IDC', 'MM', 'IE'},
    },
}


def _core_divisions_for_student(div_map, divs, student_abbrevs):
    """
    Divisions of a branch-allocated core course that apply to this student.
    A division listed in `div_map` applies only to the branches named there. A division that is NOT
    listed (e.g. EC 101's blank-division section) is the section for everyone else, so it applies
    only when the student's branch is not named under any listed division.
    """
    def key(d):
        return str(d.get('division', '')).strip().upper()
    mine = [d for d in divs if key(d) in div_map and (student_abbrevs & div_map[key(d)])]
    if mine:
        return mine
    return [d for d in divs if key(d) not in div_map]
def _human_slot_text(slot_labels):
    return ', '.join(_SLOT_HUMAN_LABELS.get(s, f'Slot {s}') for s in slot_labels)


def _get_core_course_ambiguous_options(code_key, student_abbrevs):
    """
    If a core course has >1 distinct timetable option for this student
    (either multiple divisions with different slots, or an undivided row with
    multiple 3-hour lab slots like ME 213), return a list of selectable options:
      [{"label": "...", "slots": ["L1"]}, ...]
    Otherwise return None (unambiguous single slot).
    """
    divs = course_divisions.get(code_key, [])
    if not divs:
        return None

    reg_divs = [d for d in divs if not d.get('is_minor')] or divs

    # Apply branch-level division filter first if defined
    div_map = CORE_DIVISION_BRANCHES.get(code_key)
    if div_map:
        filtered = _core_divisions_for_student(div_map, reg_divs, student_abbrevs)
        if filtered:
            reg_divs = filtered

    # Case A: multiple divisions with distinct non-empty slot sets
    distinct_slot_sets = {tuple(d.get('slot_labels') or []) for d in reg_divs if d.get('slot_labels')}
    if len(distinct_slot_sets) > 1:
        options = []
        seen = set()
        for d in reg_divs:
            labels = list(d.get('slot_labels') or [])
            if not labels:
                continue
            div_raw = str(d.get('division', '') or '').strip()
            div_clean = '' if div_raw.lower() in ('', 'nan', 'none') else div_raw
            key = (div_clean, tuple(labels))
            if key in seen:
                continue
            seen.add(key)
            slot_txt = _human_slot_text(labels)
            opt_label = f"{div_clean} — {slot_txt}" if div_clean else slot_txt
            options.append({"label": opt_label, "slots": labels})
        return options if len(options) > 1 else None

    # Case B: single/undivided row listing multiple 3-hour lab slots (e.g. ME 213, CL 232, IE 201)
    all_labs = sorted({lab for d in reg_divs for lab in (d.get('slot_labels') or []) if lab.startswith('L')})
    if len(all_labs) > 1:
        return [{"label": _SLOT_HUMAN_LABELS.get(lab, lab), "slots": [lab]} for lab in all_labs]

    return None


def get_ambiguous_core_slot_options(degree, department, batch_year, course_hist=None):
    """
    Returns the list of Spring/Autumn core courses for this student that have
    ambiguous section or lab slots so the UI can let the student pick their slot.
    """
    try:
        batch = int(batch_year)
    except (TypeError, ValueError):
        return []

    year_in_program = ACADEMIC_YEAR_START - batch + 1
    if year_in_program <= 1:
        return []
    degree_map = {
        'B.Tech.':      'B.Tech.',
        'B.S.':         'B.S.',
        'Dual Degree':  'Dual Degree (B.Tech. + M.Tech.)',
    }
    csv_degree = degree_map.get(str(degree).strip(), str(degree).strip())

    mask = (
        (df_core_sem['Degree'] == csv_degree) &
        (df_core_sem['Branch'] == str(department).strip()) &
        (df_core_sem['Year']   == year_in_program)
    )
    rows = df_core_sem[mask]
    if rows.empty:
        return []

    hist_norm = {norm_code(c) for c in (course_hist or []) if c}
    student_abbrevs = _DEPT_TO_ABBREVS.get(str(department).strip(), set())

    result = []
    seen_codes = set()
    for _, row in rows.iterrows():
        code_orig = str(row['Course Code']).strip()
        code_key = code_orig.replace(" ", "").upper()
        if code_key in seen_codes or norm_code(code_orig) in hist_norm:
            continue
        seen_codes.add(code_key)

        options = _get_core_course_ambiguous_options(code_key, student_abbrevs)
        if options:
            result.append({
                "code": code_orig,
                "code_key": code_key,
                "name": str(row.get('Course Name', '')).strip(),
                "options": options,
            })
    return result


def _pick_default_division(cands, all_divs, filt):
    """Choose the division a card opens on.
    cands: the preferred divisions (regular or Minor, each with 'clashes_with'); all_divs: every division.
    With slot/day filters in the query, prefer a division that satisfies them (non-clashing first); otherwise
    fall back to the usual rule (first non-clashing division). Returns (default_div, candidates_considered)."""
    if filt:
        from model.recommender import division_matches_filters
        fits = [d for d in cands if division_matches_filters(d, filt)] or \
               [d for d in all_divs if division_matches_filters(d, filt)]
        if fits:
            return next((d for d in fits if not d['clashes_with']), fits[0]), fits
    return next((d for d in cands if not d['clashes_with']), cands[0]), cands

def recommender(student_id, Degree, year, department, desired_courses, manual_course_history=None, w_rrf=1, w_ps=0, prefer_minor_division = False, core_slot_choices=None, history_known=True):
    """
    student_id       : string (email prefix)
    Degree           : string (e.g. 'B.Tech.')
    year             : string or int (e.g. '2' or 2)
    department       : string (e.g. 'ME', 'CS')
    desired_courses  : list of course codes (from NLP / preference model)

    returns          : list of eligible course codes
    """
    # 1. Course history: the caller's list (app.py parses the history sheet properly, or the
    #    student typed it in) wins; the rough sheet parse above is only a fallback.
    if manual_course_history is not None:
        course_hist = manual_course_history
        history_source = "manual"
    elif student_id in data_dict:
        course_hist = data_dict[student_id]
        history_source = "auto"
    else:
        return {"need_manual_history": True}
    

    # Build slot-number → core course name map for this student
    academic_year_start = ACADEMIC_YEAR_START
    
    try:
        year_val = int(year)
    except (ValueError, TypeError):
        clean_sid = str(student_id).strip()
        if clean_sid and len(clean_sid) >= 2 and clean_sid[:2].isdigit():
            year_val = 2000 + int(clean_sid[:2])
        else:
            year_val = ACADEMIC_YEAR_START - 2 # Assume 3rd year default fallback
            
    year_in_program = academic_year_start - year_val + 1
    core_mask = (
        (df_core_sem['Branch']  == department) &
        (df_core_sem['Degree']  == Degree) &
        (df_core_sem['Year'] == year_in_program)
    )
    dept_core = df_core_sem[core_mask]

    all_core_codes = {
        norm_code(str(row['Course Code']))
        for _, row in df_core[
            (df_core['Branch'] == department) &
            (df_core['Degree'] == Degree)
        ].iterrows()
    }

    course_hist_norm = {norm_code(c) for c in course_hist}
    student_abbrevs = _DEPT_TO_ABBREVS.get(department, set())
    norm_choices = {}
    if isinstance(core_slot_choices, dict):
        for k, v in core_slot_choices.items():
            ck = str(k).replace(" ", "").upper().strip()
            if isinstance(v, list):
                norm_choices[ck] = [str(s).strip().upper() for s in v if str(s).strip()]
            elif isinstance(v, str) and v.strip():
                norm_choices[ck] = [v.strip().upper()]
            else:
                norm_choices[ck] = []

    core_slot_to_courses = {}
    seen_core_keys = set()
    for _, crow in dept_core.iterrows():
        code_norm = norm_code(crow['Course Code'])
        code_orig = str(crow['Course Code']).strip()
        code_key = code_orig.replace(" ", "").upper()
        if code_norm in course_hist_norm or code_key in seen_core_keys:
            continue
        seen_core_keys.add(code_key)

        # 1. If the user explicitly picked a section/lab slot, respect it
        if norm_choices.get(code_key):
            for sn in norm_choices[code_key]:
                bucket = core_slot_to_courses.setdefault(sn, [])
                if code_orig not in bucket:
                    bucket.append(code_orig)
            continue

        # 2. "Not sure" (or no pick) on a course with several competing section/lab slots:
        #    check against ALL of its possible slots, so a clash is flagged if the course
        #    could be in any of them.
        _amb_opts = _get_core_course_ambiguous_options(code_key, student_abbrevs)
        if _amb_opts is not None:
            for _o in _amb_opts:
                for sn in _o["slots"]:
                    bucket = core_slot_to_courses.setdefault(sn, [])
                    if code_orig not in bucket:
                        bucket.append(code_orig)
            continue

        div_map  = CORE_DIVISION_BRANCHES.get(code_key)
        divs     = course_divisions.get(code_key, [])
        if div_map and divs:
            # Only the division(s) allocated to this student's branch contribute slots
            for d in _core_divisions_for_student(div_map, divs, student_abbrevs):
                for sn in (d.get('slot_labels') or []):
                    bucket = core_slot_to_courses.setdefault(sn, [])
                    if code_orig not in bucket:
                        bucket.append(code_orig)
        else:
            for sn in running_slot_map.get(code_key, set()):
                bucket = core_slot_to_courses.setdefault(sn, [])
                if code_orig not in bucket:
                    bucket.append(code_orig)

    eligible_courses = []
    rejected_courses = []
    i_a_r_courses = []
    t_s_c_courses = []
    
    desired_courses = apply_grade_boost(desired_courses, w_ps)
    # 2. Loop over model-recommended courses
    seen_codes = set()
    for course in desired_courses:
        course_code = str(course["code"]).replace(" ", "").upper().strip()
        if course_code in seen_codes:
            continue
        seen_codes.add(course_code)

        # some course names are NaN for some reason, this deals with that 
        course_name = course.get("name")
        if not isinstance(course_name, str) or pd.isna(course_name) or not course_name.strip():
            course_name = _course_name_map.get(course_code, "")
        # ignores any courses with the below words (for future DAV members, remove this and see what semantic search gives to know why its there)
        blacklist = ["SEMINAR", "MINI PROJECT", "SUPERVISED", "BTP"]
        if any(term in course_name.upper() for term in blacklist):
            continue

        if re.search(r'\bPROJECT\s*(I{1,3}|[1-4])?\s*$', course_name.upper()):
           continue
        
        if norm_code(course_code) in all_core_codes:
            continue

        # Pre-compute division metadata once per course, filtering out divisions restricted for this student
        raw_divs = course_divisions.get(course_code, [])
        valid_divs = []
        _html_course = in_prereg_html(course_code)
        for d in raw_divs:
            if _html_course:
                # listed on the External ASC page: its criteria (checked below) replace the regular restriction
                valid_divs.append((d, 'Valid'))
                continue
            div_status = check_restriction(
                Degree=Degree,
                year=year,
                department=department,
                course_code=course_code,
                division=d['division']
            )
            if div_status == 'Valid' or 'year students' in div_status or div_status == 'Restricted':
                valid_divs.append((d, div_status))

        if not valid_divs:
            continue

        if norm_code(course_code) in course_hist_norm:
            continue

        course["high_demand"] = PREREG_MODE and norm_code(course_code) in high_demand_codes
        course["prereg_round"] = PREREG_MODE and norm_code(course_code) in prereg_round_criteria and not course["high_demand"]

        # One entry per course: all divisions (regular, S1/S2.., and Minor) stay together so the
        # card shows a division dropdown (same behaviour as the 'main' branch).
        # In minor mode the Minor division is listed first (stable sort: the rest keep their order).
        _ordered_divs = sorted(valid_divs, key=lambda vd: not vd[0]['is_minor']) if prefer_minor_division else valid_divs
        variants_to_eval = [(False, _ordered_divs)]

        meta = course_meta.get(course_code, {})

        for is_minor_variant, v_valid_divs in variants_to_eval:
            divs = [vd[0] for vd in v_valid_divs]
            has_minor  = any(d['is_minor'] for d in divs)
            minor_only = all(d['is_minor'] for d in divs) and bool(divs)
            first_div  = next((d for d in divs if d['is_minor'] == bool(prefer_minor_division)), divs[0])

            # 3. Check restriction -- for High-Demand courses, the Pre-Registration
            # Criteria takes precedence over the regular course-metadata
            # Restriction column whenever the two disagree.
            r_status = 'Valid' if any(vd[1] == 'Valid' for vd in v_valid_divs) else v_valid_divs[0][1]

            if course["high_demand"]:
                hd_status = check_high_demand(course_code, Degree, year, department)
                if hd_status is not None:
                    r_status = hd_status
            elif course["prereg_round"]:
                pr_status = check_prereg_round(course_code, Degree, year, department)
                if pr_status is not None:
                    r_status = pr_status

            if r_status != 'Valid':
                if 'year students' in r_status or r_status == 'Restricted' or course["high_demand"] or course["prereg_round"]:
                    print(course_code, "(M)" if is_minor_variant else "", "GOING TO REJECTED")
                    rejected_courses.append({
                        "code": course_code,
                        "name": course_name,
                        "divisions":  divs,
                        "has_minor":  has_minor,
                        "minor_only": minor_only,
                        "high_demand": course["high_demand"],
                        "slot": first_div.get("slot", meta.get("slot", "N/A")),
                        "instructor": first_div.get("instructor", meta.get("instructor", "N/A")),
                        "description": first_div.get("description", meta.get("description", "")),
                        "credits": first_div.get("credits", meta.get("credits", 6)),
                        "equiv": equiv_map.get(course_code.replace(' ', ''), {'regular': [], 'minor': []}),
                        "score": course.get("score", 0),
                        "reason": r_status,
                        "raw_rrf": course.get("raw_rrf"),
                        "raw_ps": course.get("raw_ps"),
                        "norm_rrf": course.get("norm_rrf"),
                        "norm_ps": course.get("norm_ps"),
                        "final_score": course.get("raw_ts"),
                        "grade_stats": grade_stats_db.get(course_code, None),
                        "minor_remark": course.get("minor_remark")
                    })
                continue

            # 4. Check prerequisite
            if prereg_prereq_exempt(course_code): # External ASC Exemption (every course on the External ASC pre-registration page)
                p_status, p_remark, p_minor_prereq = 'Valid', '', None
            else:
                p_status, p_remark, p_minor_prereq = check_prereq(
                    course_code=course_code,
                    course_hist=course_hist,
                    degree = Degree,
                    department = department,
                    history_known = history_known
                )

            if p_status != 'Valid':
                if p_status == 'Instructor approval required' or p_status == 'Instructor approval is conditional':
                    divs_with_clash = [{
                        **d,
                        'clashes_with': clashing_core(d.get('slot_labels') or d.get('slot_num'), core_slot_to_courses),
                    } for d in divs]

                    if prefer_minor_division:
                        non_m = [d for d in divs_with_clash if d['is_minor']] or divs_with_clash
                    else:
                        non_m = [d for d in divs_with_clash if not d['is_minor']] or divs_with_clash
                    default_div, _considered = _pick_default_division(non_m, divs_with_clash, course.get("division_filter"))
                    all_clash = all(bool(d['clashes_with']) for d in _considered)
                    default_idx = next(i for i, d in enumerate(divs_with_clash) if d is default_div)

                    if all_clash:
                        t_s_c_courses.append({
                            "code": course_code,
                            "name": course_name,
                            "divisions": divs_with_clash,
                            "has_minor": has_minor,
                            "minor_only": minor_only,
                            "slot": default_div.get("slot", meta.get("slot", "N/A")),
                            "instructor": default_div.get("instructor", meta.get("instructor", "N/A")),
                            "description": default_div.get("description", meta.get("description", "")),
                            "credits": default_div.get("credits", meta.get("credits", 6)),
                            "default_idx": default_idx,
                            "equiv": equiv_map.get(course_code.replace(' ', ''), {'regular': [], 'minor': []}),
                            "score": course.get("score", 0),
                            "clashing_with": default_div['clashes_with'],
                            "raw_rrf": course.get("raw_rrf"),
                            "raw_ps": course.get("raw_ps"),
                            "norm_rrf": course.get("norm_rrf"),
                            "norm_ps": course.get("norm_ps"),
                            "final_score": course.get("raw_ts"),
                            "grade_stats": grade_stats_db.get(course_code, None),
                            "minor_remark": course.get("minor_remark"),
                            "high_demand": course["high_demand"],
                        })
                    else:
                        reason = (p_remark if p_remark
                                    else p_status if p_status == 'Instructor approval required'
                                    else p_status + '. Contact them for more info.' if p_status == 'Instructor approval is conditional'
                                    else '')
                        i_a_r_courses.append({
                            "code": course_code,
                            "name": course_name,
                            "divisions": divs_with_clash,
                            "has_minor": has_minor,
                            "minor_only": minor_only,
                            "slot": default_div.get("slot", meta.get("slot", "N/A")),
                            "instructor": default_div.get("instructor", meta.get("instructor", "N/A")),
                            "description": default_div.get("description", meta.get("description", "")),
                            "credits": default_div.get("credits", meta.get("credits", 6)),
                            "default_idx": default_idx,
                            "equiv": equiv_map.get(course_code.replace(' ', ''), {'regular': [], 'minor': []}),
                            "score": course.get("score", 0),
                            "reason": reason,
                            "remark": p_remark,
                            "minor_prereq": p_minor_prereq,
                            "raw_rrf": course.get("raw_rrf"),
                            "raw_ps": course.get("raw_ps"),
                            "norm_rrf": course.get("norm_rrf"),
                            "norm_ps": course.get("norm_ps"),
                            "final_score": course.get("raw_ts"),
                            "grade_stats": grade_stats_db.get(course_code, None),
                            "minor_remark": course.get("minor_remark"),
                            "high_demand": course["high_demand"],
                        })
                else:
                    rejected_courses.append({
                        "code": course_code,
                        "name": course_name,
                        "divisions": divs,
                        "has_minor": has_minor,
                        "minor_only": minor_only,
                        "slot": first_div.get("slot", meta.get("slot", "N/A")),
                        "instructor": first_div.get("instructor", meta.get("instructor", "N/A")),
                        "description": first_div.get("description", meta.get("description", "")),
                        "credits": first_div.get("credits", meta.get("credits", 6)),
                        "equiv": equiv_map.get(course_code.replace(' ', ''), {'regular': [], 'minor': []}),
                        "score": course.get("score", 0),
                        "reason": p_status,
                        "remark": p_remark,
                        "minor_prereq": p_minor_prereq,
                        "raw_rrf": course.get("raw_rrf"),
                        "raw_ps": course.get("raw_ps"),
                        "norm_rrf": course.get("norm_rrf"),
                        "norm_ps": course.get("norm_ps"),
                        "final_score": course.get("raw_ts"),
                        "grade_stats": grade_stats_db.get(course_code, None),
                        "minor_remark": course.get("minor_remark"),
                        "high_demand": course["high_demand"],
                    })
                continue

            # 5. Check slot clash, per division
            divs_with_clash = [{
                **d,
                'clashes_with': clashing_core(d.get('slot_labels') or d.get('slot_num'), core_slot_to_courses),
            } for d in divs]

            if prefer_minor_division:
                non_m   = [d for d in divs_with_clash if d['is_minor']] or divs_with_clash
            else:
                non_m   = [d for d in divs_with_clash if not d['is_minor']] or divs_with_clash
            default_div, _considered = _pick_default_division(non_m, divs_with_clash, course.get("division_filter"))
            all_clash   = all(bool(d['clashes_with']) for d in _considered)
            default_idx = next(i for i, d in enumerate(divs_with_clash) if d is default_div)

            entry = {
                "code":          course_code,
                "name":          course_name,
                "divisions":     divs_with_clash,
                "has_minor":     has_minor,
                "minor_only":    minor_only,
                "slot":          default_div.get("slot",        meta.get("slot", "N/A")),
                "instructor":    default_div.get("instructor",  meta.get("instructor", "N/A")),
                "description":   default_div.get("description", meta.get("description", "")),
                "credits":       default_div.get("credits",     meta.get("credits", 6)),
                "default_idx":   default_idx,
                "equiv":         equiv_map.get(course_code.replace(' ', ''), {'regular': [], 'minor': []}),
                "raw_rrf":       course.get("raw_rrf"),
                "raw_ps":        course.get("raw_ps"),
                "norm_rrf":      course.get("norm_rrf"),
                "norm_ps":       course.get("norm_ps"),
                "final_score":   course.get("raw_ts"),
                "grade_stats":   grade_stats_db.get(course_code, None),
                "minor_remark":  course.get("minor_remark"),
                "high_demand":   course["high_demand"],
            }

            if all_clash:
                t_s_c_courses.append({
                    **entry,
                    "clashing_with": default_div['clashes_with'],
                })
                continue

            # 6. Passed all checks
            eligible_courses.append(entry)
    # Flag half-semester courses (None = full-semester course)
    for _lst in (eligible_courses, i_a_r_courses, t_s_c_courses, rejected_courses):
        for _e in _lst:
            _hk = str(_e.get("code", "")).replace(" ", "").upper()
            _e["half_semester"] = half_semester_map.get(_hk)
    print("Eligible list:")
    print([c["code"] for c in eligible_courses])

    print("TSC list:")
    print([c["code"] for c in t_s_c_courses])

    print("IAR list:")
    print([c["code"] for c in i_a_r_courses])

    print("Rejected list:")
    print([c["code"] for c in rejected_courses])

    
    return {
        "course_history": course_hist,
        "history_source": history_source,
        "eligible": eligible_courses,
        "i_a_r": i_a_r_courses,
        "t_s_c": t_s_c_courses,
        "rejected": rejected_courses
    }


'''list_= recommender('24b0350','B.tech','2024','Chemical Engineering',['CS 213','SI 505','SI 427','CL 603','CL 688','SI 402'])
print(list_)'''


# ── Multi-semester state cache & thread-safe switcher ──────────────────────
_SEMESTER_LOCK = threading.RLock()
_STATE_KEYS = (
    'SEMESTER', 'ACADEMIC_YEAR_START', 'PREREG_MODE',
    'df', 'df_alt', 'df_prereq', 'df_core_sem', 'data_modified',
    'running_slot_map', 'course_meta', 'course_divisions',
    'half_semester_map', 'half_semester_known',
    'historical_divisions', 'courses_with_minor_variant',
    'm_tag_set', 'equiv_map', 'grade_stats_db', '_course_name_map',
    'high_demand_codes', 'high_demand_criteria',
    'prereg_round_criteria', 'prereg_round_of',
    'PREREG_PREREQ_EXEMPT', 'PREREG_MINOR_CODES',
)


def _snapshot_current_state():
    g = globals()
    return {k: g[k] for k in _STATE_KEYS}


def _apply_semester_state(state):
    g = globals()
    for k in _STATE_KEYS:
        g[k] = state[k]


def _parse_restrictions_column(series):
    restrictions_modified = []
    for i in series:
        if pd.isna(i):
            i_array_np_T = 'No restrictions'
        elif isinstance(i, str):
            s = i.strip()
            if not s or s == 'No restrictions':
                i_array_np_T = 'No restrictions'
            else:
                try:
                    i_array = ast.literal_eval(s)
                    i_array_np = np.array(i_array)
                    i_array_np_T = np.transpose(i_array_np)
                except Exception:
                    i_array_np_T = 'No restrictions'
        elif isinstance(i, np.ndarray):
            i_array_np_T = np.transpose(i)
        else:
            i_array_np_T = i
        restrictions_modified.append(i_array_np_T)
    return restrictions_modified


def _build_grade_stats_for(sources):
    year_data = {}
    for year_label, path in sources:
        try:
            df_g = pd.read_csv(path)
        except Exception:
            continue
        available = [c for c in _GRADE_ORDER if c in df_g.columns]
        num_cols = available + ['Total']
        df_g[num_cols] = df_g[num_cols].apply(pd.to_numeric, errors='coerce').fillna(0)
        for _, row in df_g.iterrows():
            code = str(row['Course Code']).replace(" ", "").upper().strip()
            division = str(row['Division']).strip() if 'Division' in df_g.columns else 'Main'
            total = row['Total']
            if total <= 0:
                continue
            grades = {col: int(row[col]) for col in available if row[col] > 0}
            if not grades:
                continue
            entry = {
                'division': division,
                'grades': grades,
                'total': int(total),
                'score_aa_ab': (row.get('AA', 0) + row.get('AB', 0)) / total,
                'pct_ap': round(row.get('AP', 0) / total * 100, 1),
                'pct_aa': round(row.get('AA', 0) / total * 100, 1),
                'pct_aa_ab': round((row.get('AA', 0) + row.get('AB', 0)) / total * 100, 1),
            }
            year_data.setdefault(code, {}).setdefault(year_label, []).append(entry)
    return year_data


def _build_semester_state(sem_key):
    key = resolve_semester_key(sem_key)
    sc = SEMESTER_REGISTRY[key]
    sem_name = sc['semester']
    ay_start = sc['academic_year_start']
    prereg_on = bool(_cfg.PREREG_MODE and sc.get('prereg'))

    courses_path = os.path.join(DATASET_DIR, sc['courses'])
    alt_path = os.path.join(DATASET_DIR, sc['alt_courses'])
    prereq_path = os.path.join(DATASET_DIR, sc['prereq'])

    s_df = normalize_running_df(courses_path)
    s_df_alt = normalize_running_df(alt_path) if os.path.exists(alt_path) else s_df.iloc[0:0].copy()
    s_prereq = pd.read_excel(prereq_path)
    s_prereq['CourseCode'] = s_prereq['CourseCode'].astype(str).str.replace(" ", "", regex=False).str.upper()
    s_core_sem = df_core[df_core['Sem'] == sem_name].copy()

    s_slot_map = {}
    s_raw = defaultdict(list)
    s_name_map = {}
    for _, row in s_df.iterrows():
        code = str(row['Course Code']).replace(" ", "").upper().strip()
        if not code:
            continue
        _sns = extract_slot_labels(row.get('Slot', ''))
        for _sn in _sns:
            s_slot_map.setdefault(code, set()).add(_sn)

        div = str(row.get('Division', '')).strip()
        _raw_cred = row.get('Credits', '')
        _cred_str = '' if pd.isna(_raw_cred) else str(_raw_cred).strip()
        try:
            _credits = int(float(_cred_str)) if _cred_str else 6
        except (ValueError, TypeError):
            _credits = 6
        s_raw[code].append({
            "slot":        str(row.get('Slot', 'N/A')),
            "slot_num":    extract_slot_num(row.get('Slot', '')),
            "slot_labels": sorted(_sns),
            "instructor":  ('N/A' if pd.isna(row.get('Instructor')) or not str(row.get('Instructor')).strip()
                            else str(row.get('Instructor')).strip()),
            "description": ('' if pd.isna(row.get('Description')) else str(row.get('Description')).strip()),
            "credits":     _credits,
            "division":    div,
            "is_minor":    (div == 'M'),
            "label":       ("Minor" if div == 'M' else "Elective" if not div else div.strip()),
        })
        _cn = str(row.get('Course Name', '')).strip()
        if _cn and _cn.lower() not in ('nan', ''):
            s_name_map.setdefault(code, _cn)

    s_course_meta = {}
    s_course_divisions = {}
    for code, rows in s_raw.items():
        s_course_divisions[code] = rows
        default = next((r for r in rows if not r['is_minor']), rows[0])
        s_course_meta[code] = {
            "slot":        default['slot'],
            "instructor":  default['instructor'],
            "description": default['description'],
            "credits":     default.get('credits', 6),
        }

    s_hs_map = {}
    s_hs_known = False
    if 'Venue' in s_df.columns:
        _hs_vals = {}
        for _hk, _hv in zip(s_df['Course Code'], s_df['Venue']):
            _hk = str(_hk).replace(' ', '').upper().strip()
            _hv = str(_hv).strip().split('\n')[-1].strip().lower().replace(' ', '')
            _hs_vals.setdefault(_hk, set()).add(_hv)
        s_hs_known = any(_v in ('fullsemester', 'firsthalf', 'secondhalf')
                         for _vs in _hs_vals.values() for _v in _vs)
        for _hk, _vals in _hs_vals.items():
            if _vals <= {'firsthalf'}:
                s_hs_map[_hk] = 'first'
            elif _vals <= {'secondhalf'}:
                s_hs_map[_hk] = 'second'
            elif _vals & {'firsthalf', 'secondhalf'}:
                s_hs_map[_hk] = ''
    elif 'Half Semester' in s_df.columns:
        s_hs_known = True
        for _hk, _hv in zip(s_df['Course Code'], s_df['Half Semester']):
            if str(_hv).strip().upper() in ('Y', 'YES', 'TRUE', '1'):
                s_hs_map[str(_hk).replace(' ', '').upper().strip()] = ''

    s_hist_divs = {}
    for meta_df in (s_df, s_df_alt):
        for _, row in meta_df.iterrows():
            cn = str(row["Course Code"]).strip().replace(" ", "").upper()
            s_hist_divs.setdefault(cn, set()).add(str(row.get("Division", "")).strip())
    s_minor_var = {c for c, ds in s_hist_divs.items() if "M" in ds and any(d != "M" for d in ds)}
    s_m_tag_set = {
        str(row['Course Code']).strip().replace(' ', '').upper()
        for _, row in s_df.iterrows()
        if str(row.get('Division', '')).strip() == 'M'
    }

    s_equiv_map = {}
    for _, erow in s_prereq[s_prereq['Type'] == 'equivalent'].iterrows():
        code = str(erow['CourseCode']).strip().replace(' ', '')
        raw = re.sub(r'\s+(\d)', r'\1', str(erow['Courses'])).upper()
        codes = _peq.findall(raw)
        s_equiv_map[code] = {
            'regular': [c for c in codes if c not in s_m_tag_set],
            'minor':   [c for c in codes if c in s_m_tag_set],
        }

    s_df['Restriction'] = _parse_restrictions_column(s_df['Restriction'])
    s_df['CourseCodeNorm'] = s_df['Course Code'].astype(str).str.replace(" ", "", regex=False).str.upper()
    s_data_modified = s_df.copy()

    grade_sources = [(lbl, os.path.join(DATASET_DIR, fn)) for lbl, fn in sc.get('grades', [])]
    s_grades = _build_grade_stats_for(grade_sources)

    s_hd_codes = set()
    s_hd_criteria = {}
    s_pr_criteria = {}
    s_pr_round = {}
    s_pr_exempt = set()
    s_pr_minor_codes = set()
    if prereg_on:
        ay_short = f"{ay_start}-{(ay_start + 1) % 100:02d}"
        hd_c_path = os.path.join(DATASET_DIR, f"high_demand_courses_{ay_short}.csv")
        hd_r_path = os.path.join(DATASET_DIR, f"high_demand_criteria_{ay_short}.csv")
        pr_r_path = os.path.join(DATASET_DIR, f"ASC_Prereg_Criteria_{ay_short}.csv")
        pr_m_path = os.path.join(DATASET_DIR, f"ASC_Prereg_Minor_{ay_short}.csv")
        if os.path.exists(hd_c_path):
            s_hd_codes = set(pd.read_csv(hd_c_path)["Course Code"].apply(norm_code))
        if os.path.exists(hd_r_path):
            _hd = pd.read_csv(hd_r_path)
            _hd["_code_norm"] = _hd["Course Code"].apply(norm_code)
            for _c, _g in _hd.groupby("_code_norm"):
                s_hd_criteria[_c] = _g[
                    ["Batch Year", "Department", "Program", "Acad Category", "Lower CPI", "Upper CPI"]
                ].fillna("").to_dict("records")
        if os.path.exists(pr_r_path):
            _prc = pd.read_csv(pr_r_path, dtype=str)
            _prc["_code_norm"] = _prc["Course Code"].apply(norm_code)
            for _c, _g in _prc.groupby("_code_norm"):
                s_pr_criteria[_c] = _g[
                    ["Batch Year", "Department", "Program", "Acad Category", "Lower CPI", "Upper CPI"]
                ].fillna("").to_dict("records")
                s_pr_round[_c] = str(_g["Round"].iloc[0])
        if os.path.exists(pr_m_path):
            _pm = pd.read_csv(pr_m_path)
            s_pr_exempt = {
                str(r['Course Code']).replace(' ', '').upper().strip()
                for _, r in _pm.iterrows()
                if str(r['Prereq_Note']).strip().lower() == 'no'
            }
            s_pr_minor_codes = {str(c).replace(' ', '').upper().strip() for c in _pm['Course Code']}

    return {
        'SEMESTER': sem_name,
        'ACADEMIC_YEAR_START': ay_start,
        'PREREG_MODE': prereg_on,
        'df': s_df,
        'df_alt': s_df_alt,
        'df_prereq': s_prereq,
        'df_core_sem': s_core_sem,
        'data_modified': s_data_modified,
        'running_slot_map': s_slot_map,
        'course_meta': s_course_meta,
        'course_divisions': s_course_divisions,
        'half_semester_map': s_hs_map,
        'half_semester_known': s_hs_known,
        'historical_divisions': s_hist_divs,
        'courses_with_minor_variant': s_minor_var,
        'm_tag_set': s_m_tag_set,
        'equiv_map': s_equiv_map,
        'grade_stats_db': s_grades,
        '_course_name_map': s_name_map,
        'high_demand_codes': s_hd_codes,
        'high_demand_criteria': s_hd_criteria,
        'prereg_round_criteria': s_pr_criteria,
        'prereg_round_of': s_pr_round,
        'PREREG_PREREQ_EXEMPT': s_pr_exempt,
        'PREREG_MINOR_CODES': s_pr_minor_codes,
    }


_ACTIVE_SEM_KEY = DEFAULT_SEMESTER_KEY
_SEMESTER_STATES = {DEFAULT_SEMESTER_KEY: _snapshot_current_state()}


def get_active_semester_key():
    return _ACTIVE_SEM_KEY


def get_semester_state(sem_key=None):
    key = resolve_semester_key(sem_key)
    with _SEMESTER_LOCK:
        if key not in _SEMESTER_STATES:
            _SEMESTER_STATES[key] = _build_semester_state(key)
        return _SEMESTER_STATES[key]


@contextmanager
def use_semester(sem_key=None):
    """Thread-safe context manager switching rules.py globals to the requested semester."""
    global _ACTIVE_SEM_KEY
    key = resolve_semester_key(sem_key)
    with _SEMESTER_LOCK:
        prev_key = _ACTIVE_SEM_KEY
        state = get_semester_state(key)
        if key != prev_key:
            _apply_semester_state(state)
            _ACTIVE_SEM_KEY = key
        try:
            yield state
        finally:
            if _ACTIVE_SEM_KEY != prev_key:
                _apply_semester_state(_SEMESTER_STATES[prev_key])
                _ACTIVE_SEM_KEY = prev_key
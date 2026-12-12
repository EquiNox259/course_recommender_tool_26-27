import ast
import numpy as np
import re, os
import pandas as pd
from config import RUNNING_COURSES_PATH, RUNNING_COURSES_PATH_ALT, PREREQ_PATH, CORE_COURSES_PATH, PREREG_MODE,   HIGH_DEMAND_COURSES_PATH, HIGH_DEMAND_CRITERIA_PATH, PREREG_MINOR_PATH, SEMESTER, ACADEMIC_YEAR_START, GRADES_SOURCES
from departments import DEPT_ABBREVS
from collections import defaultdict

df = pd.read_csv(RUNNING_COURSES_PATH)
df_alt = pd.read_csv(RUNNING_COURSES_PATH_ALT)
rename_map = {
    "Restrictions": "Restriction",
    "Course Description": "Description",
    "Instructor(s)": "Instructor",
    "Biometric Attendance Enabled?": "Biometric Attendance Enabled",
    "Division Defined": "Session/Division Defined",
    "Self-Study": "Self Study"
}
df.rename(columns=rename_map, inplace=True)
df_prereq = pd.read_excel(PREREQ_PATH)
df_prereq['CourseCode'] = df_prereq['CourseCode'].astype(str).str.replace(" ", "", regex=False).str.upper()
df_core = pd.read_csv(CORE_COURSES_PATH)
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
    for ln in lines[1:]:
        m = _SLOT_TOKEN_RE.search(ln)
        if m:
            labels.add(m.group(1).upper())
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
    _raw[code].append({
        "slot":        str(row.get('Slot',        'N/A')),
        "slot_num":    extract_slot_num(row.get('Slot', '')),
        "slot_labels": sorted(extract_slot_labels(row.get('Slot', ''))),
        "instructor":  str(row.get('Instructor',  'N/A')).strip(),
        "description": str(row.get('Description', '')),
        "credits":     int(float(str(row.get('Credits', '') or '').strip() or 6)),
        "division":    div,
        "is_minor":    (div == 'M'),
        "label":       ("Minor"   if div == 'M'
                        else "Elective" if not div
                        else div.strip()),
    })

course_meta      = {}
course_divisions = {}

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
# Rows of the running-courses sheet grouped by normalised course code (original row order kept),
# so check_restriction does a dict lookup instead of scanning the whole sheet on every call.
_restriction_rows = {code: rows for code, rows in data_modified.groupby('CourseCodeNorm', sort=False)}

# ── Grade statistics lookup (year-wise) ──────────────────────────
_GRADE_ORDER = ['AA', 'AB', 'AP', 'AU', 'BB', 'BC', 'CC', 'CD', 'DD', 'FF', 'FR', 'II', 'NP', 'PP']

def _build_grade_stats():
    year_data = {}
    for year_label, path in GRADES_SOURCES:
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


def _rule_specificity(rule):
    """Number of non-'ALL' fields among (year, department, degree) of a restriction rule."""
    return sum(1 for field in rule[:3] if field != 'ALL')


def _evaluate_restriction_rules(Degree, year, department, restrictions):
    """'Allowed' or 'Deny' for one student profile; the most specific matching rules win."""
    matching_rules = [r for r in restrictions
                      if r[0] in (year, 'ALL') and r[1] in (department, 'ALL') and r[2] in (Degree, 'ALL')]
    if not matching_rules:
        has_allowed_rule = any(r[3] == 'Allowed' for r in restrictions)
        return 'Deny' if has_allowed_rule else 'Allowed'

    max_spec = max(_rule_specificity(r) for r in matching_rules)
    actions = [r[3] for r in matching_rules if _rule_specificity(r) == max_spec]
    return 'Deny' if 'Deny' in actions else 'Allowed'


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

    max_yip = 5 if Degree == 'Dual Degree (B.Tech. + M.Tech.)' else 4
    year_labels = []

    # Test each possible year in program (1 to max_yip) to see if it is Allowed
    for yip in range(1, max_yip + 1):
        batch_yr = academic_year_start - yip + 1
        status = _evaluate_restriction_rules(Degree, str(batch_yr), department, restrictions)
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

def check_restriction(Degree, year, department, course_code, is_minor=False, division=None):
    year=str(year)
    course_code_norm = str(course_code).replace(" ", "").upper().strip()
    subset = _restriction_rows.get(course_code_norm)
    if subset is None:
        return 'Not in available data'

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

        if _evaluate_restriction_rules(Degree, year, department, restrictions) == 'Allowed':
            return 'Valid'

        max_yip = 5 if Degree == 'Dual Degree (B.Tech. + M.Tech.)' else 4
        academic_year_start = ACADEMIC_YEAR_START
        branch_allowed = any(
            _evaluate_restriction_rules(Degree, str(academic_year_start - yip + 1), department, restrictions) == 'Allowed'
            for yip in range(1, max_yip + 1)
        )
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
def check_prereq(course_code,course_hist,degree = None, department=None, data=df_prereq):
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
        result = _check_prereq_row(row, course_code, course_hist)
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
    tokens = _insert_implicit_operators(_PREREQ_TOKEN.findall(expr))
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


def _check_prereq_row(row, course_code, course_hist):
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
        batch_ok = row["Batch Year"] == "ALL" or str(year) in str(row["Batch Year"])
        dept_ok  = not row["Department"] or department in row["Department"]
        prog_ok  = not row["Program"] or degree in row["Program"]
        if batch_ok and dept_ok and prog_ok:
            return 'Valid'

    return 'Not eligible for this High-Demand course under the current Pre-Registration Criteria.'


def get_core_courses_for_bucket(degree, department, batch_year):
    """
    Returns core courses for the upcoming semester based on
    degree, department and batch year.
    Slot numbers are looked up from running_slot_map where available.
    """
    # Compute year of study from batch year and the configured academic year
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
        print(f"[SUCCESS] Minor pre-reg prereq exemptions loaded: {len(PREREG_PREREQ_EXEMPT)} courses.")
    except Exception as e:
        print(f"[WARNING] Failed to load minor pre-reg exemptions: {e}")
        PREREG_PREREQ_EXEMPT = set()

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


# Eligibility rules read 'ES' in remarks and course prefixes as Earth Sciences (owner's decision);
# the rest of the abbreviations come from the shared table.
_RULES_DEPT_ABBREVS = {**DEPT_ABBREVS, 'ES': 'Earth Sciences'}
_DEPT_TO_ABBREVS: dict = {}
for _abbr, _full in _RULES_DEPT_ABBREVS.items():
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


def _divisions_with_clashes(divs, core_slot_to_courses, prefer_minor=False):
    """
    Annotate each division with the core courses it clashes with and pick the default division.
    Only the preferred kind of division (regular, or M-tagged when prefer_minor) decides whether
    the course counts as clashing; falls back to all divisions if none of that kind exist.
    Returns (divisions_with_clash, all_clash, default_div, default_idx).
    """
    divs_with_clash = [{
        **d,
        'clashes_with': clashing_core(d.get('slot_labels') or d.get('slot_num'), core_slot_to_courses),
    } for d in divs]
    preferred = [d for d in divs_with_clash if d['is_minor'] == prefer_minor] or divs_with_clash
    all_clash = all(bool(d['clashes_with']) for d in preferred)
    default_div = next((d for d in preferred if not d['clashes_with']), preferred[0])
    default_idx = next(i for i, d in enumerate(divs_with_clash) if d is default_div)
    return divs_with_clash, all_clash, default_div, default_idx


def recommender(student_id, Degree, year, department, desired_courses, manual_course_history=None, w_rrf=1, w_ps=0, prefer_minor_division = False):
    """
    student_id       : string (email prefix)
    Degree           : string (e.g. 'B.Tech.')
    year             : string or int (e.g. '2' or 2)
    department       : string (e.g. 'ME', 'CS')
    desired_courses  : list of course codes (from NLP / preference model)

    returns          : list of eligible course codes
    """
    # 1. Course history (the caller passes the automatic history, or what the student typed in)
    if manual_course_history is None:
        return {"need_manual_history": True}
    course_hist = manual_course_history
    

    # Build slot-number → core course name map for this student
    academic_year_start = ACADEMIC_YEAR_START
    
    try:
        year_val = int(year)
    except (ValueError, TypeError):
        clean_sid = str(student_id).strip()
        if clean_sid and len(clean_sid) >= 2 and clean_sid[:2].isdigit():
            year_val = 2000 + int(clean_sid[:2])
        else:
            year_val = academic_year_start - 2  # Assume 3rd year default fallback
            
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

    # ── Branch-wise division allocation for multi-division core courses ─────────
    # Division label → dept abbreviations (same token set as departments.DEPT_ABBREVS).
    # Update per semester alongside the slot table.
    CORE_DIVISION_BRANCHES = {
        'DE250': {
            'S1': {'AE', 'CS', 'EN', 'CH'},
            'S2': {'CE', 'GP', 'MM', 'IE'},
        },
        
        'BB101': {
            'D1': {'CH', 'ME'},
            'D2': {'AE', 'EP', 'IE'},
            'S1': {'CL', 'MM'},
        },
    }

    course_hist_norm = {norm_code(c) for c in course_hist}
    student_abbrevs = _DEPT_TO_ABBREVS.get(department, set())
    core_slot_to_courses = {}
    for _, crow in dept_core.iterrows():
        code_norm = norm_code(crow['Course Code'])
        code_orig = str(crow['Course Code']).strip()
        if code_norm in course_hist_norm:
            continue
        code_key = code_orig.replace(" ", "").upper()
        div_map  = CORE_DIVISION_BRANCHES.get(code_key)
        divs     = course_divisions.get(code_key, [])
        if div_map and divs:
            # Only the division(s) allocated to this student's branch contribute slots
            for d in divs:
                allowed = div_map.get(str(d.get('division', '')).strip().upper())
                if allowed is None or (student_abbrevs & allowed):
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
    
    desired_courses.sort(key=lambda x: x.get("raw_ts", 0), reverse=True)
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
        for d in raw_divs:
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

        divs = [vd[0] for vd in valid_divs]
        has_minor  = any(d['is_minor'] for d in divs)
        minor_only = all(d['is_minor'] for d in divs) and bool(divs)

        if norm_code(course_code) in course_hist_norm:
            continue

        course["high_demand"] = PREREG_MODE and norm_code(course_code) in high_demand_codes

        # 3. Check restriction -- for High-Demand courses, the Pre-Registration
        # Criteria takes precedence over the regular course-metadata
        # Restriction column whenever the two disagree.
        r_status = 'Valid' if any(vd[1] == 'Valid' for vd in valid_divs) else valid_divs[0][1]

        if course["high_demand"]:
            hd_status = check_high_demand(course_code, Degree, year, department)
            if hd_status is not None:
                r_status = hd_status

        def entry(divisions, **extra):
            meta = course_meta.get(course_code, {})
            return {
                "code":         course_code,
                "name":         course_name,
                "divisions":    divisions,
                "has_minor":    has_minor,
                "minor_only":   minor_only,
                "slot":         meta.get("slot", "N/A"),
                "instructor":   meta.get("instructor", "N/A"),
                "description":  meta.get("description", ""),
                "equiv":        equiv_map.get(course_code, {'regular': [], 'minor': []}),
                "raw_rrf":      course.get("raw_rrf"),
                "raw_ps":       course.get("raw_ps"),
                "norm_rrf":     course.get("norm_rrf"),
                "norm_ps":      course.get("norm_ps"),
                "final_score":  course.get("raw_ts"),
                "grade_stats":  grade_stats_db.get(course_code, None),
                "minor_remark": course.get("minor_remark"),
                "high_demand":  course["high_demand"],
                **extra,
            }

        if r_status != 'Valid':
            if 'year students' in r_status or r_status == 'Restricted' or course["high_demand"]:
                print(course_code, "GOING TO REJECTED")
                rejected_courses.append(entry(divs, score=course.get("score", 0), reason=r_status))
            continue

        # 4. Check prerequisite
        if PREREG_MODE and prefer_minor_division and course_code in PREREG_PREREQ_EXEMPT: # External ASC Exemption
            p_status, p_remark, p_minor_prereq = 'Valid', '', None

        else:
            p_status, p_remark, p_minor_prereq = check_prereq(
                course_code=course_code,
                course_hist=course_hist,
                degree = Degree,
                department = department
            )

            if p_status != 'Valid':
                prereq_fields = dict(score=course.get("score", 0), remark=p_remark, minor_prereq=p_minor_prereq)

                if p_status == 'Instructor approval required' or p_status == 'Instructor approval is conditional':
                    divs_with_clash, all_clash, default_div, default_idx = _divisions_with_clashes(
                        divs, core_slot_to_courses, prefer_minor=prefer_minor_division)

                    if all_clash:
                        t_s_c_courses.append(entry(divs_with_clash, default_idx=default_idx,
                                                   score=course.get("score", 0),
                                                   clashing_with=default_div['clashes_with']))
                    else:
                        reason = (p_remark if p_remark
                                    else p_status if p_status == 'Instructor approval required'
                                    else p_status + '. Contact them for more info.' if p_status == 'Instructor approval is conditional'
                                    else '')
                        i_a_r_courses.append(entry(divs, reason=reason, **prereq_fields))

                else:
                    rejected_courses.append(entry(divs, reason=p_status, **prereq_fields))
                continue


        # 5. Check slot clash , per division, if applicable
        divs_with_clash, all_clash, default_div, default_idx = _divisions_with_clashes(divs, core_slot_to_courses)
        clash_entry = entry(divs_with_clash, default_idx=default_idx,
                            credits=course_meta.get(course_code, {}).get("credits", 6))

        if all_clash:
            t_s_c_courses.append({**clash_entry, "clashing_with": default_div['clashes_with']})
            continue

        # 6. Passed all checks
        eligible_courses.append(clash_entry)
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
        "eligible": eligible_courses,
        "i_a_r": i_a_r_courses,
        "t_s_c": t_s_c_courses,
        "rejected": rejected_courses
    }


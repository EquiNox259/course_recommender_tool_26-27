"""
Course catalogue for the browse page (/courses.html).

build_catalogue()  -> every running course with the metadata the page filters and sorts on.
student_statuses() -> per-course eligibility labels for one signed-in student, from the same
                      eligibility engine the recommender uses.
Uses no people-score data.
"""
import ast
import os
import re
import threading
from collections import defaultdict

import pandas as pd

import eligibility.rules as rules
from config import (
    DATASET_DIR, MINOR_COURSES_PATH, DEFAULT_SEMESTER_KEY,
    SEMESTER_REGISTRY, resolve_semester_key, list_semesters,
    PREREG_MODE as _CONFIG_PREREG_MODE,
)
from departments import DEPT_ABBREVS, DEPARTMENT_TO_CODE, DEPT_CODE_TO_NAME, canonical_department

# Prefix -> department name, only where the repo already names it (LLM prompt and department tables).
# 'ES' is left unnamed on purpose: its meaning differs between the eligibility rules and the recommender.
_PREFIX_NAMES = {code: name for name, code in DEPARTMENT_TO_CODE.items()}
_PREFIX_NAMES.update(DEPT_ABBREVS)
_PREFIX_NAMES.update({
    'DE':  'Industrial Design',
    'HS':  'Humanities and Social Sciences',
    'SI':  'Statistics',
    'DS':  'Centre for Machine Intelligence and Data Science',
    'ENT': 'Desai Sethi School of Entrepreneurship',
    'MG':  'Shailesh J. Mehta School of Management',
})
_PREFIX_NAMES.pop('ES', None)

_DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']
_GRADE_BANDS = ['AA', 'AB', 'BB', 'BC', 'CC', 'CD', 'DD', 'FF']
_VALID_CODE_RE = re.compile(r'^[A-Z]{2,5}\d{2,4}[A-Z]?$')
_BAD_TYPES = {'', '[]', 'M', 'S1', 'S2', 'S3', 'S4', 'D1', 'D2', 'nan', 'None'}
_UG_DEGREES = ('B.Tech.', 'Dual Degree (B.Tech. + M.Tech.)', 'B.S.')


def _clean_course_type(raw):
    s = str(raw or '').strip()
    if not s or s in _BAD_TYPES or s.startswith('[') or len(s) > 40:
        return ''
    return s


def _hhmm(minutes):
    return f"{minutes // 60}:{minutes % 60:02d}"


def _slot_time(label):
    """'6' -> 'Wed, Fri · 9:30–10:55'; '' if the slot has no fixed meetings."""
    meetings = rules._slot_meetings(label)
    if not meetings:
        return ''
    days = sorted({m[0] for m in meetings})
    starts = {m[1] for m in meetings}
    ends = {m[2] for m in meetings}
    day_txt = ', '.join(_DAY_NAMES[d] for d in days)
    if len(starts) == 1 and len(ends) == 1:
        return f"{day_txt} · {_hhmm(min(starts))}–{_hhmm(max(ends))}"
    return day_txt


def _slot_group(slot_num):
    """Filter bucket of a division's slot: '1'..'12', 'X', 'L' (any lab slot) or '' (no fixed slot)."""
    if not slot_num:
        return ''
    s = str(slot_num).upper()
    if s.startswith('L'):
        return 'L'
    m = re.match(r'(\d+)', s)
    if m:
        return m.group(1)
    return 'X' if s.startswith('X') else s


def _instructors(raw):
    """'I - Name\\nA - Other' -> ['Name', 'Other'] (role letters dropped, order kept)."""
    names = []
    for line in str(raw or '').splitlines():
        name = re.sub(r'^\s*[A-Z]\s*-\s*', '', line).strip()
        if name and name.lower() != 'nan' and name not in names:
            names.append(name)
    return names


def _level(code):
    m = re.search(r'(\d)\d*', code)
    return int(m.group(1)) * 100 if m else 0


def _terms(code):
    """Grade distribution per past offering, all divisions added together (oldest first)."""
    out = []
    for term, entries in sorted((rules.grade_stats_db.get(code) or {}).items()):
        dist = defaultdict(int)
        total = 0
        for e in entries:
            total += e['total']
            for g, n in e['grades'].items():
                dist[g] += n
        if total <= 0:
            continue
        out.append({
            "term":  term,
            "total": total,
            "aa_ab": round((dist.get('AA', 0) + dist.get('AB', 0)) / total * 100, 1),
            "dist":  {g: dist[g] for g in _GRADE_BANDS if dist.get(g)},
            "other": total - sum(dist.get(g, 0) for g in _GRADE_BANDS),
        })
    return out


def _parse_restriction_rows(raw):
    """Parse one cell of the Restrictions column into [(year, dept, degree, action), ...]."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return []
    text = str(raw).strip()
    if not text or text in ('[]', 'No restrictions', 'nan'):
        return []
    try:
        cols = ast.literal_eval(text)
        if not isinstance(cols, list) or len(cols) < 4:
            return []
        return [
            (str(r[0]).strip(), canonical_department(str(r[1]).strip()), str(r[2]).strip(), str(r[3]).strip())
            for r in zip(*cols)
        ]
    except Exception:
        return []


def _div_allows(rows, year, dept, degree):
    """Evaluate whether a division's restriction rows allow (year, dept, degree)."""
    if not rows:
        return True
    deny_all = False
    matched_allow = False
    matched_deny = False
    for yr, dp, deg, act in rows:
        if yr == 'ALL' and dp == 'ALL' and deg == 'ALL':
            if act == 'Deny':
                deny_all = True
            continue
        if (yr == 'ALL' or yr == year) and (dp == 'ALL' or dp == dept) and (deg == 'ALL' or deg == degree):
            if act == 'Allowed':
                matched_allow = True
            elif act == 'Deny':
                matched_deny = True
    if matched_allow:
        return True
    if matched_deny:
        return False
    return not deny_all


def _course_audience(sheet_rows, batch_years):
    """
    Compute structured audience filters for a course from its divisions' Restrictions cells:
      - open_years: batch years where at least one division is open to general UG students
      - only_depts: canonical department name(s) if every allowed rule restricts to specific dept(s)
    """
    parsed = [_parse_restriction_rows(r.get('Restrictions') or r.get('Restriction')) for r in sheet_rows]
    if not parsed:
        return list(batch_years), []

    open_years = []
    for y in batch_years:
        if any(any(_div_allows(rows, y, '__GENERAL__', deg) for deg in _UG_DEGREES) for rows in parsed):
            open_years.append(y)

    # A course is "only for <dept(s)>" when every division has a catch-all Deny and
    # all Allowed rows name specific department(s) (no dept == 'ALL' allowed rows).
    only_depts = set()
    all_dept_locked = True
    for rows in parsed:
        if not rows:
            all_dept_locked = False
            break
        deny_all = any(yr == 'ALL' and dp == 'ALL' and deg == 'ALL' and act == 'Deny' for yr, dp, deg, act in rows)
        allow_rows = [r for r in rows if r[3] == 'Allowed']
        if not deny_all or not allow_rows or any(r[1] == 'ALL' for r in allow_rows):
            all_dept_locked = False
            break
        for r in allow_rows:
            only_depts.add(r[1])
    return open_years, (sorted(only_depts) if all_dept_locked else [])


def _load_minor_basket():
    """course id -> sorted list of minor programme names from ASC_Minor_Courses.csv."""
    basket = defaultdict(set)
    try:
        dm = pd.read_csv(MINOR_COURSES_PATH).fillna('')
        for _, r in dm.iterrows():
            cid = str(r.get('Course Code', '')).replace(' ', '').upper().strip()
            branch = canonical_department(str(r.get('Branch', '')).strip())
            if cid and branch:
                basket[cid].add(branch)
    except Exception:
        pass
    return {cid: sorted(branches) for cid, branches in basket.items()}


def _build(sem_key):
    key = resolve_semester_key(sem_key)
    sc = SEMESTER_REGISTRY[key]
    sem_name = sc['semester']
    ay_start = sc['academic_year_start']
    prereg_on = bool(_CONFIG_PREREG_MODE and sc.get('prereg'))
    courses_path = os.path.join(DATASET_DIR, sc['courses'])

    with rules.use_semester(key):
        df = rules.normalize_running_df(courses_path).fillna('')
        minor_basket_map = _load_minor_basket()
        batch_years = [str(ay_start - k) for k in range(1, 5)]

        first_row = {}   # course id -> its first regular row (its first minor row if it has no regular one)
        rows_by_course = defaultdict(list)
        for _, r in df.iterrows():
            cid = str(r['Course Code']).replace(' ', '').upper().strip()
            if not cid or not _VALID_CODE_RE.match(cid):
                continue
            rows_by_course[cid].append(r)
            is_minor = str(r.get('Division', '')).strip() == 'M'
            if cid not in first_row or (first_row[cid][1] and not is_minor):
                first_row[cid] = (r, is_minor)
        first_row = {cid: r for cid, (r, _) in first_row.items()}

        courses, prefix_counts, slot_counts, descriptions = [], defaultdict(int), defaultdict(int), {}
        only_dept_counts, minor_branch_counts = defaultdict(int), defaultdict(int)
        for cid, divs in rules.course_divisions.items():
            row = first_row.get(cid)
            if row is None:
                continue
            prefix = re.match(r'[A-Z]+', cid).group(0) if re.match(r'[A-Z]+', cid) else ''
            sheet_rows = rows_by_course.get(cid, [])
            divisions = []
            for d in divs:
                divisions.append({
                    "label":       d['label'],
                    "minor":       d['is_minor'],
                    "slot":        d['slot_num'] or '',
                    "time":        _slot_time(d['slot_num']),
                    "instructors": _instructors(d['instructor']),
                })
            open_years, only_depts = _course_audience(sheet_rows, batch_years)
            for dp in only_depts:
                only_dept_counts[dp] += 1
            minor_m = any(d['is_minor'] for d in divs)
            minor_branches = list(minor_basket_map.get(cid, []))
            minor_basket = bool(minor_branches)
            if minor_m:
                own_dept = DEPT_CODE_TO_NAME.get(prefix)
                if own_dept and own_dept not in minor_branches:
                    minor_branches = sorted(set(minor_branches) | {own_dept})
            for mb in minor_branches:
                minor_branch_counts[mb] += 1

            slot_groups = sorted({_slot_group(d['slot_num']) for d in divs})
            for s in slot_groups:
                slot_counts[s] += 1
            prefix_counts[prefix] += 1
            terms = _terms(cid)
            latest = terms[-1] if terms else None
            desc = str(row.get('Description', '')).strip()
            descriptions[cid] = desc[:1500] + ('…' if len(desc) > 1500 else '')
            courses.append({
                "id":             cid,
                "code":           str(row['Course Code']).strip(),
                "name":           rules._course_name_map.get(cid) or str(row.get('Course Name', '')).strip(),
                "dept":           prefix,
                "credits":        rules.course_meta.get(cid, {}).get('credits', 0),
                "type":           _clean_course_type(row.get('Course Type', '')),
                "category":       str(row.get('Course Category', '')).strip().rstrip('.'),
                "level":          _level(cid),
                "divisions":      divisions,
                "slots":          slot_groups,
                "minor":          bool(minor_m or minor_basket),
                "minor_m":        minor_m,
                "minor_basket":   minor_basket,
                "minor_branches": minor_branches,
                "open_years":     open_years,
                "only_depts":     only_depts,
                "terms":          terms,
                "aa_ab":          latest['aa_ab'] if latest else None,
                "size":           latest['total'] if latest else None,
                "hd":             bool(prereg_on and cid in rules.high_demand_codes),
            })
        courses.sort(key=lambda c: c['id'])

    slot_info = []
    for s in [str(i) for i in range(1, 13)] + ['X', 'L', '']:
        if slot_counts.get(s):
            slot_info.append({
                "id":    s,
                "label": {"": "No fixed slot", "L": "Lab slots", "X": "Slot X"}.get(s, f"Slot {s}"),
                "time":  _slot_time(s) if s not in ('', 'L') else '',
                "count": slot_counts[s],
            })
    depts = [{"id": p, "name": _PREFIX_NAMES.get(p, ''), "count": n}
             for p, n in sorted(prefix_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    only_dept_list = [{"name": d, "count": n}
                      for d, n in sorted(only_dept_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    minor_branch_list = [{"name": b, "count": n}
                         for b, n in sorted(minor_branch_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return descriptions, {
        "sem_key":        key,
        "label":          sc['label'],
        "is_archive":     bool(sc['is_archive']),
        "semester":       sem_name,
        "year":           f"{ay_start}–{(ay_start + 1) % 100:02d}",
        "batch_years":    batch_years,
        "semesters":      list_semesters(require_faiss=False),
        "courses":        courses,
        "departments":    depts,
        "only_depts":     only_dept_list,
        "minor_branches": minor_branch_list,
        "slots":          slot_info,
        "grade_terms":    [label for label, _ in sc.get('grades', [])],
    }


_built_by_sem = {}
_built_lock = threading.Lock()


def _cached(sem_key=None):
    """Per-semester catalogue cache computed once per semester and reused."""
    key = resolve_semester_key(sem_key)
    with _built_lock:
        if key not in _built_by_sem:
            _built_by_sem[key] = _build(key)
        return _built_by_sem[key]


def build_catalogue(sem_key=None):
    """Course list without descriptions (small, loaded first)."""
    return _cached(sem_key)[1]


def course_descriptions(sem_key=None):
    """Course id -> description, loaded by the page after the list."""
    return _cached(sem_key)[0]


def student_statuses(degree, year, department, history, sem_key=None):
    """
    course id -> [status, reason] for one student, using the eligibility engine:
      ok (eligible), consent (instructor consent / conditions), clash (slot clash with a core course),
      no (not eligible), done (already taken), core (core course of the branch),
      closed (not open to this student). Courses the engine skips for other reasons are left out.
    """
    key = resolve_semester_key(sem_key)
    ids = [c['id'] for c in build_catalogue(key)['courses']]
    desired = [{"code": cid, "raw_rrf": 0.0, "raw_ps": 0.0, "raw_ts": 0.0} for cid in ids]
    with rules.use_semester(key):
        out = rules.recommender(student_id="", Degree=degree, year=year, department=department,
                                desired_courses=desired, manual_course_history=list(history or []))
        status = {}
        for c in out.get('eligible', []):
            status[c['code']] = ['ok', '']
        for c in out.get('i_a_r', []):
            status[c['code']] = ['consent', c.get('reason') or '']
        for c in out.get('t_s_c', []):
            status[c['code']] = ['clash', 'Slot clash with ' + ', '.join(c.get('clashing_with') or [])]
        for c in out.get('rejected', []):
            status[c['code']] = ['no', c.get('reason') or '']

        taken = {rules.norm_code(h) for h in (history or [])}
        core = {rules.norm_code(str(r['Course Code']))
                for _, r in rules.df_core[(rules.df_core['Branch'] == department) &
                                          (rules.df_core['Degree'] == degree)].iterrows()}
        for cid in ids:
            if cid in status:
                continue
            if cid in taken:
                status[cid] = ['done', 'Already completed']
            elif cid in core:
                status[cid] = ['core', 'Core course for your branch']
            else:
                r = rules.check_restriction(degree, year, department, cid)
                if r not in ('Valid', 'Restricted') and 'year students' not in r:
                    status[cid] = ['closed', r]
    return status

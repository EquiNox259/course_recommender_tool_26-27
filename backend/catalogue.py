"""
Course catalogue for the browse page (/courses.html).

build_catalogue()  -> every running course with the metadata the page filters and sorts on.
student_statuses() -> per-course eligibility labels for one signed-in student, from the same
                      eligibility engine the recommender uses.
Uses no people-score data.
"""
import ast
import re
from collections import defaultdict

import pandas as pd

import eligibility.rules as rules
from config import SEMESTER, ACADEMIC_YEAR_START, PREREG_MODE, RUNNING_COURSES_PATH, GRADES_SOURCES
from departments import DEPT_ABBREVS, DEPARTMENT_TO_CODE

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


def _restriction_summary(raw):
    """
    Plain-language reading of the sheet's Restriction column, for display only
    (a signed-in student's own status comes from the eligibility engine).
    """
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return "Open to all"
    text = str(raw).strip()
    if not text or text in ('[]', 'No restrictions', 'nan'):
        return "Open to all"
    try:
        cols = ast.literal_eval(text)
        rows = list(zip(*cols))          # (year, department, degree, Allowed/Deny, overridable)
    except Exception:
        return "Restricted"
    if not rows:
        return "Open to all"

    def is_all(r):
        return all(str(v) == 'ALL' for v in r[:3])

    def describe(group):
        dept, degree = group
        parts = [p for p in (dept, degree) if p != 'ALL']
        return ' · '.join(parts)

    allowed, denied = defaultdict(list), defaultdict(list)
    deny_rest = False
    for r in rows:
        year, dept, degree, action = (str(v) for v in r[:4])
        if is_all(r):
            deny_rest = deny_rest or action == 'Deny'
            continue
        (allowed if action == 'Allowed' else denied)[(dept, degree)].append(year)

    def phrase(groups):
        out = []
        for g, years in groups.items():
            label = describe(g)
            yrs = sorted({y for y in years if y != 'ALL'})
            if yrs:
                label = (label + ' · ' if label else '') + 'batch ' + ', '.join(yrs)
            out.append(label or 'everyone')
        return '; '.join(out)

    if allowed and deny_rest:
        return "Only for " + phrase(allowed)
    if denied and not allowed:
        return "Not for " + phrase(denied)
    if deny_rest and not allowed:
        return "Closed for registration"
    if allowed or denied:
        return "Restricted for some students"
    return "Open to all"


def _build():
    df = pd.read_csv(RUNNING_COURSES_PATH).fillna('')
    first_row = {}   # course id -> its first regular row (its first minor row if it has no regular one)
    for _, r in df.iterrows():
        cid = str(r['Course Code']).replace(' ', '').upper().strip()
        if not cid:
            continue
        is_minor = str(r.get('Division', '')).strip() == 'M'
        if cid not in first_row or (first_row[cid][1] and not is_minor):
            first_row[cid] = (r, is_minor)
    first_row = {cid: r for cid, (r, _) in first_row.items()}
    # Sheet rows per course in sheet order: the same order rules.course_divisions lists the divisions in
    rows_by_course = defaultdict(list)
    for _, r in df.iterrows():
        rows_by_course[str(r['Course Code']).replace(' ', '').upper().strip()].append(r)

    courses, prefix_counts, slot_counts, descriptions = [], defaultdict(int), defaultdict(int), {}
    for cid, divs in rules.course_divisions.items():
        row = first_row.get(cid)
        if row is None:
            continue
        prefix = re.match(r'[A-Z]+', cid).group(0) if re.match(r'[A-Z]+', cid) else ''
        sheet_rows = rows_by_course.get(cid, [])
        divisions = []
        for i, d in enumerate(divs):
            divisions.append({
                "label":       d['label'],
                "minor":       d['is_minor'],
                "slot":        d['slot_num'] or '',
                "time":        _slot_time(d['slot_num']),
                "instructors": _instructors(d['instructor']),
                "who":         _restriction_summary(sheet_rows[i].get('Restriction')) if i < len(sheet_rows) else '',
            })
        whos = {d['who'] for d in divisions if d['who']}
        slot_groups = sorted({_slot_group(d['slot_num']) for d in divs})
        for s in slot_groups:
            slot_counts[s] += 1
        prefix_counts[prefix] += 1
        terms = _terms(cid)
        latest = terms[-1] if terms else None
        desc = str(row.get('Description', '')).strip()
        descriptions[cid] = desc[:1500] + ('…' if len(desc) > 1500 else '')
        courses.append({
            "id":        cid,
            "code":      str(row['Course Code']).strip(),
            "name":      rules._course_name_map.get(cid) or str(row.get('Course Name', '')).strip(),
            "dept":      prefix,
            "credits":   rules.course_meta.get(cid, {}).get('credits', 0),
            "type":      str(row.get('Course Type', '')).strip(),
            "category":  str(row.get('Course Category', '')).strip().rstrip('.'),
            "level":     _level(cid),
            "divisions": divisions,
            "slots":     slot_groups,
            "minor":     any(d['is_minor'] for d in divs),
            "terms":     terms,
            "aa_ab":     latest['aa_ab'] if latest else None,
            "size":      latest['total'] if latest else None,
            "who":       whos.pop() if len(whos) == 1 else ("Depends on the division" if whos else "Open to all"),
            "hd":        bool(PREREG_MODE and cid in rules.high_demand_codes),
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
    return descriptions, {
        "semester":    SEMESTER,
        "year":        f"{ACADEMIC_YEAR_START}–{(ACADEMIC_YEAR_START + 1) % 100:02d}",
        "courses":     courses,
        "departments": depts,
        "slots":       slot_info,
        "grade_terms": [label for label, _ in GRADES_SOURCES],
    }


_built = None


def _cached():
    """The catalogue comes from data loaded at startup, so it is computed once and reused."""
    global _built
    if _built is None:
        _built = _build()
    return _built


def build_catalogue():
    """Course list without descriptions (small, loaded first)."""
    return _cached()[1]


def course_descriptions():
    """Course id -> description, loaded by the page after the list."""
    return _cached()[0]


def student_statuses(degree, year, department, history):
    """
    course id -> [status, reason] for one student, using the eligibility engine:
      ok (eligible), consent (instructor consent / conditions), clash (slot clash with a core course),
      no (not eligible), done (already taken), core (core course of the branch),
      closed (not open to this student). Courses the engine skips for other reasons are left out.
    """
    ids = [c['id'] for c in build_catalogue()['courses']]
    desired = [{"code": cid, "raw_rrf": 0.0, "raw_ps": 0.0, "raw_ts": 0.0} for cid in ids]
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

"""
Multi-semester Minor & Elective Roadmap Planner engine.

Uses:
  - All 4 historical course sheets (Autumn/Spring 2025-26 & 2026-27) to infer offering cadence & slot stability.
  - Latest semester rules (Autumn 2026-27 for odd semesters, Spring 2026-27 for even semesters)
    for prerequisites, instructor consent, slot clashes, and department/degree/year restrictions.
  - ASC_Core_Courses.csv for locked per-semester core courses.
  - ASC_Minor_Courses.csv + minor_rules.json for single minor, minor + electives, dual minor,
    and automatic M-tag / 2+ basket minor detection.
  - Structured scraped history (term stamp + M-tag) to fill completed semesters (Sem 3 for 2nd years,
    Sem 4 & 5 for 3rd years, etc.), exclude 1st-year courses from electives/minors, and compute
    course-tag dissection (DE / STEM / HASMED / IE / Minor / Honours / ALC).
"""
import json
import math
import os
import pickle
import re
import threading
from collections import defaultdict

import pandas as pd

import eligibility.rules as rules
from config import (
    ACADEMIC_YEAR_START,
    DATASET_DIR,
    MINOR_COURSES_PATH,
    SEMESTER_REGISTRY,
)
from departments import DEPT_CODE_TO_NAME, canonical_department

MINOR_RULES_PATH = os.path.join(DATASET_DIR, "minor_rules.json")
ADVISORY_TEXT = (
    "According to the latest semester rules (Autumn 2026-27 & Spring 2026-27), the allowed roadmap "
    "is shown below. Course offerings, timetable slots, prerequisites, and restrictions change every "
    "semester. Treat future placements as planning guidance and always confirm on ASC before registration."
)

_LATEST_RULE_KEY = {
    "Autumn": "2026-autumn",
    "Spring": "2026-spring",
}
_VALID_CODE_RE = re.compile(r'^[A-Z]{2,5}\d{2,4}[A-Z]?$')
_PREREQ_CODE_RE = re.compile(r'[A-Z]{2,3}\d{3,4}')
_MAX_MINORS = 4
MIN_SEM_CREDITS = 18
ACADEMIC_CATEGORY_CAPS = {
    "cat1": {"label": "Standard / Category I (max 54 cr)", "short": "Standard", "max": 54},
    "cat2": {"label": "Category II / III / IV (max 48 cr)", "short": "Cat II-IV", "max": 48},
    "cat5": {"label": "Category V (max 36 cr)", "short": "Cat V", "max": 36},
    "cat6": {"label": "Category VI / ARP (max 24 cr)", "short": "ARP", "max": 24},
}
DEFAULT_ACADEMIC_CATEGORY = "cat1"
MINOR_POLICY_NOTE = (
    "Minor courses can only be registered during pre-registration and are allotted by highest CPI. "
    "All 30 Minor credits and basic degree requirements must be completed within the stipulated "
    "programme duration (4 yrs B.Tech./B.S., 5 yrs Dual Degree)."
)
_DEGREE_REQ_TAGS = {"de", "stem", "hasmed", "ie"}
_EDITABLE_TARGET_KEYS = ("de", "stem", "hasmed", "ie", "honours")

_FIRST_YEAR_FOUNDATION_CODES = {
    "GC101", "NOCS01", "NOCS02", "MS101", "ENT101", "SOM101",
    "CS101", "MA105", "MA110", "MA108", "MA109",
    "PH110", "PH107", "PH108", "PH117",
    "CH111", "CH105", "CH107", "CH117",
    "BB101", "EC101",
}

_HASMED_PREFIXES = {"HS", "DE", "ENT", "MG", "SOM", "EC"}

VALID_TAGS = ("de", "stem", "hasmed", "ie", "minor1", "minor2", "minor3", "minor4", "minor", "honours", "alc")
MINOR_ROLE_TAGS = ("minor1", "minor2", "minor3", "minor4")
TAG_LABELS = {
    "de": "Department Electives",
    "stem": "STEM Electives",
    "hasmed": "HASMED Electives",
    "ie": "Open Electives",
    "minor1": "Minor 1",
    "minor2": "Minor 2",
    "minor3": "Minor 3",
    "minor4": "Minor 4",
    "minor": "Minor",
    "honours": "Honours",
    "alc": "ALC",
}
IITB_REQ_CREDITS = {
    "de": 18,
    "stem": 12,
    "hasmed": 12,
    "ie": 30,
    "minor": 30,
    "honours": 24,
    "alc": None,
}
_SUGGESTION_BLACKLIST = ("SEMINAR", "MINI PROJECT", "SUPERVISED", "BTP", "PROJECT I", "PROJECT II", "DISSERTATION")
_PS_MATRIX_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model", "people_score_matrix.pkl")
_ps_lock = threading.Lock()
_ps_cache = None

_DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']

_index_lock = threading.Lock()
_cached_index = None


def _norm(code):
    return rules.norm_code(code)


def _fmt_code(code):
    s = _norm(code)
    m = re.match(r'^([A-Z]+)(\d+.*)$', s)
    return f"{m.group(1)} {m.group(2)}" if m else s


def _prefix(code):
    m = re.match(r'^([A-Z]+)', _norm(code))
    return m.group(1) if m else ""


def _norm_category(raw):
    s = str(raw or "").strip().lower()
    if "hasmed" in s:
        return "hasmed"
    if "stem" in s:
        return "stem"
    if "advanced" in s:
        return "advanced"
    return ""


def _slot_time(label):
    meetings = rules._slot_meetings(label)
    if not meetings:
        return ''
    days = sorted({m[0] for m in meetings})
    starts = {m[1] for m in meetings}
    ends = {m[2] for m in meetings}
    day_txt = ', '.join(_DAY_NAMES[d] for d in days)
    if len(starts) == 1 and len(ends) == 1:
        def hhmm(mins):
            return f"{mins // 60}:{mins % 60:02d}"
        return f"{day_txt} · {hhmm(min(starts))}-{hhmm(max(ends))}"
    return day_txt


def _meetings_for_slot_labels(slot_labels):
    """Expand slot labels into deduplicated sorted weekly meeting blocks."""
    seen = set()
    out = []
    for lbl in (slot_labels or []):
        for d, s, e in rules._slot_meetings(lbl):
            key = (int(d), int(s), int(e))
            if key not in seen:
                seen.add(key)
                out.append({"day": key[0], "start": key[1], "end": key[2], "clash": False})
    out.sort(key=lambda m: (m["day"], m["start"], m["end"]))
    return out


def _is_minor_tag_val(t):
    return t in MINOR_ROLE_TAGS or t == "minor"


def _load_minor_data():
    """Load minor_rules.json and ASC_Minor_Courses.csv."""
    with open(MINOR_RULES_PATH, "r", encoding="utf-8") as f:
        minor_rules = json.load(f)

    dm = pd.read_csv(MINOR_COURSES_PATH).fillna("")
    minors_catalog = defaultdict(dict)
    course_to_minors = defaultdict(dict)
    for _, r in dm.iterrows():
        branch = canonical_department(str(r.get("Branch", "")).strip())
        raw_code = str(r.get("Course Code", "")).strip()
        cid = _norm(raw_code)
        if not branch or not cid:
            continue
        mtype = str(r.get("Type", "Minor")).strip() or "Minor"
        remark = str(r.get("Remarks", "")).strip()
        minors_catalog[branch][cid] = {
            "id": cid,
            "code": _fmt_code(cid),
            "type": mtype,
            "remarks": remark,
        }
        course_to_minors[cid][branch] = mtype

    return minor_rules, dict(minors_catalog), dict(course_to_minors)


def _extract_consent_and_prereq(df_prereq, cid):
    rows = df_prereq[df_prereq["CourseCode"] == cid]
    if rows.empty:
        return "None", ""
    pr_rows = rows[rows["Type"] == "prerequiste"]
    target = pr_rows if not pr_rows.empty else rows
    consents = [str(v).strip() for v in target.get("InstructorConsent", pd.Series(dtype=str)).dropna() if str(v).strip()]
    consent = "None"
    if any(c.lower() == "required" for c in consents):
        consent = "Required"
    elif any(c.lower() == "conditional" for c in consents):
        consent = "Conditional"
    prereq_texts = []
    for _, r in target.iterrows():
        raw = str(r.get("Courses", "")).strip()
        if raw and raw.lower() != "nan":
            raw_clean = re.sub(r'\s+', ' ', raw).strip()
            if raw_clean not in prereq_texts:
                prereq_texts.append(raw_clean)
    return consent, " OR ".join(prereq_texts[:2])


def _build_master_index():
    minor_rules, minors_catalog, course_to_minors = _load_minor_data()

    term_data = defaultdict(lambda: {"Autumn": {}, "Spring": {}})
    meta_by_id = {}

    for sem_key, sc in SEMESTER_REGISTRY.items():
        sem_type = sc["semester"]
        yr = sc["academic_year_start"]
        with rules.use_semester(sem_key):
            prereq_df = rules.df_prereq
            grades_db = rules.grade_stats_db
            df_sem = rules.df
            cat_map = {}
            if "Course Category" in df_sem.columns:
                for _cc, _cv in zip(df_sem["Course Code"], df_sem["Course Category"]):
                    _cid = _norm(_cc)
                    if _cid and _cid not in cat_map:
                        _nc = _norm_category(_cv)
                        if _nc:
                            cat_map[_cid] = _nc

            for cid, divs in rules.course_divisions.items():
                if not _VALID_CODE_RE.match(cid):
                    continue
                default_div = next((d for d in divs if not d["is_minor"]), divs[0])
                slots = sorted({d["slot_num"] for d in divs if d.get("slot_num")})
                slot_labels = sorted({lbl for d in divs for lbl in (d.get("slot_labels") or [])})
                has_minor_div = any(d["is_minor"] for d in divs)
                consent, prereq_text = _extract_consent_and_prereq(prereq_df, cid)
                term_data[cid][sem_type][yr] = {
                    "slots": slots,
                    "slot_labels": slot_labels,
                    "has_minor_div": has_minor_div,
                    "consent": consent,
                    "prereq_text": prereq_text,
                    "credits": default_div.get("credits", 6),
                    "div_count": len(divs),
                }
                name = rules._course_name_map.get(cid, "")
                prev = meta_by_id.get(cid)
                if prev is None or yr >= prev["latest_yr"]:
                    aa_ab = prev["aa_ab"] if prev else None
                    g_terms = grades_db.get(cid) or {}
                    if g_terms:
                        latest_t = sorted(g_terms.keys())[-1]
                        entries = g_terms[latest_t]
                        tot = sum(e["total"] for e in entries)
                        if tot > 0:
                            aa_ab_cnt = sum(e["grades"].get("AA", 0) + e["grades"].get("AB", 0) for e in entries)
                            aa_ab = round(aa_ab_cnt / tot * 100, 1)
                    meta_by_id[cid] = {
                        "id": cid,
                        "code": _fmt_code(cid),
                        "name": name or (prev["name"] if prev else cid),
                        "dept": _prefix(cid),
                        "credits": int(default_div.get("credits", 6) or 6),
                        "category": cat_map.get(cid) or (prev["category"] if prev else ""),
                        "latest_yr": yr,
                        "aa_ab": aa_ab,
                    }

    for branch, cmap in minors_catalog.items():
        for cid, entry in cmap.items():
            if cid not in meta_by_id:
                meta_by_id[cid] = {
                    "id": cid,
                    "code": entry["code"],
                    "name": entry["code"],
                    "dept": _prefix(cid),
                    "credits": 6,
                    "category": "",
                    "latest_yr": 0,
                    "aa_ab": None,
                }

    courses_index = {}
    for cid, meta in meta_by_id.items():
        td = term_data.get(cid, {"Autumn": {}, "Spring": {}})
        offerings = {}
        terms_offered = []
        for sem_type in ("Autumn", "Spring"):
            yrs = sorted(td[sem_type].keys())
            if not yrs:
                continue
            terms_offered.append(sem_type)
            latest = td[sem_type][yrs[-1]]
            if len(yrs) >= 2:
                s_old = set(td[sem_type][yrs[-2]]["slots"])
                s_new = set(latest["slots"])
                stability = "stable" if s_old == s_new else "changed"
            else:
                stability = "single"
            offerings[sem_type] = {
                "years": yrs,
                "latest_slots": latest["slots"],
                "slot_time": _slot_time(latest["slots"][0]) if latest["slots"] else "",
                "slot_stability": stability,
                "has_minor_div": latest["has_minor_div"],
                "consent": latest["consent"],
                "prereq_text": latest["prereq_text"],
                "in_latest": (2026 in yrs),
            }

        m_branches = course_to_minors.get(cid, {})
        any_consent = "None"
        any_prereq = ""
        for sem_type in ("Autumn", "Spring"):
            off = offerings.get(sem_type)
            if not off:
                continue
            if off["consent"] == "Required":
                any_consent = "Required"
            elif off["consent"] == "Conditional" and any_consent == "None":
                any_consent = "Conditional"
            if not any_prereq and off["prereq_text"]:
                any_prereq = off["prereq_text"]

        courses_index[cid] = {
            "id": cid,
            "code": meta["code"],
            "name": meta["name"],
            "dept": meta["dept"],
            "credits": meta["credits"],
            "category": meta.get("category", ""),
            "aa_ab": meta["aa_ab"],
            "terms_offered": terms_offered,
            "offerings": offerings,
            "minor_branches": m_branches,
            "consent": any_consent,
            "prereq_text": any_prereq,
        }

    minors_list = []
    for branch in sorted(minor_rules.keys()):
        rinfo = minor_rules[branch]
        c_entries = []
        for cid, mentry in sorted(minors_catalog.get(branch, {}).items()):
            ci = courses_index.get(cid)
            if not ci:
                continue
            c_entries.append({
                "id": cid,
                "code": ci["code"],
                "name": ci["name"],
                "dept": ci["dept"],
                "credits": ci["credits"],
                "category": ci.get("category", ""),
                "type": mentry["type"],
                "remarks": mentry["remarks"],
                "terms_offered": ci["terms_offered"],
                "compulsory": cid in set(rinfo.get("compulsory") or []) or mentry["type"] in set(rinfo.get("compulsory_types") or []),
            })
        minors_list.append({
            "branch": branch,
            "short": rinfo.get("short", branch),
            "min_credits": rinfo.get("min_credits", 30),
            "max_credits": rinfo.get("max_credits"),
            "min_courses": rinfo.get("min_courses", 5),
            "notes": rinfo.get("notes", []),
            "requires_form_consent": bool(rinfo.get("requires_form_consent")),
            "course_count": len(c_entries),
            "courses": c_entries,
        })

    return {
        "minor_rules": minor_rules,
        "minors_catalog": minors_catalog,
        "course_to_minors": course_to_minors,
        "courses_index": courses_index,
        "minors_list": minors_list,
    }


def get_master_index():
    global _cached_index
    if _cached_index is None:
        with _index_lock:
            if _cached_index is None:
                _cached_index = _build_master_index()
    return _cached_index


def get_client_course_catalog():
    idx = get_master_index()["courses_index"]
    items = []
    for cid in sorted(idx.keys()):
        c = idx[cid]
        if not c["terms_offered"]:
            continue
        items.append({
            "id": c["id"],
            "code": c["code"],
            "name": c["name"],
            "dept": c["dept"],
            "credits": c["credits"],
            "category": c.get("category", ""),
            "aa_ab": c["aa_ab"],
            "terms": c["terms_offered"],
            "aut_slot": (c["offerings"].get("Autumn", {}).get("latest_slots") or [""])[0],
            "spr_slot": (c["offerings"].get("Spring", {}).get("latest_slots") or [""])[0],
            "consent": c["consent"],
            "prereq": c["prereq_text"],
            "minors": list(c["minor_branches"].keys()),
        })
    return items


def _build_structured_entries(history, structured_history, extra_completed, batch_year):
    """Merge structured scraped history, plain history fallback, and extra_completed items.
    Computes sem_num = (acad_year - batch_year) * 2 + term_num when available."""
    try:
        by = int(batch_year)
    except (TypeError, ValueError):
        by = ACADEMIC_YEAR_START - 2

    by_id = {}

    for rec in (structured_history or []):
        cid = _norm(rec.get("id") or "")
        if not cid:
            continue
        ay = rec.get("acad_year")
        tn = rec.get("term_num")
        sem_num = None
        if ay is not None and tn is not None:
            s_calc = (int(ay) - by) * 2 + int(tn)
            if 1 <= s_calc <= 12:
                sem_num = s_calc
        by_id[cid] = {
            "id": cid,
            "acad_year": ay,
            "term_num": tn,
            "sem_num": sem_num,
            "is_m_tag": bool(rec.get("is_m_tag")),
            "is_manual": False,
            "explicit_tag": "",
        }

    # Include any code present in plain history not already in structured_history
    for raw in (history or []):
        cid = _norm(raw)
        if cid and cid not in by_id:
            by_id[cid] = {
                "id": cid,
                "acad_year": None,
                "term_num": None,
                "sem_num": None,
                "is_m_tag": False,
                "is_manual": False,
                "explicit_tag": "",
            }

    # Include manually added completed / ongoing courses (supports string or {code, sem, tag})
    for raw in (extra_completed or []):
        if isinstance(raw, dict):
            cid = _norm(raw.get("code") or raw.get("id") or "")
            raw_sem = raw.get("sem")
            try:
                sem_num = int(raw_sem) if raw_sem not in (None, "") else None
            except (TypeError, ValueError):
                sem_num = None
            exp_tag = str(raw.get("tag") or "").strip().lower()
            if exp_tag not in VALID_TAGS:
                exp_tag = ""
        else:
            cid = _norm(raw)
            sem_num = None
            exp_tag = ""
        if not cid:
            continue
        if cid in by_id:
            if sem_num and not by_id[cid]["sem_num"]:
                by_id[cid]["sem_num"] = sem_num
            if exp_tag:
                by_id[cid]["explicit_tag"] = exp_tag
        else:
            by_id[cid] = {
                "id": cid,
                "acad_year": None,
                "term_num": None,
                "sem_num": sem_num,
                "is_m_tag": (exp_tag in ("minor", "minor1", "minor2")),
                "is_manual": True,
                "explicit_tag": exp_tag,
            }

    return by_id


def compute_semester_plan_meta(degree, batch_year, recorded_sems=None, start_sem_override=None):
    """Determine visible semesters: includes completed post-1st-year scraped semesters
    (e.g. Sem 3 for 2nd years; Sem 4 & Sem 5 for 3rd years; Sem 6 for 4th years) plus all future sems."""
    max_years = 5 if str(degree).strip() == "Dual Degree (B.Tech. + M.Tech.)" else 4
    total_sems = max_years * 2
    try:
        by = int(batch_year)
    except (TypeError, ValueError):
        by = ACADEMIC_YEAR_START - 2

    yos = max(1, min(max_years, ACADEMIC_YEAR_START - by + 1))
    recorded_sems = set(recorded_sems or set())

    # Always show Sem 3 onward for Year 2+ students (3..8 for B.Tech./B.S., 3..10 for Dual Degree)
    if yos >= 2:
        default_start_sem = 3
    else:
        default_start_sem = 1

    if start_sem_override is not None:
        try:
            ovr = int(start_sem_override)
            start_sem = max(default_start_sem, min(total_sems, ovr))
        except (TypeError, ValueError):
            start_sem = default_start_sem
    else:
        start_sem = default_start_sem

    semesters = []
    for s in range(start_sem, total_sems + 1):
        sem_type = "Autumn" if s % 2 == 1 else "Spring"
        year_in_program = (s + 1) // 2
        cal_year = by + year_in_program - 1
        semesters.append({
            "num": s,
            "key": str(s),
            "label": f"Sem {s}",
            "sem_type": sem_type,
            "year_in_program": year_in_program,
            "academic_year": f"{cal_year}-{(cal_year + 1) % 100:02d}",
            "sublabel": f"{sem_type} {cal_year}-{(cal_year + 1) % 100:02d}",
            "rule_sem_key": _LATEST_RULE_KEY[sem_type],
            "is_completed": (s in recorded_sems),
        })

    return {
        "degree": degree,
        "batch_year": str(by),
        "year_of_study": yos,
        "default_start_sem": default_start_sem,
        "start_sem": start_sem,
        "total_sems": total_sems,
        "semesters": semesters,
    }


def _core_codes_for(degree, department):
    rows = rules.df_core[
        (rules.df_core["Degree"] == degree) &
        (rules.df_core["Branch"] == department)
    ]
    return {_norm(r["Course Code"]) for _, r in rows.iterrows()}


def _branch_for_prefix(prefix):
    name = DEPT_CODE_TO_NAME.get(prefix)
    return canonical_department(name) if name else ""


def _is_own_minor_branch(branch, department):
    b = canonical_department(branch)
    d = canonical_department(department)
    if not b or not d:
        return False
    if b == d:
        return True
    if d == "Engineering Physics" and b == "Physics":
        return True
    return False


def _is_own_dept_course(cid, department, dept_prefixes):
    pref = _prefix(cid)
    return (pref in dept_prefixes) or (_branch_for_prefix(pref) == canonical_department(department))


def _is_ddp_course(cid, name, credits, snum, degree):
    if str(degree).strip() != "Dual Degree (B.Tech. + M.Tech.)":
        return False
    up_name = str(name or "").upper()
    up_code = str(cid or "").upper()
    if "DUAL DEGREE PROJECT" in up_name or "DDP" in up_name or "DDP" in up_code:
        return True
    if snum in (9, 10) and int(credits or 0) >= 30:
        return True
    return False


def _infer_default_tag(cid, department, is_m_tag, selected_minors, ci, minors_catalog):
    """Automatically infer a course's curriculum tag."""
    if is_m_tag:
        for i, branch in enumerate(selected_minors):
            if cid in minors_catalog.get(branch, {}):
                return f"minor{i + 1}"
        p_branch = _branch_for_prefix(_prefix(cid))
        for i, branch in enumerate(selected_minors):
            if p_branch == branch:
                return f"minor{i + 1}"
        return "minor"

    pref = _prefix(cid)
    if DEPT_CODE_TO_NAME.get(pref) and canonical_department(DEPT_CODE_TO_NAME[pref]) == department:
        return "de"
    cat = (ci or {}).get("category", "")
    if cat == "hasmed" or pref in _HASMED_PREFIXES:
        return "hasmed"
    if cat == "stem":
        return "stem"
    return "ie"


def classify_completed_courses(entries_by_id, degree, department):
    """Split completed history into:
      - cores: branch core courses
      - first_year: any non-core course completed in Sem 1 or Sem 2 (or known 1st-year foundation code)
      - electives_and_minors: post-1st-year non-core electives and minor courses ONLY
    """
    idx = get_master_index()["courses_index"]
    core_codes = _core_codes_for(degree, department)

    completed_cores = []
    completed_first_year = []
    completed_non_cores = []

    for cid in sorted(entries_by_id.keys()):
        rec = entries_by_id[cid]
        ci = idx.get(cid)
        entry = {
            "id": cid,
            "code": ci["code"] if ci else _fmt_code(cid),
            "name": ci["name"] if ci else _fmt_code(cid),
            "dept": ci["dept"] if ci else _prefix(cid),
            "credits": ci["credits"] if ci else 6,
            "category": (ci or {}).get("category", ""),
            "minor_branches": ci["minor_branches"] if ci else {},
            "sem_num": rec.get("sem_num"),
            "is_m_tag": bool(rec.get("is_m_tag")),
            "is_manual": bool(rec.get("is_manual")),
            "explicit_tag": rec.get("explicit_tag", ""),
        }
        if cid in core_codes:
            completed_cores.append(entry)
        elif (rec.get("sem_num") is not None and rec["sem_num"] <= 2) or (
            rec.get("sem_num") is None and cid in _FIRST_YEAR_FOUNDATION_CODES and not rec.get("is_manual")
        ):
            completed_first_year.append(entry)
        else:
            completed_non_cores.append(entry)

    return {
        "cores": completed_cores,
        "first_year": completed_first_year,
        "electives_and_minors": completed_non_cores,
        "all_ids": sorted(entries_by_id.keys()),
    }


def _resolve_core_courses_for_sem(degree, department, year_in_program, completed_set):
    """Run inside rules.use_semester(rule_sem_key). Returns list of locked cores & slot->courses map."""
    student_abbrevs = rules._DEPT_TO_ABBREVS.get(department, set())
    mask = (
        (rules.df_core_sem["Branch"] == department) &
        (rules.df_core_sem["Degree"] == degree) &
        (rules.df_core_sem["Year"] == year_in_program)
    )
    rows = rules.df_core_sem[mask]
    cores = []
    core_slot_to_courses = {}
    seen = set()
    for _, crow in rows.iterrows():
        raw_code = str(crow["Course Code"]).strip()
        cid = _norm(raw_code)
        if cid in seen:
            continue
        seen.add(cid)
        already_done = cid in completed_set
        try:
            credits = int(float(str(crow.get("Credits", 6)).strip() or 6))
        except (ValueError, TypeError):
            credits = 6

        slot_labels = []
        div_map = rules.CORE_DIVISION_BRANCHES.get(cid)
        divs = rules.course_divisions.get(cid, [])
        if div_map and divs:
            for d in rules._core_divisions_for_student(div_map, divs, student_abbrevs):
                for sn in (d.get("slot_labels") or []):
                    if sn not in slot_labels:
                        slot_labels.append(sn)
        else:
            slot_labels = sorted(rules.running_slot_map.get(cid, set()))

        if not already_done:
            for sn in slot_labels:
                bucket = core_slot_to_courses.setdefault(sn, [])
                if _fmt_code(cid) not in bucket:
                    bucket.append(_fmt_code(cid))

        slot_display = next((d.get("slot_num") for d in divs if d.get("slot_num")), "") if divs else ""
        if not slot_display and slot_labels:
            slot_display = slot_labels[0]

        cores.append({
            "id": cid,
            "code": _fmt_code(cid),
            "name": str(crow.get("Course Name", "")).strip() or rules._course_name_map.get(cid, _fmt_code(cid)),
            "credits": credits,
            "slot": slot_display or "TBD",
            "slot_labels": slot_labels,
            "done": already_done,
        })
    return cores, core_slot_to_courses


def _pick_course_division(cid, prefer_minor, core_slot_to_courses, fallback_offering=None):
    divs = rules.course_divisions.get(cid, [])
    if not divs:
        fb_slots = (fallback_offering or {}).get("latest_slots") or []
        return {
            "in_latest_term": False,
            "slot": fb_slots[0] if fb_slots else "TBD",
            "slot_labels": fb_slots,
            "slot_time": _slot_time(fb_slots[0]) if fb_slots else "",
            "is_minor_div": False,
            "has_minor_div": bool((fallback_offering or {}).get("has_minor_div")),
            "credits": None,
        }

    cands = [d for d in divs if d["is_minor"]] if (prefer_minor and any(d["is_minor"] for d in divs)) else [d for d in divs if not d["is_minor"]]
    if not cands:
        cands = divs

    def clashes(d):
        return bool(rules.clashing_core(d.get("slot_labels") or [], core_slot_to_courses))

    chosen = next((d for d in cands if not clashes(d)), cands[0])
    all_clash = all(clashes(d) for d in cands)
    sn = chosen.get("slot_num") or ""
    return {
        "in_latest_term": True,
        "slot": sn or "TBD",
        "slot_labels": chosen.get("slot_labels") or [],
        "slot_time": _slot_time(sn) if sn else "",
        "is_minor_div": bool(chosen.get("is_minor")),
        "has_minor_div": any(d["is_minor"] for d in divs),
        "credits": chosen.get("credits"),
        "all_divs_clash_core": all_clash,
        "core_clashes": rules.clashing_core(chosen.get("slot_labels") or [], core_slot_to_courses),
    }


def _evaluate_minor_progress(branch, role, minor_rules, minors_catalog, assigned_entries, all_completed_set, department, other_branch_courses):
    r = minor_rules.get(branch)
    if not r:
        return None
    cmap = minors_catalog.get(branch, {})
    min_credits = r.get("min_credits", 30)
    max_credits = r.get("max_credits")
    min_courses = r.get("min_courses", 5)

    earned_credits = 0
    planned_credits = 0
    double_counted = []
    seen_codes = []
    for e in assigned_entries:
        cid = e["id"]
        seen_codes.append(cid)
        if e["source"] == "completed":
            earned_credits += e["credits"]
        else:
            planned_credits += e["credits"]
        if cid in other_branch_courses:
            double_counted.append(e["code"])

    compulsory_list = list(r.get("compulsory") or [])
    for cid, mentry in cmap.items():
        if mentry["type"] in set(r.get("compulsory_types") or []) and cid not in compulsory_list:
            compulsory_list.append(cid)

    exempt_depts = set(r.get("compulsory_exempt_depts") or [])
    exempt_taken = set(r.get("compulsory_exempt_if_taken") or [])
    is_exempt = (department in exempt_depts) and bool(exempt_taken & (all_completed_set | set(seen_codes)))

    compulsory_status = []
    for cc in compulsory_list:
        met = (cc in set(seen_codes)) or (cc in all_completed_set and cc in cmap)
        if not met and cc == "DS203" and is_exempt:
            compulsory_status.append({"code": _fmt_code(cc), "status": "exempt", "note": "Exempted (CS student with CS 251/335/699)"})
        else:
            compulsory_status.append({"code": _fmt_code(cc), "status": "met" if met else "missing", "note": ""})

    baskets_out = []
    for b in r.get("baskets", []):
        btypes = set(b.get("types") or [])
        matched = [e for e in assigned_entries if cmap.get(e["id"], {}).get("type") in btypes]
        cnt = len(matched)
        cr = sum(e["credits"] for e in matched)
        min_c = b.get("min_count") or 0
        max_c = b.get("max_count")
        max_cr = b.get("max_credits")
        ok = (cnt >= min_c) and (max_c is None or cnt <= max_c) and (max_cr is None or cr <= max_cr)
        over = (max_c is not None and cnt > max_c) or (max_cr is not None and cr > max_cr)
        baskets_out.append({
            "name": b["name"],
            "count": cnt,
            "credits": cr,
            "min_count": min_c,
            "max_count": max_c,
            "max_credits": max_cr,
            "status": "over" if over else ("met" if ok else "pending"),
            "note": b.get("note", ""),
            "courses": [e["code"] for e in matched],
        })

    exclusions_hit = []
    for grp in r.get("mutual_exclusions", []):
        hits = [_fmt_code(g) for g in grp if g in seen_codes]
        if len(hits) >= 2:
            exclusions_hit.append(f"Cannot count both {' & '.join(hits)} together.")
        elif len(hits) == 1:
            cross = [_fmt_code(g) for g in grp if g in other_branch_courses and g != _norm(hits[0])]
            if cross:
                exclusions_hit.append(f"{hits[0]} conflicts with {', '.join(cross)} in your other minor.")

    total_credits = earned_credits + planned_credits
    done_courses = sum(1 for e in assigned_entries if e["source"] == "completed")
    planned_courses = sum(1 for e in assigned_entries if e["source"] != "completed")
    total_courses = len(seen_codes)
    unlisted = [e["code"] for e in assigned_entries if e["id"] not in cmap]
    complete = (
        total_credits >= min_credits
        and total_courses >= min_courses
        and all(c["status"] != "missing" for c in compulsory_status)
        and all(b["status"] == "met" for b in baskets_out)
        and not double_counted
        and not exclusions_hit
    )

    return {
        "role": role,
        "branch": branch,
        "short": r.get("short", branch),
        "min_credits": min_credits,
        "max_credits": max_credits,
        "min_courses": min_courses,
        "earned_credits": earned_credits,
        "planned_credits": planned_credits,
        "total_credits": total_credits,
        "done_courses": done_courses,
        "planned_courses": planned_courses,
        "total_courses": total_courses,
        "remaining_courses": max(0, min_courses - total_courses),
        "complete": complete,
        "compulsory": compulsory_status,
        "baskets": baskets_out,
        "double_counted": sorted(set(double_counted)),
        "exclusions_hit": exclusions_hit,
        "unlisted_courses": unlisted,
        "requires_form_consent": bool(r.get("requires_form_consent")),
        "notes": r.get("notes", []),
    }


def _detect_minors(completed_non_core, planned_cards, minor_rules, minors_catalog, selected_minors, department):
    """Auto-detect minor progress with EXCLUSIVE single-minor assignment and potential-minor demarcation:
      - confirmed_done: completed courses explicitly assigned (or uniquely M-tagged) to THIS branch ONLY.
      - potential_done: unassigned completed ALC/potential-minor courses matching THIS branch's basket.
    Never double-counts a course once assigned to a minor. Excludes student's own major discipline (Sec. 2.5.1)."""
    branch_to_role = {br: f"minor{i + 1}" for i, br in enumerate(selected_minors)}
    detected = []
    for branch, r in minor_rules.items():
        if _is_own_minor_branch(branch, department):
            continue
        cmap = minors_catalog.get(branch, {})
        confirmed_done = []
        potential_done = []
        for c in completed_non_core:
            assigned_b = c.get("assigned_minor_branch") or ""
            if assigned_b == branch:
                confirmed_done.append(c)
            elif not assigned_b and c.get("is_potential_minor") and branch in (c.get("potential_minor_branches") or []):
                potential_done.append(c)

        # Trigger only when there is >= 1 confirmed course OR >= 2 total (confirmed + potential)
        if not confirmed_done and (len(confirmed_done) + len(potential_done)) < 2:
            continue

        target_role = branch_to_role.get(branch)
        matched_planned = []
        for pc in planned_cards:
            if pc.get("status") == "error":
                continue
            cid = pc["id"]
            in_basket = cid in cmap
            is_targeted = bool(target_role and pc.get("tag") == target_role)
            if in_basket and (is_targeted or pc.get("tag") == "minor" or pc.get("tag") in MINOR_ROLE_TAGS):
                if cid not in {x["id"] for x in confirmed_done}:
                    matched_planned.append(pc)

        min_courses = int(r.get("min_courses", 5))
        min_credits = int(r.get("min_credits", 30))
        confirmed_count = len(confirmed_done)
        potential_count = len(potential_done)
        done_credits = sum(int(c.get("credits", 6)) for c in confirmed_done)
        planned_count = len(matched_planned)
        reason = "m_tag" if confirmed_done else "basket_potential"

        detected.append({
            "branch": branch,
            "short": r.get("short", branch),
            "min_courses": min_courses,
            "min_credits": min_credits,
            "done_count": confirmed_count,
            "confirmed_count": confirmed_count,
            "potential_count": potential_count,
            "done_credits": done_credits,
            "planned_count": planned_count,
            "remaining_courses": max(0, min_courses - confirmed_count),
            "remaining_with_potential": max(0, min_courses - confirmed_count - potential_count),
            "remaining_after_plan": max(0, min_courses - confirmed_count - planned_count),
            "reason": reason,
            "m_tagged_codes": [c["code"] for c in confirmed_done],
            "potential_codes": [c["code"] for c in potential_done],
            "matched_codes": [c["code"] for c in confirmed_done] + [c["code"] for c in potential_done],
            "is_selected": branch in branch_to_role,
        })

    detected.sort(key=lambda x: (0 if x["confirmed_count"] > 0 else 1, -x["confirmed_count"], -x["potential_count"], x["branch"]))
    return detected


def _get_people_score_data():
    """Lazy-load people_score_matrix.pkl with normalized course code lookups."""
    global _ps_cache
    if _ps_cache is not None:
        return _ps_cache
    with _ps_lock:
        if _ps_cache is not None:
            return _ps_cache
        try:
            with open(_PS_MATRIX_PATH, "rb") as f:
                raw = pickle.load(f)
            norm_to_idx = {}
            for k, v in (raw.get("course_to_idx") or {}).items():
                norm_to_idx[_norm(k)] = int(v)
            ext_pop = {}
            for k, v in (raw.get("external_popularity") or {}).items():
                nc = _norm(k)
                ext_pop[nc] = max(ext_pop.get(nc, 0), int(v or 0))
            soph_pop = {}
            for dept, dmap in (raw.get("sophomore_popularity") or {}).items():
                cleaned = {}
                for k, v in (dmap or {}).items():
                    nc = _norm(k)
                    cleaned[nc] = max(cleaned.get(nc, 0), int(v or 0))
                soph_pop[str(dept).upper().strip()] = cleaned
            _ps_cache = {
                "norm_to_idx": norm_to_idx,
                "sim": raw.get("similarity_matrix"),
                "ext_pop": ext_pop,
                "soph_pop": soph_pop,
            }
        except Exception as e:
            print(f"[WARNING] Could not load people score matrix for roadmap suggestions: {e}")
            _ps_cache = {"norm_to_idx": {}, "sim": None, "ext_pop": {}, "soph_pop": {}}
        return _ps_cache


def _trend_ps_score(cid, seed_ids, dept_prefix, ps_data):
    """Blended people score from co-enrolment similarity to student's elective trend + popularity."""
    norm_to_idx = ps_data["norm_to_idx"]
    sim = ps_data["sim"]
    ext_pop = ps_data["ext_pop"]
    soph_map = ps_data["soph_pop"].get(dept_prefix, {})

    sim_score = 0.0
    if sim is not None and cid in norm_to_idx and seed_ids:
        t_idx = norm_to_idx[cid]
        vals = []
        for s_id in seed_ids:
            s_idx = norm_to_idx.get(s_id)
            if s_idx is not None and s_idx != t_idx:
                try:
                    vals.append(float(sim[t_idx, s_idx]))
                except Exception:
                    pass
        if vals:
            vals.sort(reverse=True)
            sim_score = sum(vals[:3]) / min(3, len(vals))

    pop_val = ext_pop.get(cid, 0)
    soph_val = soph_map.get(cid, 0)
    pop_score = math.log1p(max(0, pop_val)) / 6.5
    soph_score = math.log1p(max(0, soph_val)) / 6.0
    return round(0.55 * sim_score + 0.35 * pop_score + 0.10 * soph_score, 4)


def _compute_ghost_suggestions(
    degree,
    department,
    selected_minors,
    detected_minors,
    sem_results,
    completed_non_core_out,
    all_planned_cards,
    all_history_ids,
    tag_dissection,
    courses_index,
    minors_catalog,
    minor_rules,
):
    """Suggest 2 mutually non-clashing Top-5 ghost course groups per semester
    across the next 2 upcoming semesters (up to 4 suggestion groups total)."""
    future_sems = [s for s in sem_results if not s["is_completed"]]
    if not future_sems:
        return []

    minor1 = selected_minors[0] if len(selected_minors) >= 1 else None
    minor2 = selected_minors[1] if len(selected_minors) >= 2 else None

    ps_data = _get_people_score_data()
    dept_prefixes = set(rules._DEPT_TO_ABBREVS.get(department, set()))
    primary_dept_prefix = next(iter(sorted(dept_prefixes)), "")
    core_codes = _core_codes_for(degree, department)

    taken_or_planned = set(all_history_ids) | {pc["id"] for pc in all_planned_cards}
    seed_ids = [c["id"] for c in completed_non_core_out] + [pc["id"] for pc in all_planned_cards if pc.get("status") != "error"]

    target_sems = future_sems[:2]
    disc_map = {b["key"]: b for b in tag_dissection}
    used_ids = set()
    used_slots_by_sem = defaultdict(set)

    def pick_eligible_top5(sem_obj, candidate_ids, tag_key, prefer_minor, priority_set=None, avoid_slots=None, reason_text=""):
        avoid_slots = avoid_slots or set()
        snum = sem_obj["num"]
        yip = sem_obj["year_in_program"]
        rule_sem_key = sem_obj["rule_sem_key"]

        # Courses completed before this semester
        avail_hist = set(all_history_ids)
        for s_prev in sem_results:
            if s_prev["num"] >= snum:
                break
            for c in s_prev["cores"]:
                avail_hist.add(c["id"])
            for c in s_prev["planned"]:
                if c["status"] != "error":
                    avail_hist.add(c["id"])

        scored = []
        with rules.use_semester(rule_sem_key):
            eval_batch_year = str(rules.ACADEMIC_YEAR_START - yip + 1)
            _, core_slot_to_courses = _resolve_core_courses_for_sem(degree, department, yip, avail_hist)
            existing_labels = []
            for pc in sem_obj["planned"]:
                if pc.get("status") == "error":
                    continue
                for d in rules.course_divisions.get(pc["id"], []):
                    if d.get("slot_num") == pc.get("slot"):
                        existing_labels.extend(d.get("slot_labels") or [])
                        break

            for cid in candidate_ids:
                if cid in taken_or_planned or cid in core_codes or cid in used_ids:
                    continue
                if cid not in rules.course_divisions:
                    continue
                ci = courses_index.get(cid)
                if not ci:
                    continue
                nm_up = ci["name"].upper()
                if any(w in nm_up for w in _SUGGESTION_BLACKLIST):
                    continue
                m_lvl = re.search(r'(\d)', cid)
                if m_lvl and int(m_lvl.group(1)) < 2:
                    continue

                div_info = _pick_course_division(cid, prefer_minor, core_slot_to_courses)
                if not div_info["in_latest_term"] or div_info.get("all_divs_clash_core"):
                    continue
                my_labels = div_info.get("slot_labels") or []
                if my_labels and existing_labels and any(rules.slots_clash(a, b) for a in my_labels for b in existing_labels):
                    continue
                if my_labels and avoid_slots and any(rules.slots_clash(a, b) for a in my_labels for b in avoid_slots):
                    continue

                # Prereq check (must be met or conditional)
                pr_status, _, _ = rules.check_prereq(cid, list(avail_hist), degree=degree, department=department, history_known=True)
                if pr_status not in ("Valid", "Instructor approval is conditional"):
                    continue

                # Restrictions check (must be open to student at projected year)
                if rules.in_prereg_html(cid):
                    hd = rules.check_high_demand(cid, degree, eval_batch_year, department)
                    prr = rules.check_prereg_round(cid, degree, eval_batch_year, department)
                    r_res = hd if (hd and hd != "Valid") else (prr if (prr and prr != "Valid") else "Valid")
                else:
                    r_res = rules.check_restriction(
                        degree, eval_batch_year, department, cid,
                        is_minor=(prefer_minor and div_info["has_minor_div"]),
                    )
                if r_res not in ("Valid", "Not in available data"):
                    continue

                ps = _trend_ps_score(cid, seed_ids, primary_dept_prefix, ps_data)
                is_prio = 1 if (priority_set and cid in priority_set) else 0
                scored.append((is_prio, ps, cid, ci, div_info))

        scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
        out = []
        for _, ps, cid, ci, div_info in scored[:5]:
            out.append({
                "id": cid,
                "code": ci["code"],
                "name": ci["name"],
                "credits": int(div_info["credits"] if div_info.get("credits") is not None else ci["credits"]),
                "slot": div_info["slot"],
                "slot_time": div_info["slot_time"],
                "ps_score": ps,
                "tag": tag_key,
                "reason": reason_text,
                "slot_labels": div_info.get("slot_labels") or [],
            })
        return out

    groups = []
    used_keys = set()

    def _add_group(kind, sem_obj, label, cands):
        if not cands:
            return False
        base_key = f"{kind}_{sem_obj['key']}"
        key = base_key
        n = 2
        while key in used_keys:
            key = f"{base_key}_{n}"
            n += 1
        used_keys.add(key)
        used_ids.add(cands[0]["id"])
        used_slots_by_sem[sem_obj["key"]].update(cands[0]["slot_labels"])
        groups.append({
            "key": key,
            "kind": kind,
            "is_minor": (kind == "minor"),
            "label": label,
            "sem_key": sem_obj["key"],
            "sem_num": sem_obj["num"],
            "candidates": [{k: v for k, v in c.items() if k != "slot_labels"} for c in cands],
        })
        return True

    def _try_minor(sem_obj, branch, m_tag):
        if not branch or branch not in minors_catalog:
            return False
        m_rule = minor_rules.get(branch, {})
        m_short = m_rule.get("short", branch)
        m_cmap = minors_catalog[branch]
        m_comp = set(m_rule.get("compulsory") or [])
        cands = pick_eligible_top5(
            sem_obj,
            list(m_cmap.keys()),
            m_tag,
            prefer_minor=True,
            priority_set=m_comp,
            avoid_slots=used_slots_by_sem[sem_obj["key"]],
            reason_text=f"Next step for {m_short} Minor",
        )
        return _add_group("minor", sem_obj, f"{m_short} Minor", cands)

    de_pool = [cid for cid, ci in courses_index.items() if ci["dept"] in dept_prefixes]
    stem_pool = [cid for cid, ci in courses_index.items() if ci.get("category") == "stem" and ci["dept"] not in dept_prefixes]
    hasmed_pool = [cid for cid, ci in courses_index.items() if ci.get("category") == "hasmed" and ci["dept"] not in dept_prefixes]

    def _try_de(sem_obj):
        cands = pick_eligible_top5(
            sem_obj,
            de_pool,
            "de",
            prefer_minor=False,
            avoid_slots=used_slots_by_sem[sem_obj["key"]],
            reason_text="High people-score dept elective",
        )
        return _add_group("de", sem_obj, "Dept Elective", cands)

    def _try_cat(sem_obj, cat):
        pool = hasmed_pool if cat == "hasmed" else stem_pool
        label = "HASMED Elective" if cat == "hasmed" else "STEM Elective"
        cands = pick_eligible_top5(
            sem_obj,
            pool,
            cat,
            prefer_minor=False,
            avoid_slots=used_slots_by_sem[sem_obj["key"]],
            reason_text=f"High people-score {label.lower()}",
        )
        return _add_group(cat, sem_obj, label, cands)

    primary_minor = minor1 or (detected_minors[0]["branch"] if detected_minors else None)
    stem_met = bool((disc_map.get("stem") or {}).get("met"))
    hasmed_met = bool((disc_map.get("hasmed") or {}).get("met"))

    def _preferred_cat(idx):
        if stem_met and not hasmed_met:
            return "hasmed"
        if hasmed_met and not stem_met:
            return "stem"
        return "stem" if idx == 0 else "hasmed"

    for idx, sem_obj in enumerate(target_sems):
        if primary_minor:
            if idx == 0:
                m_tag = "minor1" if (minor1 == primary_minor) else "minor"
                got_minor = _try_minor(sem_obj, primary_minor, m_tag)
                if got_minor:
                    if not _try_de(sem_obj):
                        _try_cat(sem_obj, _preferred_cat(idx))
                else:
                    _try_de(sem_obj)
                    pref = _preferred_cat(idx)
                    if not _try_cat(sem_obj, pref):
                        _try_cat(sem_obj, "hasmed" if pref == "stem" else "stem")
            else:
                if minor2:
                    got_minor = _try_minor(sem_obj, minor2, "minor2")
                else:
                    m_tag = "minor1" if (minor1 == primary_minor) else "minor"
                    got_minor = _try_minor(sem_obj, primary_minor, m_tag)
                if not got_minor:
                    _try_de(sem_obj)
                pref = _preferred_cat(idx)
                if not _try_cat(sem_obj, pref):
                    _try_cat(sem_obj, "hasmed" if pref == "stem" else "stem")
        else:
            # Electives-only mode: DE + STEM/HASMED alternating across the 2 upcoming semesters
            _try_de(sem_obj)
            pref = _preferred_cat(idx)
            if not _try_cat(sem_obj, pref):
                _try_cat(sem_obj, "hasmed" if pref == "stem" else "stem")

    return groups


def _extract_missing_codes(reason_text):
    return _PREREQ_CODE_RE.findall(re.sub(r'\s+(\d)', r'\1', str(reason_text or "").upper()))


def evaluate_roadmap(
    degree,
    batch_year,
    department,
    history=None,
    structured_history=None,
    extra_completed=None,
    goals=None,
    semesters_plan=None,
    completed_assignments=None,
    completed_tags=None,
    completed_minor_target=None,
    start_sem_override=None,
    academic_category=None,
    credit_targets=None,
):
    department = canonical_department(department)
    degree = str(degree or "B.Tech.").strip()
    goals = goals or {}
    raw_minors = [canonical_department(m) for m in (goals.get("minors") or []) if m]
    selected_minors = []
    for m in raw_minors:
        if m and m not in selected_minors and not _is_own_minor_branch(m, department):
            selected_minors.append(m)
    selected_minors = selected_minors[:_MAX_MINORS]
    role_to_branch = {f"minor{i + 1}": br for i, br in enumerate(selected_minors)}
    branch_to_role = {br: f"minor{i + 1}" for i, br in enumerate(selected_minors)}

    acad_cat = str(academic_category or DEFAULT_ACADEMIC_CATEGORY).strip().lower()
    if acad_cat not in ACADEMIC_CATEGORY_CAPS:
        acad_cat = DEFAULT_ACADEMIC_CATEGORY
    acad_cat_info = ACADEMIC_CATEGORY_CAPS[acad_cat]

    custom_targets = {}
    if isinstance(credit_targets, dict):
        for tk in _EDITABLE_TARGET_KEYS:
            if tk in credit_targets and credit_targets[tk] not in (None, ""):
                try:
                    tv = int(credit_targets[tk])
                    if 0 <= tv <= 120:
                        custom_targets[tk] = tv
                except (TypeError, ValueError):
                    pass

    master = get_master_index()
    minor_rules = master["minor_rules"]
    minors_catalog = master["minors_catalog"]
    courses_index = master["courses_index"]

    dept_prefixes = set(rules._DEPT_TO_ABBREVS.get(department, set()))
    core_codes = _core_codes_for(degree, department)

    entries_by_id = _build_structured_entries(history, structured_history, extra_completed, batch_year)
    completed = classify_completed_courses(entries_by_id, degree, department)

    recorded_sems = {e["sem_num"] for e in completed["electives_and_minors"] if e.get("sem_num") and e["sem_num"] >= 3}
    # Also include semesters where cores were recorded in >= 3 (handles students who took only cores in Sem 3)
    for e in completed["cores"]:
        if e.get("sem_num") and e["sem_num"] >= 3:
            recorded_sems.add(e["sem_num"])

    meta = compute_semester_plan_meta(degree, batch_year, recorded_sems=recorded_sems, start_sem_override=start_sem_override)
    meta["academic_category"] = acad_cat
    meta["academic_category_max"] = acad_cat_info["max"]
    meta["academic_category_short"] = acad_cat_info["short"]
    meta["min_sem_credits"] = MIN_SEM_CREDITS
    meta["honours_mandatory"] = (degree == "Dual Degree (B.Tech. + M.Tech.)")

    completed_assignments = completed_assignments or {}
    completed_tags = completed_tags or {}
    completed_minor_target = {
        _norm(k): canonical_department(str(v).strip())
        for k, v in (completed_minor_target or {}).items()
        if v and not _is_own_minor_branch(str(v).strip(), department)
    }

    semesters_plan = semesters_plan or {}
    norm_plan = {}
    planned_sem_of = defaultdict(list)
    for sem_info in meta["semesters"]:
        sk = sem_info["key"]
        raw_items = semesters_plan.get(sk) or []
        cleaned = []
        for it in raw_items:
            if isinstance(it, str):
                cid = _norm(it)
                tag = ""
            elif isinstance(it, dict):
                cid = _norm(it.get("code") or it.get("id") or "")
                raw_tag = str(it.get("tag") or "").strip().lower()
                tag = raw_tag if raw_tag in VALID_TAGS else ""
            else:
                continue
            if not cid:
                continue
            cleaned.append({"id": cid, "tag": tag})
            planned_sem_of[cid].append(sem_info["num"])
        norm_plan[sk] = cleaned

    # Seed cumulative completed courses (ALL history including 1st-year counts for prerequisites!)
    completed_so_far = set(completed["all_ids"])
    minor_assigned = {role: [] for role in role_to_branch}

    # Assign tags & EXCLUSIVE single-minor assignment for post-1st-year completed electives/minors.
    # - M-tagged scraped courses -> Minor (auto-assigned if uniquely matching 1 minor branch).
    # - Non-M scraped courses -> default "alc" (never falsely inflate STEM/Dept/HASMED!),
    #   marked is_potential_minor=True if present in any minor basket so student can choose ONE minor.
    completed_non_core_out = []
    completed_by_sem = defaultdict(list)
    for ce in completed["electives_and_minors"]:
        cid = ce["id"]
        matching_roles = [role for role, br in role_to_branch.items() if cid in minors_catalog.get(br, {})]
        in_m1 = "minor1" in matching_roles
        in_m2 = "minor2" in matching_roles

        # All minor branches (excluding own major discipline per Sec. 2.5.1) whose basket contains this course
        pot_branches = set((ce.get("minor_branches") or {}).keys())
        own_b = _branch_for_prefix(ce.get("dept", ""))
        if ce.get("is_m_tag") and own_b in minor_rules and not _is_own_minor_branch(own_b, department):
            pot_branches.add(own_b)
        potential_minor_branches = sorted(
            b for b in pot_branches
            if b in minor_rules and not _is_own_minor_branch(b, department)
        )
        potential_minor_shorts = [minor_rules[b].get("short", b) for b in potential_minor_branches]

        user_tag = str(completed_tags.get(cid) or ce.get("explicit_tag") or "").strip().lower()
        explicit_branch = completed_minor_target.get(cid, "")
        legacy_assign = str(completed_assignments.get(cid) or "").strip().lower()

        assigned_minor_branch = ""
        is_potential_minor = False

        if explicit_branch and explicit_branch in minor_rules and user_tag not in ("de", "stem", "hasmed", "ie", "honours"):
            # Explicit single-minor assignment ALWAYS wins (unless user later re-tagged to non-minor)
            assigned_minor_branch = explicit_branch
            tag = branch_to_role.get(explicit_branch, "minor")
        elif user_tag in VALID_TAGS:
            tag = user_tag
            if tag in role_to_branch:
                assigned_minor_branch = role_to_branch[tag]
            elif tag == "minor":
                matching_selected = [b for b in potential_minor_branches if b in branch_to_role]
                if len(matching_selected) == 1:
                    assigned_minor_branch = matching_selected[0]
                    tag = branch_to_role[assigned_minor_branch]
                elif len(selected_minors) == 1 and len(potential_minor_branches) <= 1:
                    assigned_minor_branch = selected_minors[0]
                    tag = branch_to_role[assigned_minor_branch]
                elif len(potential_minor_branches) == 1:
                    assigned_minor_branch = potential_minor_branches[0]
                    tag = branch_to_role.get(assigned_minor_branch, "minor")
            elif tag == "alc" and potential_minor_branches:
                is_potential_minor = True
        elif legacy_assign in role_to_branch:
            tag = legacy_assign
            assigned_minor_branch = role_to_branch[tag]
        elif ce.get("is_m_tag"):
            # M-tag recorded on ASC -> Minor! Auto-assign only if unambiguous (single branch match).
            if len(potential_minor_branches) == 1:
                assigned_minor_branch = potential_minor_branches[0]
            elif own_b in potential_minor_branches:
                assigned_minor_branch = own_b
            tag = branch_to_role.get(assigned_minor_branch, "minor") if assigned_minor_branch else "minor"
        else:
            # Non-M scraped course: default to ALC (do NOT guess STEM/Dept/HASMED!)
            tag = "alc"
            if potential_minor_branches:
                is_potential_minor = True

        # Normalize minorN tag if that minor slot was removed
        if tag in MINOR_ROLE_TAGS and tag not in role_to_branch:
            tag = "minor" if (ce.get("is_m_tag") or assigned_minor_branch) else "alc"

        tag_warning = ""
        if tag == "ie" and (_is_own_dept_course(cid, department, dept_prefixes) or cid in core_codes):
            tag_warning = "Open / Institute Elective cannot be from your own department (Sec. 4.3)."
        elif tag == "honours" and not _is_own_dept_course(cid, department, dept_prefixes):
            tag_warning = "Honours credits must be from your own department (Sec. 2.5.2)."

        item_out = {
            **ce,
            "tag": tag,
            "assigned_tag": tag,
            "matches_m1": in_m1,
            "matches_m2": in_m2,
            "matching_minor_roles": matching_roles,
            "assigned_minor_branch": assigned_minor_branch,
            "assigned_minor_short": minor_rules[assigned_minor_branch].get("short", assigned_minor_branch) if assigned_minor_branch in minor_rules else "",
            "is_potential_minor": is_potential_minor,
            "potential_minor_branches": potential_minor_branches,
            "potential_minor_shorts": potential_minor_shorts,
            "tag_warning": tag_warning,
        }
        completed_non_core_out.append(item_out)
        if ce.get("sem_num"):
            completed_by_sem[ce["sem_num"]].append(item_out)

        if assigned_minor_branch and assigned_minor_branch in branch_to_role:
            minor_assigned[branch_to_role[assigned_minor_branch]].append({
                "id": cid, "code": ce["code"], "credits": ce["credits"], "source": "completed",
            })

    # Chronological simulation across semesters
    sem_results = []
    all_planned_cards = []
    summary = {
        "ok": 0, "warn": 0, "error": 0, "consent": 0,
        "total_planned": 0, "total_planned_credits": 0,
        "blocked_count": 0, "blocked_credits": 0,
    }
    seen_planned_earlier = {}

    gnr_gate = (minor_rules.get("Centre of Studies in Resources Engineering") or {}).get("prereq_gate") or {}
    gnr_req_any = set(gnr_gate.get("required_any") or [])
    gnr_exempt = set(gnr_gate.get("exempt") or [])

    for sem_info in meta["semesters"]:
        sk = sem_info["key"]
        snum = sem_info["num"]
        sem_type = sem_info["sem_type"]
        yip = sem_info["year_in_program"]
        rule_sem_key = sem_info["rule_sem_key"]
        is_completed_sem = bool(sem_info.get("is_completed"))
        planned_items = norm_plan.get(sk, [])
        done_in_sem = completed_by_sem.get(snum, [])

        with rules.use_semester(rule_sem_key):
            eval_batch_year = str(rules.ACADEMIC_YEAR_START - yip + 1)
            cores, core_slot_to_courses = _resolve_core_courses_for_sem(degree, department, yip, completed_so_far)

            resolved_items = []
            for it in planned_items:
                cid = it["id"]
                ci = courses_index.get(cid)
                raw_tag = it["tag"]
                if not raw_tag:
                    tag = _infer_default_tag(cid, department, False, selected_minors, ci, minors_catalog)
                else:
                    tag = raw_tag
                if tag in MINOR_ROLE_TAGS and tag not in role_to_branch:
                    tag = _infer_default_tag(cid, department, False, selected_minors, ci, minors_catalog)
                elif tag == "minor" and selected_minors:
                    matching_roles = [role for role, br in role_to_branch.items() if cid in minors_catalog.get(br, {})]
                    if matching_roles:
                        tag = matching_roles[0]
                    elif len(selected_minors) == 1:
                        tag = "minor1"

                off = (ci or {}).get("offerings", {}).get(sem_type)
                prefer_minor = tag in MINOR_ROLE_TAGS or tag == "minor"
                div_info = _pick_course_division(cid, prefer_minor, core_slot_to_courses, fallback_offering=off)
                credits = int(div_info["credits"] if div_info.get("credits") is not None else ((ci or {}).get("credits") or 6))
                resolved_items.append({
                    "id": cid,
                    "code": ci["code"] if ci else _fmt_code(cid),
                    "name": ci["name"] if ci else _fmt_code(cid),
                    "credits": credits,
                    "tag": tag,
                    "ci": ci,
                    "off": off,
                    "div_info": div_info,
                })

            evaluated_cards = []
            for idx_i, r_it in enumerate(resolved_items):
                cid = r_it["id"]
                tag = r_it["tag"]
                ci = r_it["ci"]
                off = r_it["off"]
                div_info = r_it["div_info"]
                issues = []

                if cid in completed_so_far:
                    if cid in seen_planned_earlier:
                        issues.append({
                            "type": "duplicate",
                            "severity": "error",
                            "message": f"Already planned in Sem {seen_planned_earlier[cid]}.",
                        })
                    else:
                        issues.append({
                            "type": "duplicate",
                            "severity": "error",
                            "message": "Already completed or core course.",
                        })
                elif sum(1 for x in resolved_items if x["id"] == cid) > 1:
                    issues.append({
                        "type": "duplicate",
                        "severity": "error",
                        "message": "Added more than once in this semester.",
                    })

                if ci and ci["terms_offered"] and sem_type not in ci["terms_offered"]:
                    other = " / ".join(ci["terms_offered"])
                    issues.append({
                        "type": "term_mismatch",
                        "severity": "warn",
                        "message": f"Not offered in {sem_type} (2025-26 data shows {other} only).",
                    })
                elif not div_info["in_latest_term"] and not off:
                    issues.append({
                        "type": "term_mismatch",
                        "severity": "warn",
                        "message": f"Not listed in latest {sem_type} 2026-27 catalogue.",
                    })

                core_clashes = div_info.get("core_clashes") or []
                if div_info.get("all_divs_clash_core") and core_clashes:
                    issues.append({
                        "type": "slot_clash",
                        "severity": "error",
                        "message": f"Slot clash with core: {', '.join(core_clashes)}.",
                    })
                elif core_clashes:
                    issues.append({
                        "type": "slot_clash",
                        "severity": "error",
                        "message": f"Chosen section clashes with core: {', '.join(core_clashes)}.",
                    })

                my_labels = div_info.get("slot_labels") or []
                mutual_clashes = []
                if my_labels:
                    for idx_j, other_it in enumerate(resolved_items):
                        if idx_i == idx_j or other_it["id"] == cid:
                            continue
                        o_labels = other_it["div_info"].get("slot_labels") or []
                        if o_labels and any(rules.slots_clash(a, b) for a in my_labels for b in o_labels):
                            if other_it["code"] not in mutual_clashes:
                                mutual_clashes.append(other_it["code"])
                if mutual_clashes:
                    issues.append({
                        "type": "slot_clash",
                        "severity": "error",
                        "message": f"Mutual slot clash with {', '.join(mutual_clashes)}.",
                    })

                if off and off.get("slot_stability") == "changed":
                    issues.append({
                        "type": "slot_varies",
                        "severity": "warn",
                        "message": f"Slot changed between {sem_type} 2025 & 2026. Verify before reg.",
                    })

                consent_needed = False
                pr_status, _, _ = rules.check_prereq(
                    cid, list(completed_so_far), degree=degree, department=department, history_known=True
                )
                if pr_status.startswith("Prerequisite not met"):
                    missing_codes = _extract_missing_codes(pr_status)
                    later_hits = []
                    for mc in missing_codes:
                        sems_with = [x for x in planned_sem_of.get(mc, []) if x >= snum]
                        if sems_with:
                            later_hits.append(f"{_fmt_code(mc)} (Sem {min(sems_with)})")
                    if later_hits:
                        issues.append({
                            "type": "prereq_order",
                            "severity": "error",
                            "message": f"Move prerequisite earlier: {', '.join(later_hits)}.",
                        })
                    else:
                        clean_msg = pr_status.split(". Contact")[0]
                        issues.append({
                            "type": "prereq_unmet",
                            "severity": "error",
                            "message": f"{clean_msg}.",
                        })
                elif pr_status.startswith("Equivalent course already completed"):
                    issues.append({
                        "type": "prereq_unmet",
                        "severity": "error",
                        "message": pr_status,
                    })
                elif pr_status in ("Instructor approval required", "Instructor approval is conditional"):
                    consent_needed = True
                    issues.append({
                        "type": "consent",
                        "severity": "warn",
                        "message": "Instructor consent required." if "required" in pr_status else "Instructor consent conditional.",
                    })
                elif pr_status != "Valid":
                    issues.append({
                        "type": "prereq_unmet",
                        "severity": "error",
                        "message": pr_status,
                    })

                target_branch = role_to_branch.get(tag)
                if target_branch and minor_rules.get(target_branch, {}).get("requires_form_consent"):
                    if not consent_needed:
                        consent_needed = True
                        issues.append({
                            "type": "consent",
                            "severity": "warn",
                            "message": "Google-Form instructor approval required after pre-registration.",
                        })

                # Sec. 4.3: Institute / Open Elective cannot be from own department or core
                if tag == "ie" and (_is_own_dept_course(cid, department, dept_prefixes) or cid in core_codes):
                    issues.append({
                        "type": "ie_own_dept",
                        "severity": "error",
                        "message": "Open / Institute Elective cannot be from your own department (Sec. 4.3). Re-tag as Dept or Honours.",
                    })

                # Sec. 2.5.2: Honours credits must be in the student's own discipline
                if tag == "honours" and not _is_own_dept_course(cid, department, dept_prefixes):
                    issues.append({
                        "type": "honours_dept",
                        "severity": "warn",
                        "message": "Honours credits must be from your own department's Honours list (Sec. 2.5.2). Confirm with DUGC.",
                    })

                if cid.startswith("GNR") and cid not in gnr_exempt and not (gnr_req_any & completed_so_far):
                    issues.append({
                        "type": "prereq_unmet",
                        "severity": "error",
                        "message": "Requires GNR 401 and/or GNR 402 completed in an earlier semester.",
                    })

                is_minor_tag = tag in MINOR_ROLE_TAGS or tag == "minor"
                if div_info["in_latest_term"]:
                    if rules.in_prereg_html(cid):
                        hd = rules.check_high_demand(cid, degree, eval_batch_year, department)
                        prr = rules.check_prereg_round(cid, degree, eval_batch_year, department)
                        r_res = hd if (hd and hd != "Valid") else (prr if (prr and prr != "Valid") else "Valid")
                    else:
                        r_res = rules.check_restriction(
                            degree, eval_batch_year, department, cid,
                            is_minor=(is_minor_tag and div_info["has_minor_div"]),
                        )
                    if r_res not in ("Valid", "Not in available data"):
                        issues.append({
                            "type": "restriction",
                            "severity": "error",
                            "message": r_res,
                        })

                if any(i["severity"] == "error" for i in issues):
                    card_status = "error"
                elif any(i["severity"] == "warn" for i in issues):
                    card_status = "warn"
                else:
                    card_status = "ok"

                if consent_needed:
                    summary["consent"] += 1
                summary[card_status] += 1
                summary["total_planned"] += 1
                if card_status == "error":
                    summary["blocked_count"] += 1
                    summary["blocked_credits"] += r_it["credits"]
                else:
                    summary["total_planned_credits"] += r_it["credits"]
                    if tag in role_to_branch:
                        minor_assigned[tag].append({"id": cid, "code": r_it["code"], "credits": r_it["credits"], "source": f"Sem {snum}"})

                card_obj = {
                    "id": cid,
                    "code": r_it["code"],
                    "name": r_it["name"],
                    "credits": r_it["credits"],
                    "tag": tag,
                    "slot": div_info["slot"],
                    "slot_time": div_info["slot_time"],
                    "in_latest_term": div_info["in_latest_term"],
                    "status": card_status,
                    "consent_needed": consent_needed,
                    "issues": issues,
                    "terms_offered": ci["terms_offered"] if ci else [],
                    "minor_branches": list((ci or {}).get("minor_branches", {}).keys()),
                }
                evaluated_cards.append(card_obj)
                all_planned_cards.append({**card_obj, "sem_num": snum})

            # Accurate credit totals: EXCLUDE blocked (status == 'error') courses!
            done_credits = sum(c["credits"] for c in done_in_sem)
            valid_planned = [c for c in evaluated_cards if c["status"] != "error"]
            planned_credits = sum(c["credits"] for c in valid_planned)
            blocked_cards = [c for c in evaluated_cards if c["status"] == "error"]
            blocked_credits = sum(c["credits"] for c in blocked_cards)
            if is_completed_sem:
                active_cores = cores
                core_credits = sum(c["credits"] for c in cores)
                ddp_credits = 0
                undone_cores_count = 0
            else:
                undone_cores = [c for c in cores if not c["done"]]
                active_cores = undone_cores
                undone_cores_count = len(undone_cores)
                core_credits = sum(c["credits"] for c in undone_cores)
                ddp_credits = sum(
                    c["credits"] for c in undone_cores
                    if _is_ddp_course(c["id"], c["name"], c["credits"], snum, degree)
                ) + sum(
                    c["credits"] for c in valid_planned
                    if _is_ddp_course(c["id"], c["name"], c["credits"], snum, degree)
                )

            minor_credits = (
                sum(c["credits"] for c in done_in_sem if _is_minor_tag_val(c["tag"]))
                + sum(c["credits"] for c in valid_planned if _is_minor_tag_val(c["tag"]))
            )
            elective_credits = (done_credits + planned_credits) - minor_credits

            # Build weekly mini timetable entries & detect pairwise clashes (inside rules.use_semester)
            timetable = []
            for c in active_cores:
                meetings = _meetings_for_slot_labels(c.get("slot_labels") or [])
                timetable.append({
                    "id": c["id"],
                    "code": c["code"],
                    "name": c["name"],
                    "kind": "core",
                    "category": "core",
                    "slot": c.get("slot") or "TBD",
                    "status": "ok",
                    "has_clash": False,
                    "meetings": meetings,
                })
            for dc in done_in_sem:
                d_divs = rules.course_divisions.get(dc["id"], [])
                prefer_m = _is_minor_tag_val(dc["tag"])
                if d_divs:
                    d_cands = [d for d in d_divs if d["is_minor"]] if (prefer_m and any(d["is_minor"] for d in d_divs)) else [d for d in d_divs if not d["is_minor"]]
                    d_pick = (d_cands or d_divs)[0]
                    d_labels = d_pick.get("slot_labels") or []
                    d_slot = d_pick.get("slot_num") or (d_labels[0] if d_labels else "TBD")
                else:
                    fb_slots = ((courses_index.get(dc["id"]) or {}).get("offerings", {}).get(sem_type, {}) or {}).get("latest_slots") or []
                    d_labels = fb_slots
                    d_slot = fb_slots[0] if fb_slots else "TBD"
                timetable.append({
                    "id": dc["id"],
                    "code": dc["code"],
                    "name": dc["name"],
                    "kind": "done",
                    "category": dc["tag"],
                    "slot": d_slot,
                    "status": "ok",
                    "has_clash": False,
                    "meetings": _meetings_for_slot_labels(d_labels),
                })
            for r_it, card in zip(resolved_items, evaluated_cards):
                p_labels = r_it["div_info"].get("slot_labels") or []
                timetable.append({
                    "id": card["id"],
                    "code": card["code"],
                    "name": card["name"],
                    "kind": "planned",
                    "category": card["tag"],
                    "slot": card["slot"],
                    "status": card["status"],
                    "has_clash": False,
                    "meetings": _meetings_for_slot_labels(p_labels),
                })

            timetable_clashes = []
            seen_clash_pairs = set()
            if not is_completed_sem and evaluated_cards:
                for ti in range(len(timetable)):
                    for tj in range(ti + 1, len(timetable)):
                        ea, eb = timetable[ti], timetable[tj]
                        if ea["id"] == eb["id"]:
                            continue
                        if ea["kind"] != "planned" and eb["kind"] != "planned":
                            continue
                        for ma in ea["meetings"]:
                            for mb in eb["meetings"]:
                                if ma["day"] == mb["day"] and ma["start"] < mb["end"] and mb["start"] < ma["end"]:
                                    ma["clash"] = True
                                    mb["clash"] = True
                                    ea["has_clash"] = True
                                    eb["has_clash"] = True
                                    pair_key = tuple(sorted((ea["code"], eb["code"])))
                                    if pair_key not in seen_clash_pairs:
                                        seen_clash_pairs.add(pair_key)
                                        timetable_clashes.append({
                                            "a": ea["code"],
                                            "b": eb["code"],
                                            "day": ma["day"],
                                            "start": max(ma["start"], mb["start"]),
                                            "end": min(ma["end"], mb["end"]),
                                        })

            total_credits = core_credits + done_credits + planned_credits
            load_credits = max(0, total_credits - ddp_credits)
            base_cap = acad_cat_info["max"]
            is_final_sem = (snum == meta["total_sems"])
            max_allowed_credits = max(base_cap, 54) if is_final_sem else base_cap
            min_required_credits = 0 if is_final_sem else MIN_SEM_CREDITS

            sem_warnings = []
            if is_completed_sem:
                credit_status = "ok"
            else:
                if load_credits > max_allowed_credits:
                    credit_status = "overload"
                    sem_warnings.append(f"Exceeds {max_allowed_credits} cr max for {acad_cat_info['short']} (Sec. 5.2).")
                elif load_credits > 36 and max_allowed_credits > 36:
                    credit_status = "heavy"
                    if is_final_sem and load_credits > base_cap:
                        sem_warnings.append(f"Above {base_cap} cr cap; final-sem extension up to 54 cr needs FA approval (Sec. 5.1).")
                elif total_credits > 0 and total_credits < min_required_credits:
                    credit_status = "underload"
                    sem_warnings.append("Below 18 cr minimum semester load.")
                else:
                    credit_status = "ok"
                    if is_final_sem and load_credits > base_cap and load_credits <= 54:
                        sem_warnings.append(f"Above {base_cap} cr cap; final-sem extension up to 54 cr needs FA approval (Sec. 5.1).")

                # Sec. 4.8: At least 1 basic degree requirement course per semester
                if valid_planned and undone_cores_count == 0 and not any(c["tag"] in _DEGREE_REQ_TAGS for c in valid_planned):
                    sem_warnings.append(
                        "Sec. 4.8: Register at least one basic degree requirement course (core or Dept/STEM/HASMED/Open elective) each semester."
                    )

            sem_results.append({
                "num": snum,
                "key": sk,
                "label": sem_info["label"],
                "sem_type": sem_type,
                "academic_year": sem_info["academic_year"],
                "sublabel": sem_info["sublabel"],
                "year_in_program": yip,
                "rule_sem_key": rule_sem_key,
                "rule_label": SEMESTER_REGISTRY[rule_sem_key]["label"],
                "is_completed": is_completed_sem,
                "cores": cores,
                "completed_courses": done_in_sem,
                "planned": evaluated_cards,
                "core_credits": core_credits,
                "elective_credits": elective_credits,
                "minor_credits": minor_credits,
                "done_credits": done_credits,
                "planned_credits": planned_credits,
                "blocked_count": len(blocked_cards),
                "blocked_credits": blocked_credits,
                "total_credits": total_credits,
                "load_credits": load_credits,
                "max_allowed_credits": max_allowed_credits,
                "min_required_credits": min_required_credits,
                "warnings": sem_warnings,
                "credit_status": credit_status,
                "timetable": timetable,
                "timetable_clashes": timetable_clashes,
            })

            for c in cores:
                completed_so_far.add(c["id"])
            for c in evaluated_cards:
                if c["status"] != "error":
                    if c["id"] not in seen_planned_earlier:
                        seen_planned_earlier[c["id"]] = snum
                    completed_so_far.add(c["id"])

    # Minor / Multi-Minor progress (supports up to 4 minors per Sec. 2.5.3)
    minor_codes_by_role = {role: {e["id"] for e in entries} for role, entries in minor_assigned.items()}
    minor_progress = []
    all_completed_set = set(completed["all_ids"])
    for role, branch in role_to_branch.items():
        other_codes = set()
        for o_role, o_set in minor_codes_by_role.items():
            if o_role != role:
                other_codes.update(o_set)
        prog = _evaluate_minor_progress(
            branch, role, minor_rules, minors_catalog,
            minor_assigned[role], all_completed_set, department, other_codes,
        )
        if prog:
            minor_progress.append(prog)

    # Automatic M-tag & 2+ basket minor detection (excludes own major discipline)
    detected_minors = _detect_minors(
        completed_non_core_out, all_planned_cards, minor_rules, minors_catalog, selected_minors, department,
    )

    # Tag & Curriculum Dissection (Requirement 7 + editable targets per Sec. 2.4)
    bucket_order = ["de", "stem", "hasmed", "ie"]
    for role in role_to_branch:
        bucket_order.append(role)
    if (not selected_minors and any(c["tag"] == "minor" for c in completed_non_core_out)) or any(pc["tag"] == "minor" for pc in all_planned_cards):
        bucket_order.append("minor")
    bucket_order.extend(["honours", "alc"])

    def _default_req_for_bucket(k):
        if k in role_to_branch and role_to_branch[k] in minor_rules:
            return minor_rules[role_to_branch[k]].get("min_credits", 30)
        return IITB_REQ_CREDITS.get(k)

    def _req_for_bucket(k):
        if k in custom_targets:
            return custom_targets[k]
        return _default_req_for_bucket(k)

    def _bucket_label(k):
        if k in role_to_branch and role_to_branch[k] in minor_rules:
            return f"{minor_rules[role_to_branch[k]]['short']} Minor"
        return TAG_LABELS[k]

    buckets = {
        k: {
            "key": k,
            "label": _bucket_label(k),
            "default_credits": _default_req_for_bucket(k),
            "required_credits": _req_for_bucket(k),
            "editable": (k in _EDITABLE_TARGET_KEYS),
            "is_custom": (k in custom_targets),
            "done_count": 0,
            "done_credits": 0,
            "planned_count": 0,
            "planned_credits": 0,
            "blocked_count": 0,
            "total_count": 0,
            "total_credits": 0,
            "met": False,
            "courses": [],
        }
        for k in bucket_order
    }
    for c in completed_non_core_out:
        tk = c["tag"]
        if tk not in buckets:
            continue
        b = buckets[tk]
        b["done_count"] += 1
        b["done_credits"] += int(c["credits"])
        b["total_count"] += 1
        b["total_credits"] += int(c["credits"])
        b["courses"].append({"code": c["code"], "credits": int(c["credits"]), "source": "done"})
    for pc in all_planned_cards:
        tk = pc["tag"]
        if tk not in buckets:
            continue
        b = buckets[tk]
        if pc["status"] == "error":
            b["blocked_count"] += 1
            continue
        b["planned_count"] += 1
        b["planned_credits"] += int(pc["credits"])
        b["total_count"] += 1
        b["total_credits"] += int(pc["credits"])
        b["courses"].append({"code": pc["code"], "credits": int(pc["credits"]), "source": f"Sem {pc['sem_num']}"})

    for b in buckets.values():
        req = b["required_credits"]
        b["met"] = bool(req is not None and b["total_credits"] >= req)

    tag_dissection = [buckets[k] for k in bucket_order]

    suggestions = _compute_ghost_suggestions(
        degree=degree,
        department=department,
        selected_minors=selected_minors,
        detected_minors=detected_minors,
        sem_results=sem_results,
        completed_non_core_out=completed_non_core_out,
        all_planned_cards=all_planned_cards,
        all_history_ids=completed["all_ids"],
        tag_dissection=tag_dissection,
        courses_index=courses_index,
        minors_catalog=minors_catalog,
        minor_rules=minor_rules,
    )

    return {
        "advisory": ADVISORY_TEXT,
        "minor_policy_note": MINOR_POLICY_NOTE,
        "meta": meta,
        "goals": {"minors": selected_minors},
        "academic_category": acad_cat,
        "credit_targets": custom_targets,
        "completed": {
            "cores": completed["cores"],
            "first_year": completed["first_year"],
            "electives_and_minors": completed_non_core_out,
        },
        "semesters": sem_results,
        "minor_progress": minor_progress,
        "detected_minors": detected_minors,
        "tag_dissection": tag_dissection,
        "suggestions": suggestions,
        "summary": summary,
    }

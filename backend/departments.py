"""
Single source of truth for department course prefixes and minor branch names.
Normalizes raw LLM-extracted strings (aliases, abbreviations, or full names)
deterministically in Python so the LLM does not need to memorize exact strings.
"""

import re

# ── Course-code prefix -> current department / centre name ───────────────────
# Single source of truth for the "abbreviation mapping": recommender.py and rules.py build their
# lookup tables from this. Names follow the latest ASC data (course restrictions, pre-registration
# criteria). Several prefixes can belong to one unit, and a few units have alternative spellings
# of the prefix in remark text (MEMS/MM, IEOR/IE, ESE/ES). Prefixes below follow the ASC "Running Courses"
# department list (All About Courses), including the seminar/other-suffix codes (AES, CES, ... TDS); the first
# prefix listed for a unit is its primary one (see DEPARTMENT_TO_CODE in model/recommender.py).
DEPT_CODE_TO_NAME: dict[str, str] = {
    "AE":   "Aerospace Engineering",
    "AES":  "Aerospace Engineering",
    "BB":   "Biosciences and Bioengineering",
    "BBS":  "Biosciences and Bioengineering",
    "BS":   "Biosciences and Bioengineering",
    "BT":   "Biosciences and Bioengineering",
    "BM":   "Biosciences and Bioengineering",
    "CE":   "Civil Engineering",
    "CES":  "Civil Engineering",
    "CH":   "Chemistry",
    "CHS":  "Chemistry",
    "CL":   "Chemical Engineering",
    "CLS":  "Chemical Engineering",
    "CM":   "Centre for Climate Studies",
    "CMS":  "Centre for Climate Studies",
    "CP":   "Motilal Oswal Centre for Capital Markets",
    "CPS":  "Motilal Oswal Centre for Capital Markets",
    "CPO":  "Motilal Oswal Centre for Capital Markets",
    "MOCCM": "Motilal Oswal Centre for Capital Markets",   # abbreviation used in remarks (course prefix is CP)
    "CS":   "Computer Science and Engineering",
    "CSS":  "Computer Science and Engineering",
    "DE":   "IDC School of Design",
    "DEP":  "IDC School of Design",
    "ID":   "IDC School of Design",
    "IDC":  "IDC School of Design",
    "DH":   "Koita Centre for Digital Health",
    "DS":   "Centre for Machine Intelligence and Data Science",
    "EC":   "Economics",
    "EE":   "Electrical Engineering",
    "EES":  "Electrical Engineering",
    "EN":   "Energy Science and Engineering",
    "ENS":  "Energy Science and Engineering",
    "ENT":  "Desai Sethi School of Entrepreneurship",
    "EP":   "Engineering Physics",
    "ES":   "Environmental Science and Engineering",
    "ESE":  "Environmental Science and Engineering",
    "ESS":  "Environmental Science and Engineering",
    "ET":   "Centre for Educational Technology",
    "ETS":  "Centre for Educational Technology",
    "GNR":  "Centre of Studies in Resources Engineering",
    "NR":   "Centre of Studies in Resources Engineering",
    "GP":   "Earth Sciences",
    "GS":   "Earth Sciences",
    "GSS":  "Earth Sciences",
    "HS":   "Humanities and Social Sciences",
    "HSS":  "Humanities and Social Sciences",
    "IE":   "Industrial Engineering and Operations Research",
    "IEOR": "Industrial Engineering and Operations Research",
    "IES":  "Industrial Engineering and Operations Research",
    "MA":   "Mathematics",
    "SI":   "Mathematics",
    "MAS":  "Mathematics",
    "ME":   "Mechanical Engineering",
    "MES":  "Mechanical Engineering",
    "SOM":  "Shailesh J. Mehta School of Management",
    "MG":   "Shailesh J. Mehta School of Management",
    "MGT":  "Shailesh J. Mehta School of Management",
    "MNG":  "Shailesh J. Mehta School of Management",
    "IWE":  "Shailesh J. Mehta School of Management",
    "MGS":  "Shailesh J. Mehta School of Management",
    "MM":   "Metallurgical Engineering and Materials Science",
    "MEMS": "Metallurgical Engineering and Materials Science",
    "MMS":  "Metallurgical Engineering and Materials Science",
    "MMM":  "Materials, Manufacturing, and Modelling",
    "MS":   "Makerspace",
    "PH":   "Physics",
    "PHS":  "Physics",
    "PS":   "Ashank Desai Centre for Policy Studies",
    "PSS":  "Ashank Desai Centre for Policy Studies",
    "SC":   "Centre for Systems and Control",
    "SCS":  "Centre for Systems and Control",
    "TD":   "Centre for Technology Alternatives for Rural Areas",
    "TDE":  "Centre for Technology Alternatives for Rural Areas",
    "TDO":  "Centre for Technology Alternatives for Rural Areas",
    "TDS":  "Centre for Technology Alternatives for Rural Areas",
}

# Department names used in older files / the old dropdown -> current name
LEGACY_DEPT_NAMES: dict[str, str] = {
    "Applied Geophysics": "Earth Sciences",
    "Humanities & Social Science": "Humanities and Social Sciences",
    "Humanities and Social Science": "Humanities and Social Sciences",
    "Humanities & Social Sciences": "Humanities and Social Sciences",
    "Systems and Control": "Centre for Systems and Control",
    "Industrial Design Centre": "IDC School of Design",
    "Shailesh J. Mehta School of Management": "Shailesh J. Mehta School of Management",
}


def canonical_department(name):
    """Current name for a department string (unchanged if it is already current or unknown)."""
    s = str(name or "").strip()
    return LEGACY_DEPT_NAMES.get(s, s)


# Canonical prefix -> list of aliases (lowercase)
DEPT_PREFIX_ALIASES: dict[str, list[str]] = {
    "AE":  ["ae", "aero", "aerospace", "aerospace engineering"],
    "BB":  ["bb", "bio", "biosciences", "bioengineering", "bsbe", "biosciences and bioengineering"],
    "CE":  ["ce", "civil", "civil engineering"],
    "CH":  ["ch", "chem", "chemistry"],
    "CL":  ["cl", "chemical", "chem eng", "chemical engineering"],
    "CM":  ["cm", "cms", "climate studies", "centre for climate studies"],
    "CP":  ["cp", "cps", "cpo", "moccm", "capital markets", "centre for capital markets", "motilal oswal centre for capital markets"],
    "CS":  ["cs", "cse", "comp sci", "computer science", "computer science and engineering"],
    "DE":  ["de", "dep", "idc", "idc school of design", "design", "industrial design", "industrial design centre"],
    "DH":  ["dh", "kcdh", "digital health", "centre for digital health", "koita centre for digital health"],
    "DS":  ["ds", "cminds", "data science", "machine intelligence", "centre for machine intelligence and data science"],
    "EC":  ["ec", "eco", "econ", "economics", "economics department"],
    "EE":  ["ee", "elec", "electrical", "electrical engineering"],
    "EN":  ["en", "energy", "energy science", "energy engineering", "energy science and engineering"],
    "ENT": ["ent", "dsse", "entrepreneurship", "desai sethi school of entrepreneurship"],
    "ES":  ["es", "esed", "ese", "env", "environmental", "environmental engineering", "environmental science and engineering"],
    "GNR": ["gnr", "csre", "geoinformatics", "resources engineering", "centre of studies in resources engineering"],
    "ET":  ["et", "educational technology", "centre for educational technology"],
    "GP":  ["gp", "geophysics", "applied geophysics", "earth sciences", "earth science"],
    "GS":  ["gs", "geology", "geosciences"],
    "HS":  ["hs", "hss", "hasmed", "humanities", "social sciences", "humanities and social sciences", "humanities & social science"],
    "IE":  ["ie", "ieor", "industrial engineering", "operations research", "industrial engineering and operations research"],
    "MA":  ["ma", "math", "maths", "mathematics"],
    "ME":  ["me", "mech", "mechanical", "mechanical engineering"],
    "MG":  ["mg", "som", "mgmt", "management", "sjmsom", "shailesh j. mehta school of management"],
    "MM":  ["mm", "mems", "metallurgy", "metallurgical", "materials science", "metallurgical engineering", "metallurgical engineering and materials science"],
    "PH":  ["ph", "ep", "phy", "physics", "engineering physics"],
    "PS":  ["ps", "policy", "policy studies", "ashank desai centre for policy studies"],
    "SC":  ["sc", "syscon", "systems and control", "centre for systems and control"],
    "SI":  ["si", "stat", "stats", "statistics"],
    "SOM": ["som"],
    "TD":  ["td", "ctara", "technology alternatives for rural areas", "centre for technology alternatives for rural areas"],
}

# Prefixes that map to multiple course code prefixes in the catalog
MULTI_PREFIX_EXPANSION: dict[str, list[str]] = {
    "GP":  ["GP", "GS"],   # Earth Sciences
    "GS":  ["GP", "GS"],
    "DE":  ["DE", "DEP"],  # IDC School of Design
    "MG":  ["MG", "SOM"],
    "CM":  ["CM", "CMS"],  # Centre for Climate Studies
    "CMS": ["CM", "CMS"],
    "SOM": ["MG", "SOM"],
}

# Exact Branch names in ASC_Minor_Courses.csv -> aliases (lowercase)
MINOR_BRANCH_ALIASES: dict[str, list[str]] = {
    "Aerospace Engineering": [
        "ae", "aero", "aerospace", "aerospace engineering",
    ],
    "Biosciences and Bioengineering": [
        "bb", "bio", "bsbe", "biosciences", "bioengineering", "biosciences and bioengineering",
    ],
    "Centre for Machine Intelligence and Data Science": [
        "ds", "cminds", "c-minds", "data science", "ai", "artificial intelligence",
        "machine intelligence", "machine intelligence and data science",
        "centre for machine intelligence", "centre for machine intelligence and data science",
    ],
    "Centre for Systems and Control": [
        "sc", "syscon", "systems and control", "centre for systems and control",
    ],
    "Centre of Studies in Resources Engineering": [
        "gnr", "csre", "geoinformatics", "resources engineering",
        "centre of studies in resources engineering",
    ],
    "Chemistry": [
        "ch", "chem", "chemistry",
    ],
    "Computer Science and Engineering": [
        "cs", "cse", "comp sci", "computer science", "computer science and engineering",
    ],
    "Desai Sethi School of Entrepreneurship": [
        "ent", "dsse", "entrepreneurship", "desai sethi school of entrepreneurship",
    ],
    "Economics": [
        "ec", "eco", "econ", "economics",
    ],
    "Electrical Engineering": [
        "ee", "elec", "electrical", "electrical engineering",
    ],
    "Energy Science and Engineering": [
        "en", "dese", "energy", "energy science", "energy engineering", "energy science and engineering",
    ],
    "Koita Centre for Digital Health": [
        "dh", "kcdh", "digital health", "healthcare informatics", "centre for digital health",
        "koita centre for digital health",
    ],
    "Motilal Oswal Centre for Capital Markets": [
        "cp", "moccm", "financial markets", "finance", "capital markets", "centre for capital markets",
        "motilal oswal centre for capital markets",
    ],
    "Nuclear Engineering": [
        "nuclear", "nuclear engineering",
    ],
    "Industrial Engineering and Operations Research": [
        "ie", "ieor", "industrial engineering", "operations research",
        "industrial engineering and operations research",
    ],
    "Mathematics": [
        "ma", "math", "maths", "mathematics",
    ],
    "Mechanical Engineering": [
        "me", "mech", "mechanical", "mechanical engineering",
    ],
    "Metallurgical Engineering and Materials Science": [
        "mm", "mems", "metallurgy", "metallurgical", "materials science",
        "metallurgical engineering", "metallurgical engineering and materials science",
    ],
    "Physics": [
        "ph", "ep", "phy", "physics", "engineering physics",
    ],
    "Robotics": [
        "robotics", "robot", "robotics minor",
    ],
    "Shailesh J. Mehta School of Management": [
        "mg", "som", "mgmt", "management", "sjmsom", "shailesh j. mehta school of management",
    ],
    "Statistics": [
        "si", "stat", "stats", "statistics",
    ],
}

# Build fast lowercase lookup dicts
_DEPT_ALIAS_TO_PREFIX: dict[str, str] = {}
for _prefix, _aliases in DEPT_PREFIX_ALIASES.items():
    _DEPT_ALIAS_TO_PREFIX[_prefix.lower()] = _prefix
    for _a in _aliases:
        _DEPT_ALIAS_TO_PREFIX[_a.lower().strip()] = _prefix

_MINOR_ALIAS_TO_BRANCH: dict[str, str] = {}
for _branch, _aliases in MINOR_BRANCH_ALIASES.items():
    _MINOR_ALIAS_TO_BRANCH[_branch.lower()] = _branch
    for _a in _aliases:
        _MINOR_ALIAS_TO_BRANCH[_a.lower().strip()] = _branch


def _clean_key(raw: str) -> str:
    s = str(raw).strip().lower()
    s = re.sub(r"\b(department|dept\.?|minor|programme|program|courses?)\b", "", s)
    return re.sub(r"\s+", " ", s).strip()


def resolve_department_prefixes(raw_list: list[str] | None) -> set[str]:
    """Resolve a list of raw department names/abbreviations into canonical course prefixes."""
    out: set[str] = set()
    for item in raw_list or []:
        if not item:
            continue
        raw_s = str(item).strip()
        key = _clean_key(raw_s)
        prefix = _DEPT_ALIAS_TO_PREFIX.get(raw_s.lower()) or _DEPT_ALIAS_TO_PREFIX.get(key)
        if prefix:
            out.update(MULTI_PREFIX_EXPANSION.get(prefix, [prefix]))
        elif re.fullmatch(r"[A-Za-z]{2,4}", raw_s):
            # Pass through valid short course prefixes even if not in the table (e.g. BM, ET, TD)
            out.add(raw_s.upper())
    return out


def resolve_minor_branches(raw_list: list[str] | None) -> list[str]:
    """Resolve a list of raw minor names/abbreviations into exact ASC_Minor_Courses Branch names."""
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_list or []:
        if not item:
            continue
        raw_s = str(item).strip()
        key = _clean_key(raw_s)
        branch = _MINOR_ALIAS_TO_BRANCH.get(raw_s.lower()) or _MINOR_ALIAS_TO_BRANCH.get(key)
        if branch and branch not in seen:
            seen.add(branch)
            out.append(branch)
        elif raw_s and raw_s not in seen:
            # Keep original if unrecognized so downstream lookup behaves safely
            seen.add(raw_s)
            out.append(raw_s)
    return out


# ── Shared lookup tables (used by Browse Courses catalogue & legacy callers) ──
DEPT_ABBREVS: dict[str, str] = dict(DEPT_CODE_TO_NAME)

DEPARTMENT_TO_CODE: dict[str, str] = {}
for _code, _name in DEPT_CODE_TO_NAME.items():
    DEPARTMENT_TO_CODE.setdefault(_name, _code)
for _old_name, _new_name in LEGACY_DEPT_NAMES.items():
    if _new_name in DEPARTMENT_TO_CODE:
        DEPARTMENT_TO_CODE.setdefault(_old_name, DEPARTMENT_TO_CODE[_new_name])

# Full department name -> every abbreviation that refers to it
DEPT_TO_ABBREVS: dict[str, set[str]] = {}
for _abbr, _full in DEPT_ABBREVS.items():
    DEPT_TO_ABBREVS.setdefault(_full, set()).add(_abbr)
for _old_name, _new_name in LEGACY_DEPT_NAMES.items():
    if _new_name in DEPT_TO_ABBREVS:
        DEPT_TO_ABBREVS.setdefault(_old_name, set(DEPT_TO_ABBREVS[_new_name]))

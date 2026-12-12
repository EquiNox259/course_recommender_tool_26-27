"""
Single source of truth for department course prefixes and minor branch names.
Normalizes raw LLM-extracted strings (aliases, abbreviations, or full names)
deterministically in Python so the LLM does not need to memorize exact strings.
"""

import re

# Canonical prefix -> list of aliases (lowercase)
DEPT_PREFIX_ALIASES: dict[str, list[str]] = {
    "AE":  ["ae", "aero", "aerospace", "aerospace engineering"],
    "BB":  ["bb", "bio", "biosciences", "bioengineering", "bsbe", "biosciences and bioengineering"],
    "CE":  ["ce", "civil", "civil engineering"],
    "CH":  ["ch", "chem", "chemistry"],
    "CL":  ["cl", "chemical", "chem eng", "chemical engineering"],
    "CS":  ["cs", "cse", "comp sci", "computer science", "computer science and engineering"],
    "DE":  ["de", "idc", "design", "industrial design", "industrial design centre"],
    "DH":  ["dh", "kcdh", "digital health", "centre for digital health"],
    "DS":  ["ds", "cminds", "data science", "machine intelligence", "centre for machine intelligence and data science"],
    "EC":  ["ec", "eco", "econ", "economics", "economics department"],
    "EE":  ["ee", "elec", "electrical", "electrical engineering"],
    "EN":  ["en", "energy", "energy science", "energy engineering", "energy science and engineering"],
    "ENT": ["ent", "dsse", "entrepreneurship", "desai sethi school of entrepreneurship"],
    "ES":  ["es", "esed", "ese", "env", "environmental", "environmental engineering", "environmental science and engineering"],
    "GNR": ["gnr", "csre", "geoinformatics", "resources engineering", "centre of studies in resources engineering"],
    "GP":  ["gp", "geophysics", "applied geophysics", "earth sciences"],
    "GS":  ["gs", "earth sciences", "geology"],
    "HS":  ["hs", "hss", "hasmed", "humanities", "social sciences", "humanities and social sciences", "humanities & social science"],
    "IE":  ["ie", "ieor", "industrial engineering", "operations research", "industrial engineering and operations research"],
    "MA":  ["ma", "math", "maths", "mathematics"],
    "ME":  ["me", "mech", "mechanical", "mechanical engineering"],
    "MG":  ["mg", "som", "mgmt", "management", "sjmsom", "shailesh j. mehta school of management"],
    "MM":  ["mm", "mems", "metallurgy", "metallurgical", "materials science", "metallurgical engineering", "metallurgical engineering and materials science"],
    "PH":  ["ph", "ep", "phy", "physics", "engineering physics"],
    "SC":  ["sc", "syscon", "systems and control", "centre for systems and control"],
    "SI":  ["si", "stat", "stats", "statistics"],
    "SOM": ["som"],
}

# Prefixes that map to multiple course code prefixes in the catalog
MULTI_PREFIX_EXPANSION: dict[str, list[str]] = {
    "MG":  ["MG", "SOM"],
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


# ── Department display names (used by the eligibility rules, the recommender's query
#    expansion and the Browse Courses page) ──
DEPT_ABBREVS: dict = {
    'AE':    'Aerospace Engineering',
    'BB':    'Biosciences and Bioengineering',
    'CE':    'Civil Engineering',
    'CL':    'Chemical Engineering',
    'CS':    'Computer Science and Engineering',
    'CH':    'Chemistry',
    'EE':    'Electrical Engineering',
    'EN':    'Energy Science and Engineering',
    'EP':    'Engineering Physics',
    'ES':    'Environmental Science and Engineering',
    'ESE':   'Environmental Science and Engineering',
    'GNR':   'Centre of Studies in Resources Engineering',
    'GP':    'Applied Geophysics',
    'HSS':   'Humanities & Social Science',
    'IE':    'Industrial Engineering and Operations Research',
    'IEOR':  'Industrial Engineering and Operations Research',
    'MA':    'Mathematics',
    'ME':    'Mechanical Engineering',
    'MEMS':  'Metallurgical Engineering and Materials Science',
    'MM':    'Metallurgical Engineering and Materials Science',
    'PH':    'Physics',
    'SC':    'Systems and Control',
    'SOM':   'Shailesh J. Mehta School of Management',
}

DEPARTMENT_TO_CODE: dict = {
    "Aerospace Engineering": "AE",
    "Computer Science and Engineering": "CS",
    "Chemical Engineering": "CL",
    "Chemistry": "CH",
    "Civil Engineering": "CE",
    "Economics": "EC",
    "Electrical Engineering": "EE",
    "Energy Science and Engineering": "EN",
    "Environmental Science and Engineering": "ES",
    "Applied Geophysics": "GP",
    "Industrial Engineering and Operations Research": "IE",
    "Mathematics": "MA",
    "Mechanical Engineering": "ME",
    "Metallurgical Engineering and Materials Science": "MM",
    "Physics": "PH",
}

# Full department name -> every abbreviation that refers to it
DEPT_TO_ABBREVS: dict = {}
for _abbr, _full in DEPT_ABBREVS.items():
    DEPT_TO_ABBREVS.setdefault(_full, set()).add(_abbr)

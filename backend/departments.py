"""
Single source of truth for department names and their abbreviations.

DEPT_ABBREVS maps every abbreviation that can appear in course codes, remarks or queries
to the full department name used in the frontend dropdown.
DEPARTMENT_TO_CODE maps a dropdown department name to its primary course-code prefix.
"""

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

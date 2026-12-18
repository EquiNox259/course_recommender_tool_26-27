import os
from google import genai
from google.genai import types
import json
from typing import Optional
from pydantic import BaseModel, Field

class Constraints(BaseModel):
    include_departments: list[str] = Field(default_factory=list, description="Departments whose courses should be recommended, e.g., ['EE', 'CS']")
    exclude_departments: list[str] = Field(default_factory=list, description="Departments whose courses should not be recommended, e.g., ['EE', 'CS']")
    exclude_courses: list[str] = Field(default_factory=list, description="Specific course codes that should not be recommended, e.g., ['CS 747']")
    minor: list[str] = Field(default_factory=list, description="Minor basket(s) the user wants recommendations from, e.g., ['CS', 'CMInDS', 'EE']")
    easy_grading: bool = Field(default=False, description="True if the user explicitly asks for easy grading, GPA booster, etc.")
    popular: bool = Field(default=False, description="True if the user explicitly asks for popular courses using the keywords 'popular' or 'popularity'")
    common_only: bool = Field(default=False, description="True if the user explicitly asks for courses common to / shared between / in the intersection of multiple specified minors")
    credits_exact: list[int] = Field(default_factory=list, description="Exact credit values requested, e.g., [6] for '6 credit courses' or [3, 4] for '3 or 4 credits'")
    credits_min: Optional[int] = Field(default=None, description="Minimum credits requested (inclusive), e.g., 6 for 'at least 6 credits'")
    credits_max: Optional[int] = Field(default=None, description="Maximum credits requested (inclusive), e.g., 4 for 'at most 4 credits' or 'under 6 credits'")
    course_levels: list[int] = Field(default_factory=list, description="Requested course level hundreds, e.g., [200, 300] for '200 or 300 level', [600, 700, 800] for 'PG/graduate level', [100, 200, 300, 400] for 'UG only'")
    include_slots: list[str] = Field(default_factory=list, description="Specific timetable slots requested, e.g., ['5', '6'] or ['X']")
    exclude_slots: list[str] = Field(default_factory=list, description="Timetable slots to exclude, e.g., ['4', '5'] for 'no 8am / early morning slots', or ['1', '2']")
    exclude_days: list[str] = Field(default_factory=list, description="Days of week to avoid, using 3-letter codes from ['MON', 'TUE', 'WED', 'THU', 'FRI']")
    include_days: list[str] = Field(default_factory=list, description="Days on which the user wants the course to have at least one class, 3-letter codes, e.g. ['MON'] for 'courses on Monday'")
    only_days: list[str] = Field(default_factory=list, description="Days the course's classes must ALL fall on, 3-letter codes, e.g. ['TUE', 'THU'] for 'only Tuesday/Thursday courses'")
    include_instructors: list[str] = Field(default_factory=list, description="Instructor/professor names the user wants courses taught by, exactly as the user wrote them without titles, e.g. ['Sunthar'] for 'courses by Prof Sunthar'")
    exclude_instructors: list[str] = Field(default_factory=list, description="Instructor/professor names to avoid, e.g. ['Mani Bhushan'] for 'not taught by Mani Bhushan'")
    course_types: list[str] = Field(default_factory=list, description="Course types wanted, from ['theory', 'lab', 'project', 'seminar', 'non-credit']; empty if not specified")
    exclude_course_types: list[str] = Field(default_factory=list, description="Course types to avoid, from ['theory', 'lab', 'project', 'seminar', 'non-credit'], e.g. ['lab'] for 'no labs'")
    course_type: Optional[str] = Field(default=None, description="Deprecated: use course_types. 'Theory' / 'Lab' / null")

class QueryOptimization(BaseModel):
    is_valid: bool = Field(description="True if query contains genuine academic intent, False otherwise")
    reject_reason: str = Field(description="Explanation of why query is invalid, or empty string if valid")
    combined: list[str] = Field(description="Every extracted concept, field, and structural modifier")
    primary: list[str] = Field(description="Core academic subjects and technical concepts only")
    secondary: list[str] = Field(description="Modifiers such as 'advanced', 'introductory', 'fundamentals', etc.")
    expanded: list[str] = Field(default_factory=list, description="Academic/career context expansion generated using Steps 3 and 4")
    constraints: Constraints = Field(default_factory=lambda: Constraints(), description="Structured constraint object")
    minor_query_type: str = Field(default="simple", description="'simple' if the query only asks for a list of minor courses with no extra filters; 'stacked' if the query asks for minor courses AND additional constraints (e.g. easy grading, topic exclusions, difficulty filters). Set to 'simple' if no minor is mentioned.")

class ValidCourses(BaseModel):
    valid_course_codes: list[str] = Field(description="List of course codes that are contextually correct and related to search intent, containing at most 20 of the most relevant courses.")

class LLMService:
    def __init__(self):
        api_key = os.getenv("GEMINI_API_KEY")
        if api_key:
            # Local dev: AI Studio key from .env
            self.client = genai.Client(api_key=api_key)
        else:
            # Production: Agent Platform (Vertex) via the runtime service account
            self.client = genai.Client(
                vertexai=True,
                project=os.environ.get("GOOGLE_CLOUD_PROJECT", "project-36fcd4f8-2381-4cd1-9f2"),
                location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
            )

    def filter_courses(self, original_query: str, search_intent: dict, candidate_courses: list) -> str:
        """
        Takes a student's original query, search intent and a list of candidate course dicts,
        uses Gemini to strip out contextually irrelevant options, and returns a string.
        """
        if not self.client:
            raise ValueError("GEMINI_API_KEY environment variable is not set.")
            
        # Formulate course text block for context (truncate descriptions to 250 chars to save input tokens)
        course_string = "\n".join([
            f"- {c['code']}: {c['name']} (Description: {c.get('description')[:250] if isinstance(c.get('description'), str) else 'N/A'}...)" 
            for c in candidate_courses
        ])
        
        system_instruction = (
            "You are an academic advisor backend filter. Your job is to look at a student's original search query, "
            "their parsed search intent, and a list of candidate courses with their descriptions. "
            "Remove courses that are contextually completely incorrect, unrelated, or violate any exclusions/negations "
            "specified in the original search query. "
            "Select at most 20 of the most relevant courses. "
            "Return a clean JSON object containing an array under the key 'valid_course_codes'."
            "For ML related queries, unless explicity stated, do not recomend courses that are the application of ML in a very specific highly unrelated field " \
            "like Geophysics, energy etc. " \
            "Prioritize direct semantic matches first. If the number of direct semantic matches is short (e.g., fewer than 6-8 courses), be more lenient and include neighboring fields, broader applications, or related courses to ensure the student receives a sufficient list of options. However, if there are plenty of direct semantic matches already available, remain strict and filter out adjacent or less direct courses to avoid cluttering the list."
        )
        
        response = self.client.models.generate_content(
            model="gemini-3.1-flash-lite",
            contents=[
                f"Candidate Courses:\n{course_string}", 
                f"Student Original Query: {original_query}",
                f"Student Parsed Intent: {json.dumps(search_intent)}"
            ],
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_schema=ValidCourses,
                temperature=0.0,
                seed=42,
                thinking_config=types.ThinkingConfig(thinking_budget=0)
            )
        )

        um = response.usage_metadata
        print(f"[TOKENS] prompt={um.prompt_token_count} "
                  f"cached={getattr(um, 'cached_content_token_count', 0)} "
                  f"out={um.candidates_token_count}")
               
        return response.text
    
    def rephrase_and_extract_intent(self, raw_query: str) -> dict:
        """
        Validates the query for academic intent and extracts structured 
        n-gram keywords in a single, unified LLM API call.
        """
        if not self.client:
            # If no client is available, raise error so fallback logic in recommender runs
            raise ValueError("LLM client not initialized due to missing API Key.")

        system_prompt = (
            "You are an expert academic search query optimizer and safety gatekeeper. "
            "Your job is to analyze a student's informal query, validate it, and convert it into structured academic search concepts for a university course recommender.\n\n"


            "STEP 1: VALIDATE THE INPUT\n"
            "Determine whether the query expresses genuine intent to search for academic courses, topics, fields, careers, research areas, or technical skills.\n"
            "Set 'is_valid' to false only if the query is meaningless keyboard gibberish (e.g. 'asdfgh'), profanity with no academic intent, or completely unrelated conversational text (e.g. 'tell me a joke'). "
            "Otherwise set 'is_valid' to true.\n\n"

            "Rules:"
            "- Reject greetings.\n"
            "- Reject casual conversation.\n"
            "- Reject jokes.\n"
            "- Reject roleplay.\n"
            "- Reject coding questions unrelated to course recommendations.\n"
            "- Reject mathematics.\n"
            "- Reject programming help.\n"
            "- Reject health.\n"
            "- Reject travel.\n"
            "- Reject shopping.\n"
            "- Reject entertainment.\n"
            "- Reject current events.\n"
            "- Reject requests unrelated to university course selection.\n\n"

            "STEP 2: EXTRACT KEYPHRASES (Only if 'is_valid' is true)\n"
            "Extract complete academic phrases. Never split multi-word concepts into individual words. "
            "For example, return 'machine learning' instead of both 'machine' and 'learning'. "
            "Likewise return 'computer vision', 'fluid mechanics', 'control systems', and 'natural language processing' as complete phrases.\n"
            "Expand common abbreviations whenever possible (e.g. 'dsa' -> 'data structures and algorithms, 'ML' -> 'machine learning', 'AI' -> 'artificial intelligence', 'NLP' -> 'natural language processing',' CV' -> 'computer vision', 'RL' -> 'reinforcement learning', 'OR' -> 'operations research' ).\n\n"


            "STEP 3: ACADEMIC CONTEXT EXPANSION\n"
            "Generate an 'expanded' list containing additional academic concepts that are strongly related to the user's goals.\n"
            "Do NOT generate synonyms.\n"
            "Instead include prerequisite subjects, supporting mathematics, foundational topics, neighboring research areas, commonly co-studied subjects, and advanced follow-up topics.\n"
            "For example:\n"
            "- 'machine learning' may expand to 'optimization', 'probability', 'statistics', 'linear algebra', 'deep learning', and 'pattern recognition'.\n"
            "- 'computer vision' may expand to 'image processing', 'deep learning', and 'geometry'.\n\n"


            "STEP 4: CAREER CONTEXT EXPANSION\n"
            "If the user mentions a profession, career goal, research domain, or industry instead of academic subjects, infer the academic topics typically required.\n"
            "For example:\n"
            "- 'consulting' -> 'operations research', 'optimization', 'statistics', 'decision analysis', 'economics', 'business strategy', 'data analytics'.\n"
            "- 'quantitative finance' -> 'probability', 'stochastic processes', 'optimization', 'time series', 'financial mathematics'.\n"
            "- 'robotics engineer' -> 'control systems', 'embedded systems', 'computer vision', 'signal processing', 'motion planning'.\n"
            "Limit the expanded list to at most 10 phrases. "
            "Do not invent unrelated concepts.\n\n"
           
            "STEP 5: CONSTRAINT IDENTIFICATION\n"
            "Identify any explicit constraints or preferences specified by the user regarding the returned courses.\n"
            "Populate the 'constraints' object using only information explicitly mentioned by the user.\n"
            "Do not infer constraints that were not stated.\n\n"


            "Supported constraints:\n"
            "- include_departments: Department course prefixes/names to restrict to (e.g. ['EE'], ['CS', 'MA']). Only when user asks for courses from a department, NOT a minor.\n"
            "- exclude_departments: Department course prefixes/names to exclude (e.g. ['EE', 'ME']).\n"
            "- exclude_courses: Specific course codes to exclude (e.g. ['CS 747', 'EE 769']).\n"
            "- minor: Minor programme(s) the user asks for (e.g. ['CS'], ['CMInDS'], ['Robotics'], ['EE']). Only when user explicitly mentions 'minor'.\n"
            "- easy_grading: True ONLY if the user explicitly asks for easy/generous/lenient grading, high AA/AB percentage, GPA/CPI booster, scoring courses, or easy courses. Do NOT infer from 'introductory' or 'beginner'.\n"
            "- popular: True ONLY if the user explicitly asks for popular / trending / widely taken courses.\n"
            "- common_only: True ONLY if the user explicitly asks for courses common to / shared between / in the intersection of multiple specified minors.\n"
            "- credits_exact: Exact credit value(s) requested (e.g. '6 credit courses' -> [6], '3 or 4 credits' -> [3, 4]). Do NOT turn 'half semester' / 'full semester' / 'first half' into a credit filter; that is handled separately.\n"
            "- credits_min: Minimum credits inclusive (e.g. 'at least 6 credits' -> 6, 'more than 4 credits' -> 5).\n"
            "- credits_max: Maximum credits inclusive (e.g. 'at most 6 credits' -> 6, 'under 6 credits' / 'less than 6 credits' -> 5).\n"
            "- course_levels: Course level hundreds if specified (e.g. '200 level' -> [200], '3xx and 4xx' -> [300, 400], 'PG / 600+ level' -> [600, 700, 800], 'UG only' -> [100, 200, 300, 400]). 500-level courses and other courses that are open to both UG and PG are included automatically for 'UG' and 'PG' requests - do NOT add 500 unless the user asks for 500-level.\n"
            "- include_slots: Specific slots requested (e.g. 'slot 5' -> ['5'], 'slot 8 or 9' -> ['8', '9'], 'slot X' -> ['X']).\n"
            "- exclude_slots: Specific slots to avoid (e.g. 'not in slot 1' -> ['1'], 'no 8am / no early morning slots' -> ['4', '5', 'XE'], 'no evening / 5pm slots' -> ['12', 'XA', 'XB']).\n"
            "- exclude_days: Days of week to avoid using ['MON', 'TUE', 'WED', 'THU', 'FRI'] (e.g. 'no Friday classes' -> ['FRI'], 'free on Mondays' -> ['MON']).\n"
            "- include_days: Days on which the course should have at least one class (e.g. 'courses on Monday' -> ['MON']).\n"
            "- only_days: Days that ALL of the course's classes must fall on (e.g. 'only Tuesday and Thursday courses' -> ['TUE', 'THU']).\n"
            "- include_instructors: Names of instructors / professors whose courses the user wants (e.g. 'courses taught by Prof. P Sunthar' -> ['P Sunthar'], 'Sharayu Moharir or Vikram Gadre courses' -> ['Sharayu Moharir', 'Vikram Gadre']). Copy the name as written, drop titles like Prof / Dr / Mr. Only when the user names a person.\n"
            "- exclude_instructors: Names of instructors to avoid (e.g. 'not taught by Mani Bhushan' -> ['Mani Bhushan'], 'avoid Prof Rao' -> ['Rao']).\n"
            "- Instructor names are NOT academic topics: never put them in combined, primary, secondary or expanded. 'courses by Prof Sunthar' has an empty topic, so leave those lists EMPTY.\n"
            "- course_types: Types wanted, from ['theory', 'lab', 'project', 'seminar', 'non-credit'] (e.g. 'lab courses' -> ['lab'], 'theory or seminar courses' -> ['theory', 'seminar']). A theory course that has a lab slot also counts as 'lab'.\n"
            "- exclude_course_types: Types to avoid (e.g. 'no labs' -> ['lab'], 'no projects or seminars' -> ['project', 'seminar']).\n"
            "- course_type: deprecated, leave null.\n\n"

            "IMPORTANT — Departments vs Minors:\n"
            "- A minor programme (constraints.minor) is NOT the same as a department prefix (include_departments).\n"
            "- 'CS minor courses' -> minor = ['CS'], include_departments = []\n"
            "- 'CMInDS minor courses' -> minor = ['CMInDS'], include_departments = []\n"
            "- 'EE department courses' -> include_departments = ['EE'], minor = []\n"
            "- 'EE minor courses from CS department' -> minor = ['EE'], include_departments = ['CS']\n"
            "- Common course prefixes: AE, BB, CE, CH, CL, CM, CP, CS, DE, DH, DS, EC, EE, EN, ENT, ES, ET, GNR, GP, GS, HS, IE, IWE, MA, ME, MG, MM, MMM, MS, PH, PS, SC, SI, SOM, TD.\n"
            "- A bare 2-4 letter prefix in a query such as 'CM courses' or 'CM' is a course prefix, NOT a topic. Copy it as written into include_departments and leave combined, primary, secondary and expanded EMPTY. Never guess a topic from the letters: CM = Centre for Climate Studies (not Chemistry), CH = Chemistry, CL = Chemical Engineering, CP = Capital Markets, DH = Digital Health, ET = Educational Technology, MS = Makerspace, PS = Policy Studies, TD = Technology Alternatives for Rural Areas.\n"
            "- Never put constraints (credits, slots, days, grading, department names, minor names) into combined, primary, secondary, or expanded. Those lists are for academic topics/subjects ONLY.\n"
            "- If the query ONLY specifies constraints (e.g. '6 credit CS minor courses' or 'easy grading 3 credit courses') with no academic topic, leave combined, primary, secondary, and expanded EMPTY.\n\n"

            "STEP 6: MINOR QUERY TYPE CLASSIFICATION\n"
            "If the query mentions a minor program, set minor_query_type to 'stacked' if additional constraints or topics are present, else 'simple'.\n\n"

            "CRITICAL REQUIREMENTS:\n"
            "- Output ONLY valid JSON matching the schema.\n"
            "- Never split compound academic concepts into separate tokens.\n"
            "- Do not infer constraints that the user did not explicitly request.\n"
            "- If there are no primary keywords, leave combined empty.\n\n"

            "Example 1 ('advanced machine learning and computer vision'):\n"
            "{\"is_valid\": true, \"reject_reason\": \"\", \"combined\": [\"machine learning\", \"computer vision\", \"advanced\"], \"primary\": [\"machine learning\", \"computer vision\"], \"secondary\": [\"advanced\"], \"expanded\": [\"optimization\", \"probability\", \"deep learning\", \"image processing\"], \"constraints\": {\"include_departments\": [], \"exclude_departments\": [], \"exclude_courses\": [], \"minor\": [], \"easy_grading\": false, \"popular\": false, \"common_only\": false, \"credits_exact\": [], \"credits_min\": null, \"credits_max\": null, \"course_levels\": [], \"include_slots\": [], \"exclude_slots\": [], \"exclude_days\": [], \"course_type\": null}, \"minor_query_type\": \"simple\"}\n\n"

            "Example 2 ('only 6 credit CS minor courses with good grading and no Friday classes'):\n"
            "{\"is_valid\": true, \"reject_reason\": \"\", \"combined\": [], \"primary\": [], \"secondary\": [], \"expanded\": [], \"constraints\": {\"include_departments\": [], \"exclude_departments\": [], \"exclude_courses\": [], \"minor\": [\"CS\"], \"easy_grading\": true, \"popular\": false, \"common_only\": false, \"credits_exact\": [6], \"credits_min\": null, \"credits_max\": null, \"course_levels\": [], \"include_slots\": [], \"exclude_slots\": [], \"exclude_days\": [\"FRI\"], \"course_type\": null}, \"minor_query_type\": \"stacked\"}\n\n"

            "Example 3 ('3 or 4 credit machine learning courses from EE excluding EE 769 no 8am slots'):\n"
            "{\"is_valid\": true, \"reject_reason\": \"\", \"combined\": [\"machine learning\"], \"primary\": [\"machine learning\"], \"secondary\": [], \"expanded\": [\"deep learning\", \"optimization\", \"probability\", \"statistics\"], \"constraints\": {\"include_departments\": [\"EE\"], \"exclude_departments\": [], \"exclude_courses\": [\"EE 769\"], \"minor\": [], \"easy_grading\": false, \"popular\": false, \"common_only\": false, \"credits_exact\": [3, 4], \"credits_min\": null, \"credits_max\": null, \"course_levels\": [], \"include_slots\": [], \"exclude_slots\": [\"4\", \"5\", \"XE\"], \"exclude_days\": [], \"course_type\": null}, \"minor_query_type\": \"simple\"}\n\n"

            "Example 4 (Invalid - 'tell me a joke'):\n"
            "{\"is_valid\": false, \"reject_reason\": \"Query is not related to university course selection.\", \"combined\": [], \"primary\": [], \"secondary\": [], \"expanded\": [], \"constraints\": {\"include_departments\": [], \"exclude_departments\": [], \"exclude_courses\": [], \"minor\": [], \"easy_grading\": false, \"popular\": false, \"common_only\": false, \"credits_exact\": [], \"credits_min\": null, \"credits_max\": null, \"course_levels\": [], \"include_slots\": [], \"exclude_slots\": [], \"exclude_days\": [], \"course_type\": null}, \"minor_query_type\": \"simple\"}"
        )

        try:
            response = self.client.models.generate_content(
                model="gemini-3.1-flash-lite",
                contents=raw_query,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    response_schema=QueryOptimization,
                    temperature=0.0,  # Kept low for deterministic safety sorting
                    seed=42,
                    thinking_config=types.ThinkingConfig(thinking_budget=0)
                )
            )

            um = response.usage_metadata
            print(f"[TOKENS] prompt={um.prompt_token_count} "
                  f"cached={getattr(um, 'cached_content_token_count', 0)} "
                  f"out={um.candidates_token_count}")

            result = json.loads(response.text.strip())
            
            # Defensive structural fallbacks to ensure keys exist
            if "is_valid" not in result:
                result["is_valid"] = True
                
            for key in ["combined", "primary", "secondary", "expanded"]:
                if key not in result or not isinstance(result[key], list):
                    result[key] = []
                    
            default_constraints = Constraints().model_dump()
            if "constraints" not in result or not isinstance(result["constraints"], dict):
                result["constraints"] = default_constraints
            else:
                c_dict = result["constraints"]
                for k, v in default_constraints.items():
                    if k not in c_dict or (isinstance(v, list) and not isinstance(c_dict[k], list)):
                        c_dict[k] = v

            if "minor_query_type" not in result or result["minor_query_type"] not in ("simple", "stacked"):
                result["minor_query_type"] = "simple"
            return result
            
        except Exception as e:
            print(f"[LLM COMBINED PIPELINE ERROR] Fallback due to: {e}")
            clean_raw = [w.strip() for w in raw_query.lower().split() if w.strip()]
            return {
                "is_valid": True,
                "reject_reason": "",
                "combined": clean_raw,
                "primary": clean_raw,
                "secondary": [],
                "expanded": [],
                "constraints": Constraints().model_dump(),
                "minor_query_type": "simple"
            }

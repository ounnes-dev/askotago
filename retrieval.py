"""Retrieval for the rebuilt Otago chatbot.

Finds facts in otago.db for a user question. No Prolog, no PySwip:
every answer comes from the SQLite database, which holds the
138 verified Otago facts (124 from university.pl, plus 14 from
the 2026-11-07 website refresh).

How it works:
  1. Work out the topic (keyword match on the topic_keyword table)
     and the intent (dates, fees, contacts, ...).
  2. Pull the matching facts from the database.
  3. Look up dates, fees and totals in rules.py (the old Prolog
     rules, now plain Python functions).
  4. If nothing matches, say so and point at AskOtago -- never guess.

Run the checks with:  python test_retrieval.py
"""

import json
import math
import re
import sqlite3
from datetime import date
from pathlib import Path

import rules

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "otago.db"

# College names as they appear in the database -> display name.
COLLEGES = {
    "carrington": "Carrington College",
    "studholme": "Studholme College",
    "arana": "Arana College",
    "aquinas": "Aquinas College",
    "castle_192": "192 Castle Street",
    "caroline_freeman": "Caroline Freeman College",
    "cumberland": "Cumberland College",
    "hayward": "Hayward College",
    "knox": "Knox College",
    "salmond": "Salmond College",
    "selwyn": "Selwyn College",
    "toroa": "Toroa College",
    "unicol": "University College (UniCol)",
}

# Extra words that point at a topic but are not in topic_keyword.
EXTRA_KEYWORDS = {
    "dorm": "accommodation",
    "dormitory": "accommodation",
    "wifi": "it_support",
    "laptop": "it_support",
    "ielts": "admissions",
    "english": "admissions",
    "parking": "transportation",
    "car": "transportation",
    "shuttle": "transportation",
    "borrow": "library",
    "loan": "library",
    "clubs": "student_life",
    "club": "student_life",
    "apply": "admissions",
    "application": "admissions",
    "division": "faculties",
    "divisions": "faculties",
    "subject": "faculties",
    "subjects": "faculties",
    "printers": "academic_information",
    "discount": "transportation",
}

# Which facts belong to each topic (for a general "tell me about X").
TOPIC_FACTS = {
    "admissions": ["international_application_deadline",
                   "international_application_method",
                   "international_application_window",
                   "undergraduate_ielts_requirement",
                   "minimum_entry_age",
                   "undergraduate_entrance_qualification",
                   "english_test_validity_years",
                   "international_admissions_contact"],
    "faculties": ["division", "division_description"],
    "academic_information": ["learning_platform", "student_account_access",
                             "student_portal"],
    "examinations": ["exam_period", "special_exam_period",
                     "special_consideration_deadline_days",
                     "special_consideration_method"],
    "administration": ["ask_otago_phone_nz", "ask_otago_phone_international",
                       "ask_otago_email", "student_portal"],
    "library": ["library_loan_limit", "library_standard_loan_weeks",
                "library_short_loan_period", "library_email", "library_phone",
                "library_group_booking_advance_days",
                "library_group_booking_duration_hours"],
    "accommodation": ["accommodation_fee_2027", "accommodation_entry_fee_2027",
                      "accommodation_contact", "accommodation_phone"],
    "transportation": ["university_shuttle", "campus_parking_spaces",
                       "student_bus_discount"],
    "student_life": ["student_clubs_count", "student_clubs_description"],
    "it_support": ["it_support_email", "it_support_phone", "wifi_network"],
}

TOPIC_LABELS = {
    "admissions": "Admissions",
    "faculties": "Faculties & divisions",
    "academic_information": "Academic information",
    "examinations": "Examinations",
    "administration": "Administration",
    "library": "Library",
    "accommodation": "Accommodation",
    "transportation": "Transport",
    "student_life": "Student life",
    "it_support": "IT support",
}

# Words that carry no meaning when matching a question to a fact.
_FACT_STOPWORDS = {
    "how", "what", "when", "where", "which", "who", "do", "does", "did",
    "is", "are", "was", "were", "can", "could", "should", "would", "i",
    "me", "my", "you", "your", "the", "a", "an", "to", "for", "of", "in",
    "on", "at", "about", "tell", "please", "it", "there", "otago",
    "university", "new", "zealand", "have", "has", "get", "need", "needs",
}


def _stem(word):
    """Light stemming so 'applications' matches 'application',
    'parking' matches 'park', and 'sporting' matches 'sport'."""
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("ing"):
        stemmed = word[:-3]
        if len(stemmed) > 1 and stemmed[-1] == stemmed[-2]:
            stemmed = stemmed[:-1]
        return stemmed
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


ACCOUNT_SERVICES = {
    "evision": "eVision, the student portal",
    "blackboard": "Blackboard",
    "student_email": "your student email",
    "printers": "campus printers",
    "uo_wifi": "the campus Wi-Fi (uo_wifi)",
}

DIVISION_NAMES = {"commerce": "commerce", "humanities": "humanities",
                  "sciences": "sciences", "science": "sciences",
                  "health": "health_sciences"}

# Words that make a context-free follow-up ("how much is it?") make
# sense. A message whose only content words are NOT in here (and not
# otherwise recognised) is gibberish, not a follow-up.
_FOLLOWUP_VOCAB = {
    "much", "many", "cost", "costs", "price", "fee", "fees", "total",
    "email", "phone", "number", "contact", "call", "more", "info",
    "information", "details", "detail", "open", "hours", "deadline",
    "date", "dates", "long", "apply", "link", "website", "same", "other",
    "another", "next", "first", "last", "cheaper", "cheapest",
    "expensive", "why", "that", "this", "them", "those", "one", "and",
    "also", "about", "what", "how", "then", "else", "too", "again",
    "yes", "no", "ok", "okay", "start", "end", "semester", "exam",
}


def _fix_typos(text):
    """Replace near-miss spellings ("librery", "acommodation") with the
    closest word the bot knows. Used only to retry a failed question."""
    import difflib
    vocab = set(_topic_keywords()) | set(EXTRA_KEYWORDS) | set(COLLEGES) | {
        "accommodation", "library", "semester", "deadline", "eligible",
        "borrow", "contact", "email", "phone", "compare", "cheapest",
        "scholarship", "carrington", "studholme", "selwyn", "cumberland",
        "salmond", "aquinas", "hayward", "unicol", "tuition", "exams",
        "application", "admission", "international", "commerce",
        "humanities", "sciences", "portal", "password", "living",
        "college", "colleges", "eligibility", "accommodation", "student",
        "students", "international", "undergraduate", "qualification",
        "requirement", "requirements", "timetable", "campus", "university",
    }
    out = []
    for word in re.findall(r"[A-Za-z0-9']+|[^A-Za-z0-9']+", text):
        low = word.lower()
        if len(low) >= 5 and low.isalpha() and low not in vocab:
            close = difflib.get_close_matches(low, vocab, n=1, cutoff=0.84)
            if close:
                word = close[0]
        out.append(word)
    return "".join(out)


def _explicit_age(low):
    """An age the user states about themselves ("I'm 15", "15 years old")."""
    match = re.search(r"\b(?:i'?m|i am)\b[^0-9]{0,12}(\d{1,3})\b", low)
    if not match:
        match = re.search(r"\b(\d{1,3})\s*(?:years?\s*old|yrs?\s*old|y/o)\b", low)
    if match and 10 <= int(match.group(1)) <= 100:
        return int(match.group(1))
    return None


def _rank_topic_facts(topic, tokens):
    """The topic's facts ranked by overlap with the question.

    Returns only the facts sharing a content word with the question,
    best match first (ties kept). The topic's own name does not count
    as a match -- 'tell me about admissions' has no content word left
    once 'admissions' is removed, so it gets the whole topic set.
    When nothing matches, returns the whole topic set instead.
    """
    topic_words = {_stem(w) for w in topic.split("_")}
    topic_words |= {_stem(w) for w in _words(TOPIC_LABELS.get(topic, ""))}
    question_words = ({_stem(w) for w in tokens
                       if w not in _FACT_STOPWORDS} - topic_words)
    scored = []
    for predicate in TOPIC_FACTS.get(topic, []):
        for fact in _facts_for(predicate):
            fact_words = {_stem(w) for w in _words(fact["text"])}
            score = len(question_words & fact_words)
            if score:
                scored.append((score, fact))
    if not scored:
        facts = []
        for predicate in TOPIC_FACTS.get(topic, []):
            facts += _facts_for(predicate)
        return facts
    best = max(score for score, _ in scored)
    return [fact for score, fact in scored if score == best]


# Follow-up questions the bot can answer, per topic.
SUGGESTIONS = {
    "general": ["How much is Carrington College?",
                "When are the Semester 2 exams?",
                "What is the library email?"],
    "examinations": ["Is today in an exam period?",
                     "When is the next exam period?",
                     "How do I apply for special consideration?"],
    "accommodation": ["Compare Carrington and Studholme.",
                      "How much is Studholme College?",
                      "What is the cheapest college?"],
    "library": ["What is the library email?",
                "How many books can I borrow?",
                "How do I contact AskOtago?"],
    "admissions": ["What IELTS score do I need?",
                   "When is the application deadline?",
                   "How do I apply?"],
    "it_support": ["What is the Wi-Fi network?",
                   "How do I contact IT support?"],
    "student_life": ["How many clubs are there?",
                     "How do I contact AskOtago?"],
    "transportation": ["Is there a free shuttle bus?",
                       "How do I contact AskOtago?"],
    "faculties": ["What divisions does Otago have?",
                  "How do I contact AskOtago?"],
    "academic_information": ["What learning platform does Otago use?",
                             "How do I contact AskOtago?"],
    "administration": ["How do I contact AskOtago?",
                       "What is the student portal?"],
}

ASK_OTAGO = ("AskOtago: university@otago.ac.nz, 0800 80 80 98 (in NZ), "
             "+64 3 479 7000 (international)")


def _db():
    return sqlite3.connect(DB_PATH)


# Keywords hidden inside a token by a typo or a missing space
# ("iapply", "ieltscore"): the keyword still counts. Only long,
# distinctive keywords -- short ones ("age", "fee") would match
# inside unrelated words ("language", "coffee").
_SUBSTRING_KEYWORDS = ("apply", "ielts", "deadline", "admission",
                       "library", "accommodation", "borrow",
                       "scholarship", "parking", "contact", "semester")


def _expand_tokens(tokens):
    """Add any long keyword hidden inside a token to the token list."""
    extra = []
    for token in tokens:
        for keyword in _SUBSTRING_KEYWORDS:
            if keyword in token and keyword != token \
                    and keyword not in extra:
                extra.append(keyword)
    return tokens + extra


def _words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def _topic_keywords():
    """keyword -> topic, from the topic_keyword table."""
    with _db() as db:
        rows = db.execute("SELECT topic, keyword FROM topic_keyword").fetchall()
    mapping = {kw: topic for topic, kw in rows}
    mapping.update(EXTRA_KEYWORDS)
    return mapping


def _detect_topic(tokens):
    """First topic whose keyword appears in the question, or None."""
    mapping = _topic_keywords()
    for token in tokens:
        if token in mapping:
            return mapping[token]
    return None


def _detect_colleges(text, tokens):
    """Colleges named in the question, in order of appearance."""
    found = []
    low = text.lower()
    if "192 castle" in low or "castle street" in low or "castle" in tokens:
        found.append("castle_192")
    if "caroline freeman" in low or "caroline" in tokens:
        found.append("caroline_freeman")
    if "university college" in low or "unicol" in tokens:
        found.append("unicol")
    for college in ("carrington", "studholme", "arana", "aquinas",
                    "cumberland", "hayward", "knox", "salmond",
                    "selwyn", "toroa"):
        if college in tokens and college not in found:
            found.append(college)
    return found


def _detect_semester(text):
    """'Semester 1 2027' -> 'semester1_2027'; no year -> the 2026 key."""
    low = text.lower()
    year = re.search(r"\b(20\d{2})\b", low)
    year = year.group(1) if year else "2026"
    if re.search(r"semester\s*1\b|sem\s*1\b", low):
        return f"semester1_{year}"
    if re.search(r"semester\s*2\b|sem\s*2\b", low):
        return f"semester2_{year}"
    return None


def _facts_for(predicate):
    """All facts for one predicate, as rendered fact dicts."""
    out = []
    with _db() as db:
        rows = db.execute(
            "SELECT args_json, raw FROM facts WHERE predicate = ?",
            (predicate,),
        ).fetchall()
    for args_json, raw in rows:
        args = json.loads(args_json)
        out.append({"predicate": predicate, "args": args, "raw": raw,
                    "text": render_fact(predicate, args)})
    return out


# --- Meaning-based fallback retrieval (TF-IDF, stdlib only) ---------
# When no keyword or intent matches a question, this is the last
# resort before the honest fallback: rank the rendered fact
# sentences by TF-IDF cosine similarity to the question and return
# the best few. It only fires when at least two of the question's
# words appear in the knowledge base -- with a single shared word
# ("campus"), any fact mentioning it would "match", however
# unrelated it is. Words like "campus" and "student" are stopwords
# here: they are about the university in general, not about a fact.

# Predicates that are routing/meta data, not answers -- never
# returned by the meaning-based search.
_SEMANTIC_EXCLUDED_PREDICATES = {
    "information_topic", "topic_category", "topic_keyword",
    "university_name", "university_city", "university_country",
    "university_campus", "university_website",
}

_SEMANTIC_STOPWORDS = _FACT_STOPWORDS | {
    "student", "students", "campus", "university", "dunedin",
    "zealand", "much", "many", "like", "first", "else", "know",
    "something", "anything", "someone", "get", "got", "make",
    "take", "come", "go", "going", "want", "wants", "look", "looking",
}

_SEMANTIC_MIN_TERMS = 2      # question words found in the knowledge base
_SEMANTIC_THRESHOLD = 0.15   # minimum cosine similarity
_SEMANTIC_TOP_N = 3          # facts returned at most

_TFIDF_INDEX = None  # built lazily once, then cached


def _tfidf_tokens(text):
    """Stemmed content words for the meaning-based search."""
    return [_stem(w) for w in _words(text)
            if w not in _SEMANTIC_STOPWORDS and not w.isdigit()]


def _build_tfidf_index():
    """(idf, [(fact, {term: weight}, norm)]) over rendered facts."""
    docs = []
    with _db() as db:
        rows = db.execute(
            "SELECT predicate, args_json, raw FROM facts").fetchall()
    for predicate, args_json, raw in rows:
        if predicate in _SEMANTIC_EXCLUDED_PREDICATES:
            continue
        args = json.loads(args_json)
        text = render_fact(predicate, args)
        docs.append(({"predicate": predicate, "args": args,
                      "raw": raw, "text": text}, _tfidf_tokens(text)))
    doc_count = len(docs)
    doc_freq = {}
    for _, tokens in docs:
        for term in set(tokens):
            doc_freq[term] = doc_freq.get(term, 0) + 1
    idf = {term: math.log(doc_count / freq)
           for term, freq in doc_freq.items()}
    vectors = []
    for fact, tokens in docs:
        weights = {}
        for term in tokens:
            weights[term] = weights.get(term, 0) + idf[term]
        norm = math.sqrt(sum(w * w for w in weights.values()))
        vectors.append((fact, weights, norm))
    return idf, vectors


def _tfidf_index():
    """The TF-IDF index, built once and cached for the session."""
    global _TFIDF_INDEX
    if _TFIDF_INDEX is None:
        _TFIDF_INDEX = _build_tfidf_index()
    return _TFIDF_INDEX


def _semantic_search(question):
    """Best-matching facts by TF-IDF cosine similarity.

    Returns [(score, fact), ...] best first, or [] when the question
    shares fewer than _SEMANTIC_MIN_TERMS words with the knowledge
    base, when the best fact shares fewer than two of the question's
    words (a single shared word is how "classes" matches the entry
    age fact instead of the teaching dates), or when nothing scores
    above _SEMANTIC_THRESHOLD. The other facts returned must match
    on the same words as the best fact, so one question does not
    pull in facts about two different things.
    """
    idf, vectors = _tfidf_index()
    query_terms = [t for t in _tfidf_tokens(question) if t in idf]
    if len(set(query_terms)) < _SEMANTIC_MIN_TERMS:
        return []
    query_weights = {}
    for term in query_terms:
        query_weights[term] = query_weights.get(term, 0) + idf[term]
    query_norm = math.sqrt(sum(w * w for w in query_weights.values()))
    if query_norm == 0:
        return []
    scored = []
    for fact, weights, norm in vectors:
        if norm == 0:
            continue
        dot = sum(query_weights[t] * weights.get(t, 0)
                  for t in query_weights)
        score = dot / (query_norm * norm)
        if score >= _SEMANTIC_THRESHOLD:
            matched = set(query_weights) & set(weights)
            scored.append((score, fact, matched))
    scored.sort(key=lambda item: -item[0])
    if not scored or len(scored[0][2]) < 2:
        return []
    keep_terms = scored[0][2]
    chosen = [(score, fact) for score, fact, matched in scored[:_SEMANTIC_TOP_N]
              if len(matched) >= 2 and matched & keep_terms]
    return chosen


def _topic_for_predicate(predicate):
    """Which topic a predicate belongs to, or None."""
    for topic, predicates in TOPIC_FACTS.items():
        if predicate in predicates:
            return topic
    return None


def _semester_label(semester):
    """'semester1_2027' -> 'Semester 1 2027' (any year)."""
    match = re.match(r"semester(\d)_(\d{4})$", semester or "")
    if match:
        return f"Semester {match.group(1)} {match.group(2)}"
    return semester


def _pretty_date(iso):
    y, m, d = int(iso[0:4]), int(iso[5:7]), int(iso[8:10])
    months = ["January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November",
              "December"]
    return f"{d} {months[m - 1]} {y}"


def _render_support_contact(args):
    """Resolve a support_contact pointer to real contact details."""
    topic, contact = args[0], args[1]
    if contact == "ask_otago":
        return f"For {topic} enquiries, contact {ASK_OTAGO}."
    if contact == "library":
        email, phone = rules.library_contact_details()
        return f"Library contact: {email}, {phone}."
    if contact == "accommodation_office":
        email, phone = rules.accommodation_contact_details()
        return f"Accommodation office contact: {email}, {phone}."
    if contact == "it_service_desk":
        email, phone = rules.it_support_contact()
        return f"IT Service Desk contact: {email}, {phone}."
    # No contact details for this office in the knowledge base.
    return (f"For {topic} enquiries, contact the "
            f"{contact.replace('_', ' ').title()} — AskOtago "
            "(university@otago.ac.nz) can point you to them.")


def render_fact(predicate, args):
    """One fact as a plain-English sentence (for answers and prompts)."""
    if predicate == "accommodation_fee_2027":
        return (f"The 2027 accommodation fee for {COLLEGES[args[0]]} "
                f"is NZD {int(args[1]):,}.")
    if predicate == "accommodation_entry_fee_2027":
        return f"The 2027 accommodation entry fee is NZD {int(args[0]):,}."
    if predicate == "exam_period":
        return (f"The {_semester_label(args[0])} exam period runs from "
                f"{_pretty_date(args[1])} to {_pretty_date(args[2])}.")
    if predicate == "special_exam_period":
        return (f"The {_semester_label(args[0])} special exam period runs "
                f"from {_pretty_date(args[1])} to {_pretty_date(args[2])}.")
    if predicate == "library_loan_limit":
        return f"Students can borrow up to {args[0]} items from the library."
    if predicate == "library_standard_loan_weeks":
        return f"The standard library loan period is {args[0]} weeks."
    if predicate == "library_short_loan_period":
        return f"A short-loan period of {args[0]} days is listed."
    if predicate == "library_email":
        return f"The library email is {args[0]}."
    if predicate == "library_phone":
        return f"The library phone number is {args[0]}."
    if predicate == "library_group_booking_advance_days":
        return f"Group study rooms must be booked {args[0]} days in advance."
    if predicate == "library_group_booking_duration_hours":
        return f"Group study rooms can be booked for {args[0]} hours."
    if predicate == "ask_otago_email":
        return f"AskOtago email: {args[0]}."
    if predicate == "ask_otago_phone_nz":
        return f"AskOtago phone (NZ): {args[0]}."
    if predicate == "ask_otago_phone_international":
        return f"AskOtago phone (international): {args[0]}."
    if predicate == "accommodation_contact":
        return f"Accommodation office email: {args[0]}."
    if predicate == "accommodation_phone":
        return f"Accommodation office phone: {args[0]}."
    if predicate == "it_support_email":
        return f"IT Service Desk email: {args[0]}."
    if predicate == "it_support_phone":
        return f"IT Service Desk phone: {args[0]}."
    if predicate == "living_cost_minimum_nzd":
        return f"Estimated living costs start at NZD {int(args[0]):,}."
    if predicate == "living_cost_maximum_nzd":
        return f"Estimated living costs go up to NZD {int(args[0]):,}."
    if predicate == "living_cost_period_weeks":
        return f"Living costs are estimated over {args[0]} weeks."
    if predicate == "student_clubs_count":
        return f"There are over {args[0]} student clubs and societies."
    if predicate == "student_clubs_description":
        return args[0]
    if predicate == "university_shuttle":
        return ("There is no free university shuttle bus."
                if not args[0] else
                "There is a free university shuttle bus.")
    if predicate == "campus_parking_spaces":
        return f"There are {args[0]:,} parking spaces on campus."
    if predicate == "student_bus_discount":
        return ("Students get a discount on bus fares."
                if args[0] else "There is no student bus discount.")
    if predicate == "wifi_network":
        return f"The campus Wi-Fi network is {args[0]}."
    if predicate == "learning_platform":
        return "The learning platform is Aoroa (Brightspace)."
    if predicate == "student_portal":
        return f"The student portal is {args[0]}."
    if predicate == "student_account_access":
        return ("Your student account gives you access to "
                f"{ACCOUNT_SERVICES.get(args[0], args[0])}.")
    if predicate == "undergraduate_ielts_requirement":
        return (f"Undergraduate entry needs IELTS {args[0]} overall, with "
                f"no band below {args[1]} (some programmes may ask for more).")
    if predicate == "minimum_entry_age":
        return (f"The minimum entry age is {args[0]}, by the first day "
                "of classes.")
    if predicate == "english_test_validity_years":
        return f"English test results are valid for {args[0]} years."
    if predicate == "international_application_deadline":
        return (f"The international application deadline for "
                f"{_semester_label(args[0])} is {_pretty_date(args[1])}.")
    if predicate == "international_application_method":
        return f"International students apply through {args[0]}."
    if predicate == "international_application_window":
        return (f"Applications for {args[0]} open {args[1]} and close "
                f"{args[2]}; teaching starts in {args[3]}.")
    if predicate == "special_consideration_deadline_days":
        return (f"Special consideration must be applied for within "
                f"{args[0]} days.")
    if predicate == "special_consideration_method":
        return f"Special consideration is applied for through {args[0]}."
    if predicate == "division_description":
        return f"{args[0].replace('_', ' ').title()}: {args[1]}"
    if predicate == "division":
        return f"One of Otago's divisions is {args[0].replace('_', ' ').title()}."
    if predicate == "undergraduate_entrance_qualification":
        return args[0]
    if predicate == "university_name":
        return f"The university is the {args[0]}."
    if predicate == "university_city":
        return f"It is in {args[0].title()}."
    if predicate == "university_country":
        return f"It is in {args[0]}."
    if predicate == "university_campus":
        return "The main campus is in Dunedin."
    if predicate == "university_website":
        return f"Website: {args[0]}"
    if predicate == "international_admissions_contact":
        # Pointer fact: the contact is AskOtago, say so in plain words.
        return f"For admissions questions, contact {ASK_OTAGO}."
    if predicate == "support_contact":
        # Pointer fact: resolve the contact key to real details.
        return _render_support_contact(args)
    if predicate == "information_topic":
        return f"The knowledge base covers {args[0]}."
    if predicate == "topic_category":
        return f"{args[0]} is in the {args[1]} category."
    if predicate == "topic_keyword":
        return f"'{args[1]}' is a keyword for {args[0]}."
    # Anything else: plain words, never raw Prolog "predicate(args)."
    return (f"{predicate.replace('_', ' ')}: "
            f"{', '.join(str(a) for a in args if a is not None)}.")


class ConversationContext:
    """What the last few turns were about, for follow-up questions."""

    def __init__(self):
        self.last_topic = None
        self.last_college = None
        self.last_semester = None
        self.last_intent = None
        self.turns = []  # (question, answer) pairs, newest last
        # Eligibility checker state: what the student has told us.
        self.eligibility = {"age": None, "ielts_overall": None,
                            "ielts_bands": {}, "qualification": None}
        self.eligibility_active = False

    def update(self, result):
        if result.get("topic"):
            self.last_topic = result["topic"]
        if result.get("college"):
            self.last_college = result["college"]
        if result.get("semester"):
            self.last_semester = result["semester"]
        # A fallback or greeting says nothing about what the student
        # was asking, so it must not erase the last real intent.
        if result.get("intent") and result["intent"] not in (
                "fallback", "greeting", "thanks", "help", "clarification"):
            self.last_intent = result["intent"]

    def add_turn(self, question, answer):
        self.turns.append((question, answer))
        self.turns = self.turns[-6:]  # keep only the last few turns


class RetrievalResult(dict):
    """What retrieve() found: intent, facts, computed values, suggestions."""


def _result(intent, topic=None, college=None, semester=None, facts=None,
            computed=None, suggestions=None, fallback=False):
    return RetrievalResult(
        intent=intent, topic=topic, college=college, semester=semester,
        facts=facts or [], computed=computed or {},
        suggestions=suggestions or [], fallback=fallback)


def _suggestions_for(topic):
    return SUGGESTIONS.get(topic or "general", SUGGESTIONS["general"])


def _contact_facts(topic):
    """Contact facts for a topic (from rules.py, which reads the DB)."""
    facts = []
    if topic == "library":
        email, phone = rules.library_contact_details()
        facts += _facts_for("library_email") + _facts_for("library_phone")
    elif topic == "accommodation":
        facts += (_facts_for("accommodation_contact")
                  + _facts_for("accommodation_phone"))
    elif topic == "it_support":
        facts += _facts_for("it_support_email") + _facts_for("it_support_phone")
    else:  # general / admissions / examinations -> AskOtago
        facts += (_facts_for("ask_otago_email")
                  + _facts_for("ask_otago_phone_nz")
                  + _facts_for("ask_otago_phone_international"))
    return facts


# --- Eligibility checker: "can I get in?" as a conversation --------
# The criteria are the DB facts: minimum_entry_age, IELTS
# (undergraduate_ielts_requirement), entrance qualification
# (undergraduate_entrance_qualification). Age and IELTS are numbers,
# so those verdicts are exact; the qualification is a generic rule,
# so its verdict is always "likely equivalent -- confirm with
# AskOtago". Parsing is deliberately modest: an age is an integer
# 10-100, an IELTS score is a decimal 1.0-9.0, a qualification is
# a keyword. Anything fancier would risk inventing a verdict.

_QUALIFICATION_PHRASES = ("university entrance", "high school",
                          "secondary school", "a-level", "a level",
                          "baccalaureate", "diploma")
_QUALIFICATION_TOKENS = {"ib": "IB", "bac": "bac"}
_BAND_NAMES = ("writing", "reading", "listening", "speaking")


def _parse_age(low):
    """An age (10-100) from a message, or None."""
    match = re.search(r"\b(?:i'?m|i am|age)\b[^0-9]{0,12}(\d{1,3})\b", low)
    if match and 10 <= int(match.group(1)) <= 100:
        return int(match.group(1))
    match = re.search(
        r"\b(\d{1,3})\s*(?:years?\s*old|yrs?\s*old|years?)\b", low)
    if match and 10 <= int(match.group(1)) <= 100:
        return int(match.group(1))
    for match in re.finditer(r"\b(\d{1,3})\b", low):
        if 10 <= int(match.group(1)) <= 100:
            return int(match.group(1))
    return None


def _parse_ielts_overall(low):
    """IELTS overall score (1.0-9.0), or None."""
    # "6.5 overall" first: a number before "overall" is the overall.
    match = re.search(r"(\d(?:\.\d)?)\s*overall", low)
    if match and 1.0 <= float(match.group(1)) <= 9.0:
        return float(match.group(1))
    # "overall is 5.5": the number follows "overall".
    match = re.search(r"overall\D{0,12}?(\d(?:\.\d)?)", low)
    if match and 1.0 <= float(match.group(1)) <= 9.0:
        return float(match.group(1))
    # "IELTS 6.5": the number follows "IELTS" -- unless a band name
    # sits between them ("IELTS writing is 6.0" is a band, not the
    # overall, so it must not be recorded as the overall).
    match = re.search(r"ielts(.{0,12}?)(\d(?:\.\d)?)", low)
    if match and not any(band in match.group(1) for band in _BAND_NAMES):
        score = float(match.group(2))
        if 1.0 <= score <= 9.0:
            return score
    return None


def _parse_ielts_bands(low):
    """{band: score} for the bands named in the message."""
    bands = {}
    for band in _BAND_NAMES:
        score = None
        match = re.search(band + r"\D{0,10}?(\d(?:\.\d)?)", low)
        if match:
            score = float(match.group(1))
        if score is None:
            match = re.search(
                r"(\d(?:\.\d)?)\s*(?:in|for)?\s*" + band, low)
            if match:
                score = float(match.group(1))
        if score is not None and 1.0 <= score <= 9.0:
            bands[band] = score
    return bands


def _parse_qualification(low, tokens):
    """The qualification phrase the user named, or None."""
    for phrase in _QUALIFICATION_PHRASES:
        if phrase in low:
            return phrase
    for token, phrase in _QUALIFICATION_TOKENS.items():
        if token in tokens:
            return phrase
    return None


def _is_eligibility_trigger(low, words):
    """Is this message asking to check eligibility?"""
    if "eligib" in low:  # eligible / eligibility
        return True
    # "I'm 15, can I apply?" -- a stated age plus a question about
    # applying is an eligibility check, not "how do I apply".
    if _explicit_age(low) is not None and (
            words & {"apply", "enrol", "enroll", "admit", "accepted",
                     "study", "enter", "join"}
            or "get in" in low or "get into" in low):
        return True
    if "do i meet" in low and ("requirement" in words
                               or "criteria" in words):
        return True
    if "check" in low and ("get in" in low or "get into" in low):
        return True
    if "tell you" in low and ("get into" in low or "get in" in low):
        return True
    if "let me know" in low and ("get into" in low or "get in" in low):
        return True
    return False


_THANKS_WORDS = {"thank", "thanks", "thankyou", "thx"}
_QUESTION_WORDS = {"what", "when", "where", "which", "who", "how", "why",
                   "can", "could", "is", "are", "do", "does", "should",
                   "will", "would"}


def _is_thanks(low, token_set):
    """A plain thank-you, not a thank-you plus a question."""
    if not (token_set & _THANKS_WORDS):
        return False
    if "?" in low:
        return False
    if token_set & _QUESTION_WORDS:
        return False
    return True


def _ielts_explicitly_missing(low):
    """True when the student says they have no IELTS (yet).

    "I do not have an ILETS score yet", "no IELTS yet", "I haven't
    taken IELTS" -- a real answer in the eligibility flow, not a new
    question. Accepts the common misspelling ILETS, and only counts
    when a negation / "yet" is there, so "what IELTS do I need?"
    is not mistaken for it.
    """
    mentions = ("ielts" in low or "ilets" in low or "english test" in low)
    if not mentions:
        return False
    return any(w in low for w in (
        "not", "n't", "no ", "no ielts", "never", "yet",
        "without", "haven't", "have not", "dont", "don't",
        "do not", "didn't", "did not"))


def _eligibility_turn(text, low, tokens, words, context):
    """One turn of the eligibility flow, or None to fall through.

    Returns a RetrievalResult when this message triggers the flow,
    provides eligibility info while the flow is active, or provides
    all three items at once. Returns None when the message is not
    about eligibility, so normal retrieval answers it instead.
    """
    trigger = _is_eligibility_trigger(low, words)
    active = context.eligibility_active
    age = _parse_age(low)
    overall = _parse_ielts_overall(low)
    bands = _parse_ielts_bands(low)
    qualification = _parse_qualification(low, tokens)
    has_all_three = (age is not None and overall is not None
                     and qualification is not None)
    if not (trigger or active or has_all_three):
        return None
    provided = (age is not None or overall is not None or bands
                or qualification is not None)
    ielts_not_yet = bool(active) and _ielts_explicitly_missing(low)
    if not trigger and not provided and not ielts_not_yet:
        # Active flow, but this message is about something else:
        # let normal retrieval answer it.
        return None
    state = context.eligibility
    if age is not None:
        state["age"] = age
    if overall is not None:
        state["ielts_overall"] = overall
    state["ielts_bands"].update(bands)
    if qualification is not None:
        state["qualification"] = qualification
    context.eligibility_active = True
    verdicts = rules.check_eligibility(
        age=state["age"], ielts_overall=state["ielts_overall"],
        ielts_bands=state["ielts_bands"],
        qualification=state["qualification"])
    facts = (_facts_for("minimum_entry_age")
             + _facts_for("undergraduate_ielts_requirement")
             + _facts_for("undergraduate_entrance_qualification"))
    return _result("eligibility_check", topic="admissions", facts=facts,
                   computed={"eligibility": verdicts,
                             "ielts_not_yet": ielts_not_yet},
                   suggestions=_suggestions_for("admissions"))


def retrieve(question, today=None, context=None):
    """Find the facts for a question. today defaults to the real date."""
    if today is None:
        today = date.today()
    if isinstance(today, str):
        today = date.fromisoformat(today)
    if context is None:
        context = ConversationContext()

    text = question.strip()
    tokens = _expand_tokens(_words(text))
    token_set = set(tokens)
    # Raw + stemmed words together: "ielts" must still match (stemming
    # would turn it into "ielt"), while "qualifications" matches
    # "qualification" through the stemmed form.
    words = token_set | {_stem(w) for w in tokens}
    topic = _detect_topic(tokens)
    colleges = _detect_colleges(text, tokens)
    semester = _detect_semester(text)
    low = text.lower()

    # Greeting and help come first -- they are not questions about facts.
    if token_set & {"hello", "hi", "hey", "kia", "morning", "afternoon"}:
        return _result("greeting", suggestions=_suggestions_for("general"))

    # Eligibility checker: "can I get in?" as a conversation. It runs
    # BEFORE the thanks/help checks and the follow-up reuse below, so a
    # credential ("I'm 17") is recorded even when the last turn was about
    # a college -- otherwise the reuse would answer it as a college
    # follow-up. It returns None for non-eligibility messages, so normal
    # retrieval (including the reuse) still handles those. A plain
    # "thanks" mid-flow returns None here, so the flow state in the
    # context survives the thank-you turn.
    elig_result = _eligibility_turn(text, low, tokens, words, context)
    if elig_result is not None:
        return elig_result

    # Thanks ("thank you for the help") comes before help: the word
    # "help" in a thank-you must not trigger the help menu. Only a
    # plain thank-you counts -- a message that also asks something
    # ("thanks, how much is Carrington?") falls through to the
    # question itself.
    if _is_thanks(low, token_set):
        return _result("thanks", suggestions=_suggestions_for("general"))

    if ("help" in token_set and not topic) or "what can you" in low \
            or "what can i ask" in low:
        return _result("help", suggestions=_suggestions_for("general"))

    # A follow-up with no topic of its own ("How much is it?",
    # "And Semester 1?") reuses the last topic / college / semester.
    content = {w for w in tokens
               if w not in _FACT_STOPWORDS and w not in _QUESTION_WORDS}
    gibberish = bool(content) and not (content & _FOLLOWUP_VOCAB)
    own_topic = topic
    if not topic and not colleges and not semester and not gibberish:
        topic = context.last_topic
        colleges = [context.last_college] if context.last_college else []
        semester = context.last_semester
    # "What about Studholme?" keeps the last intent, changes the college.
    if colleges and not any(word in low for word in
                            ("fee", "cost", "much", "total", "price",
                             "compare", "cheapest", "contact", "email",
                             "phone", "exam", "library", "borrow")):
        if context.last_intent in ("fee", "total", "contact"):
            return _answer_for_intent(context.last_intent, topic, colleges[0],
                                      semester, today)

    # Student account: email, login, portal, printing, Wi-Fi access.
    wifi_q = bool(words & {"wifi", "wi"}) or "wi-fi" in low
    if wifi_q and words & {"password", "login", "connect", "join", "access"}:
        facts = (_facts_for("wifi_network")
                 + [f for f in _facts_for("student_account_access")
                    if f["args"][0] == "uo_wifi"]
                 + _facts_for("it_support_email")
                 + _facts_for("it_support_phone"))
        return _result("wifi", topic="it_support", facts=facts,
                       suggestions=_suggestions_for("it_support"))
    if ("student email" in low or "student account" in low
            or "my account" in low or "student portal" in low
            or words & {"login", "evision", "blackboard", "brightspace",
                        "aoroa", "password", "printing", "print"}
            or ("log" in words and "in" in words)):
        facts = (_facts_for("student_account_access")
                 + _facts_for("student_portal")
                 + _facts_for("learning_platform"))
        return _result("account_access", topic="academic_information",
                       facts=facts,
                       suggestions=_suggestions_for("academic_information"))

    # Living costs and tuition.
    if "living" in words and words & {"cost", "costs", "expense",
                                       "expenses", "budget", "much"}:
        facts = (_facts_for("living_cost_minimum_nzd")
                 + _facts_for("living_cost_maximum_nzd")
                 + _facts_for("living_cost_period_weeks"))
        return _result("living_cost", topic="accommodation", facts=facts,
                       suggestions=_suggestions_for("accommodation"))
    if "tuition" in words or "tuition" in low:
        return _result("tuition", fallback=True,
                       suggestions=["How much will a year at Otago cost me?",
                                    "What is the cheapest college?",
                                    "How do I contact AskOtago?"])

    # About the university: where it is, its website.
    if (not own_topic and not colleges and (
            "where is" in low or "where's" in low or "located" in low
            or "location" in low or words & {"website"})):
        facts = (_facts_for("university_name") + _facts_for("university_city")
                 + _facts_for("university_country")
                 + _facts_for("university_campus")
                 + _facts_for("university_website"))
        return _result("about", topic="general", facts=facts,
                       suggestions=_suggestions_for("general"))

    # A named division: "tell me about commerce".
    if not own_topic and not colleges and words & set(DIVISION_NAMES):
        wanted = {DIVISION_NAMES[w] for w in words if w in DIVISION_NAMES}
        facts = [f for f in _facts_for("division_description")
                 if f["args"][0] in wanted]
        if facts:
            return _result("topic", topic="faculties", facts=facts,
                           suggestions=_suggestions_for("faculties"))

    # Date questions: "Is today in an exam period?", "When is the next exam?"
    if "exam" in low and ("today" in low or "now" in low):
        in_period = rules.in_exam_period(today)
        facts = _facts_for("exam_period")
        return _result("date_in_exam_period", topic="examinations",
                       facts=facts, computed={"in_exam_period": in_period,
                                              "today": today.isoformat()},
                       suggestions=_suggestions_for("examinations"))
    if "next exam" in low or ("next" in low and "exam" in low):
        nxt = rules.next_exam_period(today)
        facts = _facts_for("exam_period")
        return _result("next_exam", topic="examinations", facts=facts,
                       computed={"next_exam_period": nxt},
                       suggestions=_suggestions_for("examinations"))
    if "exam" in low and ("when" in low or "date" in low or "dates" in low
                           or "period" in low):
        facts = _facts_for("exam_period")
        if semester:
            facts = [f for f in facts if f["args"][0] == semester]
        return _result("exam_dates", topic="examinations", semester=semester,
                       facts=facts, suggestions=_suggestions_for("examinations"))

    # College comparisons and cheapest.
    if ("compare" in low or " vs " in low or "versus" in low) and len(colleges) >= 2:
        facts = []
        totals = {}
        for college in colleges[:2]:
            facts += _facts_for("accommodation_fee_2027")
            totals[college] = rules.accommodation_total_2027(college)
        facts = [f for f in facts
                 if f["args"][0] in colleges[:2] or f["predicate"] == "accommodation_entry_fee_2027"]
        facts += _facts_for("accommodation_entry_fee_2027")
        compare_rows = [(COLLEGES[c], rules.college_fee(c), totals[c])
                        for c in colleges[:2]]
        return _result("compare", topic="accommodation",
                       college=colleges[0], facts=facts,
                       computed={"totals": totals, "compare": compare_rows},
                       suggestions=_suggestions_for("accommodation"))
    if "cheapest" in low:
        cheapest = rules.cheapest_college_total()
        facts = _facts_for("accommodation_fee_2027")
        facts += _facts_for("accommodation_entry_fee_2027")
        totals = {c: rules.accommodation_total_2027(c)
                  for c in rules.TOTAL_COLLEGES}
        return _result("cheapest", topic="accommodation", facts=facts,
                       computed={"cheapest": cheapest, "totals": totals},
                       suggestions=_suggestions_for("accommodation"))

    # Year-cost calculator: "How much will a year at Otago cost me?"
    # Runs before the fee intent and the bare-cost clarification, so a
    # "year" question gets a breakdown instead of a single fee. The
    # fee intent still fires for a college named without "year".
    if "year" in tokens and any(word in low for word in
                                ("cost", "much", "fee", "price", "spend",
                                 "total")):
        college = colleges[0] if colleges else rules.cheapest_college_total()[0]
        cost = rules.year_cost(college)
        facts = [f for f in _facts_for("accommodation_fee_2027")
                 if f["args"][0] == college]
        facts += _facts_for("accommodation_entry_fee_2027")
        facts += (_facts_for("living_cost_minimum_nzd")
                  + _facts_for("living_cost_maximum_nzd")
                  + _facts_for("living_cost_period_weeks"))
        return _result("year_cost", topic="accommodation", college=college,
                       facts=facts, computed={"year_cost": cost},
                       suggestions=_suggestions_for("accommodation"))

    # Fees and totals for one college.
    if colleges and any(word in low for word in
                        ("fee", "cost", "much", "total", "price")):
        college = colleges[0]
        facts = [f for f in _facts_for("accommodation_fee_2027")
                 if f["args"][0] == college]
        facts += _facts_for("accommodation_entry_fee_2027")
        total = rules.accommodation_total_2027(college)
        intent = "total" if "total" in low else "fee"
        return _result(intent, topic="accommodation", college=college,
                       facts=facts, computed={"total": total,
                                              "fee": rules.college_fee(college)},
                       suggestions=_suggestions_for("accommodation"))
    # A bare cost question with no college named.
    if any(word in low for word in ("how much", "fee", "cost")) and not colleges:
        return _result("clarification", topic="accommodation",
                       suggestions=["How much is Carrington College?",
                                    "How much is Knox College?",
                                    "What is the cheapest college?"])

    # Contacts: "What is the library email?", "How do I contact IT support?"
    if any(word in low for word in ("contact", "email", "phone", "call")):
        topic = topic or context.last_topic or "general"
        return _result("contact", topic=topic,
                       facts=_contact_facts(topic),
                       suggestions=_suggestions_for(topic))

    # Library borrowing.
    if topic == "library" and any(word in low for word in
                                  ("borrow", "loan", "how many", "books")):
        facts = (_facts_for("library_loan_limit")
                 + _facts_for("library_standard_loan_weeks")
                 + _facts_for("library_short_loan_period"))
        return _result("library", topic="library", facts=facts,
                       suggestions=_suggestions_for("library"))

    # Special consideration.
    if "special consideration" in low:
        facts = (_facts_for("special_consideration_deadline_days")
                 + _facts_for("special_consideration_method"))
        return _result("topic", topic="examinations", facts=facts,
                       suggestions=_suggestions_for("examinations"))

    # Admissions sub-topics: one question, one answer -- not the whole
    # admissions topic. These run before the general topic fallback.
    if ("ielts" in words
            or ("english" in words and words
                & {"test", "score", "requirement", "language", "level"})):
        facts = _facts_for("undergraduate_ielts_requirement")
        if "valid" in low:
            facts += _facts_for("english_test_validity_years")
        return _result("ielts", topic="admissions", facts=facts,
                       suggestions=_suggestions_for("admissions"))
    # "deadline" alone is not enough: "the deadline for my assignment"
    # is not the application deadline. The word "deadline" does not
    # force the admissions topic either (see EXTRA_KEYWORDS), so a
    # bare deadline question falls back honestly instead of guessing.
    if (("deadline" in words
         or ("close" in words and "application" in words))
            and ("application" in words or "admission" in words)):
        if semester and semester.startswith("semester1"):
            # No dated deadline fact for Semester 1; its closing
            # date lives in the application window.
            facts = [f for f in
                     _facts_for("international_application_window")
                     if f["args"][0] == "semester1"]
        else:
            facts = _facts_for("international_application_deadline")
            if semester:
                # One deadline fact per semester (2026, 2027, ...):
                # answer only the semester asked about.
                facts = [f for f in facts if f["args"][0] == semester]
            if not semester:
                upcoming = [f for f in facts
                            if f["args"][1] >= today.isoformat()]
                facts = upcoming or facts
            if semester and semester.startswith("semester2"):
                facts += [f for f in
                          _facts_for("international_application_window")
                          if f["args"][0] == "semester2"]
        return _result("deadline", topic="admissions", semester=semester,
                       facts=facts,
                       suggestions=_suggestions_for("admissions"))
    if (("apply" in words or "applying" in words)
            and topic == "admissions"
            and not words & {"library", "accommodation", "exam",
                            "exams", "club", "clubs"}):
        return _result("application_method", topic="admissions",
                       facts=_facts_for("international_application_method"),
                       suggestions=_suggestions_for("admissions"))
    if "age" in words:
        return _result("entry_age", topic="admissions",
                       facts=_facts_for("minimum_entry_age"),
                       suggestions=_suggestions_for("admissions"))
    if "qualification" in words or "entrance" in words:
        return _result("qualification", topic="admissions",
                       facts=_facts_for(
                           "undergraduate_entrance_qualification"),
                       suggestions=_suggestions_for("admissions"))

    # A general question about a known topic: the facts that match
    # the question best, not the whole topic (see _rank_topic_facts).
    if topic:
        facts = _rank_topic_facts(topic, tokens)
        if topic == "examinations":
            # Periods that have finished are noise for a student today.
            upcoming = [f for f in facts
                        if f["predicate"] not in ("exam_period",
                                                  "special_exam_period")
                        or f["args"][2] >= today.isoformat()]
            facts = upcoming or facts
        if topic == "accommodation" and len(facts) > 6:
            return _result("accommodation_overview", topic=topic, facts=facts,
                           suggestions=_suggestions_for(topic))
        return _result("topic", topic=topic, facts=facts,
                       suggestions=_suggestions_for(topic))

    # Nothing matched by keywords: try meaning-based retrieval over
    # the rendered fact sentences (TF-IDF). Still nothing, or too
    # weak a match: fall back honestly, never guess.
    semantic = _semantic_search(text)
    if semantic:
        facts = [fact for _, fact in semantic]
        scores = [round(score, 3) for score, _ in semantic]
        topic = _topic_for_predicate(facts[0]["predicate"]) or "general"
        return _result("semantic", topic=topic, facts=facts,
                       computed={"scores": scores},
                       suggestions=_suggestions_for(topic))
    return _result("fallback", fallback=True)


def _answer_for_intent(intent, topic, college, semester, today):
    """Re-run a previous intent for a different college (follow-ups)."""
    if intent == "fee" or intent == "total":
        facts = [f for f in _facts_for("accommodation_fee_2027")
                 if f["args"][0] == college]
        facts += _facts_for("accommodation_entry_fee_2027")
        return _result(intent, topic="accommodation", college=college,
                       facts=facts,
                       computed={"total": rules.accommodation_total_2027(college),
                                 "fee": rules.college_fee(college)},
                       suggestions=_suggestions_for("accommodation"))
    if intent == "contact":
        return _result("contact", topic=topic or "general",
                       facts=_contact_facts(topic or "general"),
                       suggestions=_suggestions_for(topic or "general"))
    return _result("fallback", fallback=True)


def format_retrieval_answer(result, question=""):
    """Plain-language answer from the retrieved facts only."""
    intent = result["intent"]
    facts = result["facts"]
    computed = result["computed"]

    if intent == "greeting":
        return ("Hi! I'm AskOtago, the University of Otago student "
                "information chatbot. Ask me about admissions, exams, "
                "accommodation, the library, IT support, or student life.")
    if intent == "thanks":
        return "You're welcome! Ask me anything else about Otago."
    if intent == "help":
        topics = ", ".join(TOPIC_LABELS[t] for t in TOPIC_LABELS)
        return ("I can answer questions about: " + topics + ". For example, "
                "try 'How much is Carrington College?' or 'When are the "
                "Semester 2 exams?'")
    if intent == "clarification":
        names = list(COLLEGES.values())
        listed = ", ".join(names[:-1]) + " and " + names[-1]
        return (f"Which college do you mean? I have 2027 fees for "
                f"{listed}.")
    if intent == "fallback":
        topics = ", ".join(TOPIC_LABELS[t] for t in TOPIC_LABELS)
        return ("I don't have information about that in the Otago knowledge "
                f"base. I can answer questions about: {topics}. Or contact "
                + ASK_OTAGO + ".")

    if intent == "date_in_exam_period":
        today = computed["today"]
        if computed["in_exam_period"]:
            # Name only the period today falls in -- with 2026, 2027
            # and 2028 periods in the base, listing all of them is a
            # wall of dates. (ISO strings compare as dates.)
            current = [f for f in facts
                       if f["args"][1] <= today <= f["args"][2]]
            periods = "; ".join(f["text"] for f in (current or facts))
            return (f"Yes — today ({_pretty_date(today)}) is in an exam "
                    f"period. {periods}")
        nxt = rules.next_exam_period(today)
        if nxt:
            return (f"No — today ({_pretty_date(today)}) is not in an exam "
                    f"period. The next one runs from {_pretty_date(nxt[0])} "
                    f"to {_pretty_date(nxt[1])}.")
        return (f"No — today ({_pretty_date(today)}) is not in an exam "
                "period, and there is no further exam period in the "
                "knowledge base.")
    if intent == "next_exam":
        nxt = computed["next_exam_period"]
        if nxt:
            return (f"The next exam period runs from {_pretty_date(nxt[0])} "
                    f"to {_pretty_date(nxt[1])}.")
        return ("There is no further exam period in the knowledge base.")
    if intent == "exam_dates":
        if not facts:
            return "I don't have exam dates for that semester."
        return " ".join(f["text"] for f in facts)

    if intent in ("fee", "total"):
        college = result["college"]
        name = COLLEGES[college]
        total = computed.get("total")
        fee = computed.get("fee")
        if total is not None:
            return (f"The 2027 fee for {name} is NZD {fee:,}. With the "
                    f"NZD 1,050 entry fee, the total is NZD {total:,}.")
        return (f"The 2027 fee for {name} is NZD {fee:,}, but no entry fee "
                "is listed for it, so no total is defined.")
    if intent == "compare":
        rows = computed["compare"]
        parts = []
        for name, fee, total in rows:
            if total is not None:
                parts.append(f"{name}: fee NZD {fee:,}, total NZD {total:,} "
                             "with the entry fee")
            else:
                parts.append(f"{name}: fee NZD {fee:,} (no entry fee is "
                             "listed, so no total)")
        text = "; ".join(parts) + "."
        totals = [t for _, _, t in rows if t is not None]
        fees = [f for _, f, _ in rows]
        if len(totals) == 2 and totals[0] != totals[1]:
            text += f" The totals differ by NZD {abs(totals[0] - totals[1]):,}."
        elif len(totals) == 2:
            text += " Their totals are equal."
        elif len(fees) == 2 and fees[0] != fees[1]:
            text += f" The fees differ by NZD {abs(fees[0] - fees[1]):,}."
        elif len(fees) == 2:
            text += " The fees are the same."
        return text
    if intent == "accommodation_overview":
        fees = [f["args"][1] for f in facts
                if f["predicate"] == "accommodation_fee_2027"]
        contact = [f["text"] for f in facts
                   if f["predicate"] in ("accommodation_contact",
                                         "accommodation_phone")]
        return (f"I have 2027 fees for {len(fees)} colleges, from NZD "
                f"{min(fees):,} to NZD {max(fees):,}. Four of them also "
                f"charge a NZD 1,050 entry fee. Ask me about one college, "
                f"to compare two, or for the cheapest. "
                + " ".join(contact))
    if intent == "account_access":
        services = [ACCOUNT_SERVICES.get(f["args"][0], f["args"][0])
                    for f in facts if f["predicate"] == "student_account_access"]
        text = ""
        if services:
            text = ("Your student account gives you access to "
                    + ", ".join(services[:-1]) + " and " + services[-1] + ". ")
        text += " ".join(f["text"] for f in facts
                         if f["predicate"] != "student_account_access")
        return text.strip()
    if intent == "wifi":
        network = next((f["args"][0] for f in facts
                        if f["predicate"] == "wifi_network"), "uo_wifi")
        email, phone = rules.it_support_contact()
        return (f"The campus Wi-Fi network is {network}, and your student "
                "account gives you access to it. I don't have password or "
                f"login troubleshooting details — the IT Service Desk can "
                f"help: {email}, {phone}.")
    if intent == "living_cost":
        lo, hi = rules.student_living_cost()[:2]
        weeks = next((f["args"][0] for f in facts
                      if f["predicate"] == "living_cost_period_weeks"), 40)
        return (f"Estimated living costs are NZD {lo:,}-{hi:,} over {weeks} "
                "weeks. That is separate from the college fee; ask \"How "
                "much will a year at Otago cost me?\" for both together.")
    if intent == "tuition":
        return ("Tuition fees aren't in my knowledge base, so I can't give "
                "you a figure. I can tell you accommodation and living "
                "costs, and AskOtago can confirm tuition: " + ASK_OTAGO + ".")
    if intent == "about":
        return ("The University of Otago is in Dunedin, New Zealand, and "
                "its main campus is in Dunedin. Website: "
                + next((f["args"][0] for f in facts
                        if f["predicate"] == "university_website"),
                       "https://www.otago.ac.nz") + ".")
    if intent == "cheapest":
        totals = computed["totals"]
        cheapest_value = computed["cheapest"][1]
        cheapest_names = [COLLEGES[c] for c, t in totals.items()
                          if t == cheapest_value]
        return (f"The cheapest total is NZD {cheapest_value:,} — "
                + ", ".join(cheapest_names) + ".")

    if intent == "year_cost":
        cost = computed["year_cost"]
        name = COLLEGES[cost["college"]]
        living = (f"living costs NZD {cost['living_min']:,}-"
                  f"{cost['living_max']:,} for {cost['living_weeks']} weeks")
        note = (" That covers accommodation and living costs only — "
                "tuition is not in the knowledge base.")
        if cost["total"] is not None:
            return (f"A year at {name} costs about NZD "
                    f"{cost['grand_min']:,}-{cost['grand_max']:,}: college "
                    f"total NZD {cost['total']:,} (fee NZD {cost['fee']:,} "
                    f"+ entry fee NZD {cost['entry_fee']:,}) plus {living}."
                    + note)
        return (f"A year at {name} costs about NZD "
                f"{cost['grand_min']:,}-{cost['grand_max']:,}: college fee "
                f"NZD {cost['fee']:,} (no entry fee is listed for it, so "
                f"no college total) plus {living}." + note)

    if intent == "contact":
        if not facts:
            return "I don't have a contact for that. " + ASK_OTAGO + "."
        return " ".join(f["text"] for f in facts)

    if intent == "library":
        items, weeks = rules.library_borrowing_policy()
        text = (f"You can borrow up to {items} items, and the standard "
                f"loan period is {weeks} weeks.")
        # Honest gap: short-loan periods exist but have no loan type.
        text += (" The knowledge base also lists short-loan periods of 7, 3 "
                 "and 2 days, but it does not say which loan type each one "
                 "belongs to, so I can't match them for you.")
        return text

    if intent == "eligibility_check":
        elig = computed["eligibility"]
        provided = [key for key in ("age", "ielts", "qualification")
                    if elig[key]["status"] != "missing"]
        if not provided and not computed.get("ielts_not_yet"):
            return ("Yes, I can check that for you. I need three things: "
                    "your age, your IELTS scores (overall and each band), "
                    "and your highest qualification. For example, tell me: "
                    "'I'm 17, IELTS 6.5 overall with 6.0 in writing, and "
                    "I finished high school.'")
        parts = [elig[key]["verdict"] for key in provided]
        prefix = ""
        if computed.get("ielts_not_yet"):
            prefix = "No problem \u2014 you can take the IELTS test later. "
        if elig["complete"]:
            failed = [key for key in provided
                      if elig[key]["status"] == "fail"]
            if failed:
                req = elig["required"]
                bits = []
                if "age" in failed:
                    bits.append(f"the minimum age of {req['min_age']}")
                if "ielts" in failed:
                    bits.append(f"IELTS {req['ielts_overall']} overall "
                                f"with no band below {req['ielts_band']}")
                summary = ("In summary: you do not yet meet "
                           + " and ".join(bits) + ".")
            else:
                summary = ("In summary: you meet the age and English "
                           "requirements I can check. Your qualification "
                           "still needs confirming with AskOtago "
                           "(university@otago.ac.nz).")
            return " ".join(parts) + " " + summary
        missing = [key for key in ("age", "ielts", "qualification")
                   if elig[key]["status"] == "missing"]
        labels = {"age": "your age",
                  "ielts": "your IELTS scores (overall and each band)",
                  "qualification": "your highest qualification"}
        if len(missing) == 1:
            ask = f"I still need {labels[missing[0]]}."
        else:
            ask = ("I still need "
                   + ", ".join(labels[m] for m in missing[:-1])
                   + f" and {labels[missing[-1]]}.")
        return prefix + " ".join(parts) + " " + ask if parts else prefix + ask

    # General topic answer: the retrieved facts, in plain language.
    if facts:
        # A list of divisions reads better as one sentence, and the
        # club count repeats what the club description already says.
        divisions = [f for f in facts if f["predicate"] == "division"]
        if len(divisions) > 1:
            names = [f["args"][0].replace("_", " ").title()
                     for f in divisions]
            sentence = ("Otago's divisions are " + ", ".join(names[:-1])
                        + " and " + names[-1] + ".")
            rest = [f for f in facts if f["predicate"] != "division"]
            return " ".join([sentence] + [f["text"] for f in rest])
        if any(f["predicate"] == "student_clubs_description" for f in facts):
            facts = [f for f in facts if f["predicate"] != "student_clubs_count"]
        lines = []
        seen = set()
        for fact in facts:
            if fact["text"] not in seen:
                seen.add(fact["text"])
                lines.append(fact["text"])
        return " ".join(lines)
    return ("I don't have information about that in the Otago knowledge "
            "base. " + ASK_OTAGO + ".")


def answer_retrieval_only(question, today=None, context=None):
    """Full retrieval-only answer: (answer text, result)."""
    # Fix near-miss spellings first ("librery", "carington").
    question = _fix_typos(question)
    result = retrieve(question, today=today, context=context)
    if context is not None:
        context.update(result)
    return format_retrieval_answer(result, question), result

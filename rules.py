"""
Python replacements for the Prolog rules in university.pl.

Prepared 2026-11-07. The facts live in otago.db.
Each function below does what one Prolog rule did, but as a plain
Python function over the SQLite database instead of a Prolog query.
No new facts are invented here: every answer comes from otago.db,
which is a copy of university.pl.

The two rules that did real work (not just lookups):
  * accommodation_total_2027 — fee + entry fee, only for the four
    colleges listed in the rule (Aquinas has a fee but no total,
    exactly as in Prolog).
  * in_exam_period — not a rule in university.pl, but the old bot
    answered "Is today in an exam period?" by comparing today with
    the exam_period facts. That date comparison now lives here.

Run it with:  python rules.py
It self-tests the answers the old bot was tested on.
"""

import json
import sqlite3
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "otago.db"

# Colleges the Prolog rule allowed a total for (member/2 list).
TOTAL_COLLEGES = ["carrington", "studholme", "arana", "castle_192"]


def _db():
    return sqlite3.connect(DB_PATH)


def facts(predicate):
    """All facts for one predicate, as plain Python values."""
    with _db() as db:
        rows = db.execute(
            "SELECT args_json FROM facts WHERE predicate = ?", (predicate,)
        ).fetchall()
    return [json.loads(r[0]) for r in rows]


def supported_topic(topic):
    return [topic] in facts("information_topic")


def topic_in_category(topic, category):
    return [topic, category] in facts("topic_category")


def academic_topic(topic):
    return topic_in_category(topic, "academic_services")


def student_service_topic(topic):
    return topic_in_category(topic, "student_services")


def supported_categories():
    return sorted({args[1] for args in facts("topic_category")})


def semester_exam_dates(semester):
    for args in facts("exam_period"):
        if args[0] == semester:
            return args[1], args[2]
    return None


def semester_special_exam_dates(semester):
    for args in facts("special_exam_period"):
        if args[0] == semester:
            return args[1], args[2]
    return None


def special_consideration_deadline_days():
    rows = facts("special_consideration_deadline_days")
    return rows[0][0] if rows else None


def college_fee(college):
    for args in facts("accommodation_fee_2027"):
        if args[0] == college:
            return args[1]
    return None


def accommodation_total_2027(college):
    """Fee + entry fee, or None (Aquinas: fee known, total not defined)."""
    if college not in TOTAL_COLLEGES:
        return None
    fee = college_fee(college)
    entry = facts("accommodation_entry_fee_2027")
    if fee is None or not entry:
        return None
    return fee + entry[0][0]


def cheapest_college_total():
    totals = {c: accommodation_total_2027(c) for c in TOTAL_COLLEGES}
    totals = {c: t for c, t in totals.items() if t is not None}
    return min(totals.items(), key=lambda item: item[1])


def year_cost(college):
    """What one year at a college costs: accommodation + living.

    Returns the pieces, never a single unexplained number:
    fee, entry fee (only when the college has a defined total),
    college total (or None), living-cost range and weeks, and the
    grand-total range. Tuition is NOT in the knowledge base and is
    never included -- this is accommodation + living costs only.
    """
    fee = college_fee(college)
    total = accommodation_total_2027(college)
    entry_rows = facts("accommodation_entry_fee_2027")
    entry = entry_rows[0][0] if entry_rows and total is not None else None
    living_min, living_max, weeks = student_living_cost()
    if fee is None:
        grand_min = grand_max = None
    elif total is not None:
        grand_min = total + living_min
        grand_max = total + living_max
    else:
        grand_min = fee + living_min
        grand_max = fee + living_max
    return {"college": college, "fee": fee, "entry_fee": entry,
            "total": total, "living_min": living_min,
            "living_max": living_max, "living_weeks": weeks,
            "grand_min": grand_min, "grand_max": grand_max}


def admission_criteria():
    """(minimum age, IELTS overall, IELTS minimum band) from the DB."""
    age_rows = facts("minimum_entry_age")
    ielts_rows = facts("undergraduate_ielts_requirement")
    min_age = age_rows[0][0] if age_rows else None
    overall = ielts_rows[0][0] if ielts_rows else None
    band = ielts_rows[0][1] if ielts_rows else None
    return min_age, overall, band


_BAND_NAMES = ("writing", "reading", "listening", "speaking")


def check_eligibility(age=None, ielts_overall=None, ielts_bands=None,
                      qualification=None):
    """Per-item verdicts against the admission criteria in the DB.

    Thresholds are read from the facts (minimum_entry_age,
    undergraduate_ielts_requirement) -- never hardcoded here.
    Returns {"age", "ielts", "qualification", "required", "complete"}.
    Each item has "status" and a plain-language "verdict". Age and
    IELTS are numbers, so those verdicts are exact. Qualification
    is always "check": the KB only has the generic rule, so a
    definite yes would be dishonest -- only AskOtago can confirm
    a particular qualification. "complete" means all three items
    were provided (bands do not gate it: a verdict can be given
    with only some bands, and the verdict says which are unchecked).
    """
    min_age, req_overall, req_band = admission_criteria()
    ielts_bands = dict(ielts_bands or {})

    if age is None:
        age_item = {"status": "missing",
                    "verdict": (f"I still need your age — you must be at "
                                f"least {min_age} by the first day of "
                                "classes.")}
    elif age >= min_age:
        age_item = {"status": "pass",
                    "verdict": (f"Age {age}: you meet the minimum entry "
                                f"age of {min_age}.")}
    else:
        age_item = {"status": "fail",
                    "verdict": (f"Age {age}: you do not meet the minimum "
                                f"entry age of {min_age}.")}

    if ielts_overall is None and not ielts_bands:
        ielts_item = {"status": "missing",
                      "verdict": (f"I still need your IELTS scores — "
                                  f"undergraduate entry needs {req_overall} "
                                  f"overall, with no band below {req_band}.")}
    else:
        parts = []
        failed = False
        if ielts_overall is None:
            parts.append("I still need your overall score.")
        elif ielts_overall >= req_overall:
            parts.append(f"IELTS overall {ielts_overall}: meets the "
                         f"{req_overall} requirement.")
        else:
            failed = True
            parts.append(f"IELTS overall {ielts_overall}: below the "
                         f"required {req_overall} overall.")
        for band in _BAND_NAMES:
            if band in ielts_bands:
                score = ielts_bands[band]
                if score >= req_band:
                    parts.append(f"{band.title()} {score}: meets the "
                                 f"minimum band of {req_band}.")
                else:
                    failed = True
                    parts.append(f"{band.title()} {score}: below the "
                                 f"minimum band of {req_band}.")
        missing_bands = [b for b in _BAND_NAMES if b not in ielts_bands]
        if ielts_overall is not None and not failed and missing_bands:
            parts.append("I haven't checked your "
                         + ", ".join(missing_bands)
                         + " yet — tell me those scores if you want them "
                           "checked too.")
        if failed:
            status = "fail"
        elif ielts_overall is None or missing_bands:
            status = "partial"
        else:
            status = "pass"
        ielts_item = {"status": status, "verdict": " ".join(parts)}

    if qualification is None:
        qual_item = {"status": "missing",
                     "verdict": ("I still need your highest qualification "
                                 "— entry needs a recognised New Zealand "
                                 "University Entrance qualification or an "
                                 "equivalent international qualification.")}
    else:
        qual_item = {"status": "check",
                     "verdict": (f"Qualification ({qualification}): the "
                                 "knowledge base only says entry needs a "
                                 "recognised New Zealand University Entrance "
                                 "qualification or an equivalent "
                                 "international qualification, so I can't "
                                 "give a definite yes — AskOtago can confirm "
                                 "whether your qualification counts "
                                 "(university@otago.ac.nz).")}

    complete = (age is not None and ielts_overall is not None
                and qualification is not None)
    return {"age": age_item, "ielts": ielts_item,
            "qualification": qual_item,
            "required": {"min_age": min_age,
                         "ielts_overall": req_overall,
                         "ielts_band": req_band},
            "complete": complete}


def library_borrowing_policy():
    items = facts("library_loan_limit")[0][0]
    weeks = facts("library_standard_loan_weeks")[0][0]
    return items, weeks


def library_contact_details():
    email = facts("library_email")[0][0]
    phone = facts("library_phone")[0][0]
    return email, phone


def it_support_contact():
    return facts("it_support_email")[0][0], facts("it_support_phone")[0][0]


def accommodation_contact_details():
    return (facts("accommodation_contact")[0][0],
            facts("accommodation_phone")[0][0])


def general_support_contact():
    return (facts("ask_otago_phone_nz")[0][0],
            facts("ask_otago_phone_international")[0][0],
            facts("ask_otago_email")[0][0])


def student_club_information():
    return (facts("student_clubs_count")[0][0],
            facts("student_clubs_description")[0][0])


def campus_transport_information():
    return (facts("university_shuttle")[0][0],
            facts("campus_parking_spaces")[0][0],
            facts("student_bus_discount")[0][0])


def student_living_cost():
    return (facts("living_cost_minimum_nzd")[0][0],
            facts("living_cost_maximum_nzd")[0][0],
            facts("living_cost_period_weeks")[0][0])


def contact_for_topic(topic):
    for args in facts("support_contact"):
        if args[0] == topic:
            return args[1]
    return None


def division_information(division):
    for args in facts("division_description"):
        if args[0] == division:
            return division, args[1]
    return None


def in_exam_period(on_date):
    """True when the date falls inside any exam_period fact."""
    if isinstance(on_date, str):
        on_date = date.fromisoformat(on_date)
    for _, start, end in facts("exam_period"):
        if date.fromisoformat(start) <= on_date <= date.fromisoformat(end):
            return True
    return False


def next_exam_period(from_date):
    """First exam period starting on or after the date, or None."""
    if isinstance(from_date, str):
        from_date = date.fromisoformat(from_date)
    upcoming = [(s, e) for _, s, e in facts("exam_period")
                if date.fromisoformat(e) >= from_date]
    return min(upcoming) if upcoming else None


def next_exam_period_named(from_date):
    """(semester, start, end) of the next exam period, or None."""
    if isinstance(from_date, str):
        from_date = date.fromisoformat(from_date)
    upcoming = [(sem, s, e) for sem, s, e in facts("exam_period")
                if date.fromisoformat(e) >= from_date]
    return min(upcoming, key=lambda item: item[1]) if upcoming else None


def next_application_deadline(from_date):
    """(semester, date) of the next international deadline, or None."""
    if isinstance(from_date, str):
        from_date = date.fromisoformat(from_date)
    upcoming = [(sem, d)
                for sem, d in facts("international_application_deadline")
                if date.fromisoformat(d) >= from_date]
    return min(upcoming, key=lambda item: item[1]) if upcoming else None


if __name__ == "__main__":
    # Self-test: the same answers the old Prolog bot was tested on.
    assert in_exam_period("2026-11-07") is True   # today, last day of Sem 2 exams
    assert in_exam_period("2026-11-08") is False  # tomorrow it flips to no
    assert semester_exam_dates("semester2_2026") == ("2026-10-19", "2026-11-07")
    assert accommodation_total_2027("carrington") == 22651 + 1050
    assert accommodation_total_2027("aquinas") is None
    assert cheapest_college_total()[1] == 23701  # 22651 + 1050, three-way tie
    assert library_borrowing_policy() == (100, 12)
    # Year cost: Carrington total 23701 + living 22000-27000
    # (Otago living-costs page, verified 2026-11-19).
    cost = year_cost("carrington")
    assert cost["fee"] == 22651 and cost["entry_fee"] == 1050
    assert cost["total"] == 23701
    assert (cost["grand_min"], cost["grand_max"]) == (45701, 50701)
    assert cost["living_weeks"] == 40
    # Knox has a fee but no total: grand total is fee + living only.
    cost = year_cost("knox")
    assert cost["fee"] == 24800 and cost["total"] is None
    assert cost["entry_fee"] is None
    assert (cost["grand_min"], cost["grand_max"]) == (46800, 51800)
    # Next exam period / deadline, named.
    assert next_exam_period_named("2026-11-07") == (
        "semester2_2026", "2026-10-19", "2026-11-07")
    assert next_exam_period_named("2026-11-08") == (
        "semester1_2027", "2027-06-09", "2027-06-23")
    assert next_application_deadline("2026-11-07") == (
        "semester2_2027", "2027-04-30")
    assert next_application_deadline("2028-01-01") is None
    # Eligibility checker: thresholds read from the DB facts.
    verdicts = check_eligibility(age=17)
    assert verdicts["age"]["status"] == "pass"
    assert verdicts["complete"] is False
    assert verdicts["ielts"]["status"] == "missing"
    assert check_eligibility(age=15)["age"]["status"] == "fail"
    verdicts = check_eligibility(
        ielts_overall=6.5,
        ielts_bands={"writing": 6.0, "reading": 6.0,
                     "listening": 6.0, "speaking": 6.0})
    assert verdicts["ielts"]["status"] == "pass"
    assert check_eligibility(ielts_overall=6.0,
                             ielts_bands={"writing": 5.0}
                             )["ielts"]["status"] == "fail"
    assert check_eligibility(ielts_overall=5.5)["ielts"]["status"] == "fail"
    assert check_eligibility(ielts_overall=6.5,
                             ielts_bands={"writing": 6.0}
                             )["ielts"]["status"] == "partial"
    assert check_eligibility(
        qualification="high school")["qualification"]["status"] == "check"
    assert check_eligibility(age=17, ielts_overall=6.5,
                             qualification="high school")["complete"] is True
    assert check_eligibility()["required"] == {
        "min_age": 16, "ielts_overall": 6.0, "ielts_band": 5.5}
    assert contact_for_topic("library") == "library"
    assert supported_topic("accommodation") is True
    assert academic_topic("library") is True
    assert student_service_topic("accommodation") is True
    assert "student_services" in supported_categories()
    print("All rules.py self-tests passed.")
    print("Today 2026-11-07 in exam period:", in_exam_period("2026-11-07"))
    print("Carrington total 2027: NZD", accommodation_total_2027("carrington"))
    print("Cheapest total:", cheapest_college_total())

"""Tests for retrieval.py (and the Gemini client setup).

Run with:  python test_retrieval.py
No extra packages needed. Each check prints PASS or FAIL, and the
script exits non-zero if any check fails. The test_ functions are
also pytest-compatible.
"""

import io
import json
import re
import urllib.error
from datetime import date
from unittest import mock

import gemini_client
import retrieval
import rules
from retrieval import ConversationContext, retrieve


def test_fee_question_retrieves_fee_fact():
    result = retrieve("How much is Carrington College?")
    assert result["intent"] in ("fee", "total")
    assert result["college"] == "carrington"
    fees = [f for f in result["facts"]
            if f["predicate"] == "accommodation_fee_2027"]
    assert fees and fees[0]["args"] == ["carrington", 22651]
    assert result["computed"]["total"] == 22651 + 1050  # NZD 23,701


def test_total_question_for_aquinas_has_no_total():
    # Honest gap: Aquinas has a fee but no entry fee, so no total.
    result = retrieve("What is the total cost of Aquinas College?")
    assert result["computed"]["total"] is None
    answer, _ = retrieval.answer_retrieval_only(
        "What is the total cost of Aquinas College?")
    assert "no total is defined" in answer


def test_exam_date_question_retrieves_exam_period():
    result = retrieve("When are the Semester 2 exams?")
    assert result["intent"] == "exam_dates"
    periods = [f for f in result["facts"]
               if f["predicate"] == "exam_period"]
    assert periods
    assert periods[0]["args"] == ["semester2_2026", "2026-10-19", "2026-11-07"]


def test_date_question_with_today():
    # Fixed dates pin the logic; the live check uses the real today.
    assert rules.in_exam_period("2026-11-07") is True   # last exam day
    assert rules.in_exam_period("2026-11-08") is False  # the day after
    answer, result = retrieval.answer_retrieval_only(
        "Is today in an exam period?", today=date(2026, 11, 7))
    assert result["intent"] == "date_in_exam_period"
    assert result["computed"]["in_exam_period"] is True
    assert answer.startswith("Yes")
    answer, result = retrieval.answer_retrieval_only(
        "Is today in an exam period?", today=date(2026, 11, 8))
    assert result["computed"]["in_exam_period"] is False
    assert answer.startswith("No")
    # And the real today works through the same code path.
    answer, result = retrieval.answer_retrieval_only(
        "Is today in an exam period?")
    assert result["intent"] == "date_in_exam_period"


def test_next_exam_question():
    answer, result = retrieval.answer_retrieval_only(
        "When is the next exam period?", today=date(2026, 11, 7))
    assert result["intent"] == "next_exam"
    assert "19 October 2026" in answer or "2026-10-19" in answer


def test_unsupported_question_falls_back():
    result = retrieve("What is the weather in Dunedin?")
    assert result["fallback"] is True
    assert result["facts"] == []
    answer, _ = retrieval.answer_retrieval_only(
        "What is the weather in Dunedin?")
    assert "don't have information" in answer
    assert "AskOtago" in answer  # fallback points at the real contact


def test_compare_two_colleges():
    result = retrieve("Compare Carrington and Studholme.")
    assert result["intent"] == "compare"
    totals = result["computed"]["totals"]
    assert totals["carrington"] == 23701
    assert totals["studholme"] == 23701
    answer, _ = retrieval.answer_retrieval_only(
        "Compare Carrington and Studholme.")
    assert "equal" in answer


def test_cheapest_college():
    result = retrieve("What is the cheapest college?")
    assert result["intent"] == "cheapest"
    assert result["computed"]["cheapest"][1] == 23701


def test_library_borrowing():
    result = retrieve("How many books can I borrow?")
    assert result["intent"] == "library"
    assert any(f["predicate"] == "library_loan_limit"
               for f in result["facts"])
    answer, _ = retrieval.answer_retrieval_only(
        "How many books can I borrow?")
    assert "100 items" in answer and "12 weeks" in answer


def test_contact_question():
    result = retrieve("What is the library email?")
    assert result["intent"] == "contact"
    assert any("ask.library@otago.ac.nz" in f["text"]
               for f in result["facts"])


def test_follow_up_uses_context():
    context = ConversationContext()
    retrieval.answer_retrieval_only("How much is Carrington College?",
                                    context=context)
    # "How much is it?" has no college named: the context supplies it.
    answer, result = retrieval.answer_retrieval_only("How much is it?",
                                                     context=context)
    assert result["college"] == "carrington"
    assert "23,701" in answer


def test_greeting_and_help():
    answer, result = retrieval.answer_retrieval_only("Hello")
    assert result["intent"] == "greeting"
    assert result["suggestions"], "greeting should offer follow-ups"
    answer, result = retrieval.answer_retrieval_only("What can you do?")
    assert result["intent"] == "help"
    assert "Admissions" in answer


def test_thanks_intent():
    """'thank you for the help' is a thank-you, not the help menu."""
    answer, result = retrieval.answer_retrieval_only(
        "thank you for the help")
    assert result["intent"] == "thanks"
    assert "You're welcome" in answer
    answer, result = retrieval.answer_retrieval_only("thanks")
    assert result["intent"] == "thanks"
    # And the help menu still works when actually asked for.
    answer, result = retrieval.answer_retrieval_only("What can you do?")
    assert result["intent"] == "help"


def test_thanks_plus_question_falls_through():
    """'thanks, how much is Carrington?' answers the question."""
    answer, result = retrieval.answer_retrieval_only(
        "thanks, how much is Carrington College?")
    assert result["intent"] in ("fee", "total")
    assert result["college"] == "carrington"


def test_thanks_keeps_eligibility_state():
    """A 'thanks' mid-flow does not wipe the eligibility state."""
    context = ConversationContext()
    retrieval.answer_retrieval_only(
        "can you check if I can get in?", context=context)
    answer, result = retrieval.answer_retrieval_only(
        "thanks", context=context)
    assert result["intent"] == "thanks"
    # The flow continues afterwards, with nothing lost.
    answer, result = retrieval.answer_retrieval_only(
        "I'm 17", context=context)
    assert result["intent"] == "eligibility_check"
    assert context.eligibility["age"] == 17


def test_system_prompt_explains_no_live_browsing():
    """The prompt must say the bot does not browse the live web."""
    assert "do NOT browse the live web" in gemini_client.SYSTEM_PROMPT
    assert "refreshed from" in gemini_client.SYSTEM_PROMPT
    assert "AskOtago" in gemini_client.SYSTEM_PROMPT


def test_gemini_client_without_key_is_unavailable():
    client = gemini_client.GeminiClient(api_key=None)
    assert gemini_client.get_api_key() is None  # no key set in this env
    assert client.available is False
    assert client.answer("How much is Carrington?", []) is None
    assert client.last_status == "no_key"


def test_suggestions_are_answerable():
    # Every suggested question must itself get a real answer.
    context = ConversationContext()
    for suggestion in retrieval.SUGGESTIONS["general"]:
        answer, result = retrieval.answer_retrieval_only(
            suggestion, context=context)
        assert result["fallback"] is False, suggestion
        assert answer, suggestion


def test_ielts_question_returns_only_ielts_fact():
    result = retrieve("What IELTS score do I need?")
    assert result["intent"] == "ielts"
    predicates = [f["predicate"] for f in result["facts"]]
    assert "undergraduate_ielts_requirement" in predicates
    assert "international_application_deadline" not in predicates
    assert "international_application_method" not in predicates
    assert "international_application_window" not in predicates
    assert "minimum_entry_age" not in predicates
    answer, _ = retrieval.answer_retrieval_only("What IELTS score do I need?")
    assert "IELTS 6.0" in answer
    assert "30 April" not in answer
    assert "evision" not in answer


def test_deadline_question_returns_deadline_facts():
    # Fixed date: past deadlines are hidden, so the test must not
    # depend on the day it runs.
    jan = date(2026, 1, 15)
    result = retrieve("When is the application deadline?", today=jan)
    assert result["intent"] == "deadline"
    predicates = [f["predicate"] for f in result["facts"]]
    assert "international_application_deadline" in predicates
    assert "undergraduate_ielts_requirement" not in predicates
    assert "international_application_method" not in predicates
    answer, _ = retrieval.answer_retrieval_only(
        "When is the application deadline?", today=jan)
    assert "30 April 2026" in answer
    assert "IELTS" not in answer


def test_how_do_i_apply_returns_method_fact():
    result = retrieve("How do I apply?")
    assert result["intent"] == "application_method"
    assert [f["predicate"] for f in result["facts"]] == [
        "international_application_method"]
    answer, _ = retrieval.answer_retrieval_only("How do I apply?")
    assert "apply through evision" in answer
    assert "IELTS" not in answer
    assert "deadline" not in answer
    # Hiba's actual first question: same answer, no dump.
    answer, result = retrieval.answer_retrieval_only(
        "How can I apply to Otago?")
    assert result["intent"] == "application_method"
    assert "apply through evision" in answer
    assert "IELTS" not in answer


def test_typo_missing_space_still_matches():
    """'how do iapply?' must answer like 'how do i apply?'."""
    answer, result = retrieval.answer_retrieval_only("how do iapply?")
    assert result["intent"] == "application_method"
    assert "apply through evision" in answer
    assert "IELTS" not in answer


def test_new_college_fee_has_no_total():
    """A 2027 refresh college (Knox) has a fee but no total."""
    answer, result = retrieval.answer_retrieval_only(
        "How much is Knox College?")
    assert result["intent"] == "fee"
    assert result["college"] == "knox"
    assert result["computed"]["fee"] == 24800
    assert result["computed"]["total"] is None
    assert "24,800" in answer
    assert "no total" in answer


def test_university_college_name_detected():
    """'University College' maps to UniCol, not to a fallback."""
    answer, result = retrieval.answer_retrieval_only(
        "How much is University College?")
    assert result["intent"] == "fee"
    assert result["college"] == "unicol"
    assert result["computed"]["fee"] == 22651


def test_clarification_lists_new_colleges():
    """The 'which college?' prompt names the refresh colleges too."""
    answer, _ = retrieval.answer_retrieval_only("How much does it cost?")
    assert "Knox" in answer
    assert "Selwyn" in answer


def test_semester_year_detected():
    """'Semester 1 2027 exams' must use the 2027 dates, not 2026."""
    answer, result = retrieval.answer_retrieval_only(
        "When are the Semester 1 2027 exams?")
    assert result["intent"] == "exam_dates"
    assert result["semester"] == "semester1_2027"
    assert "9 June 2027" in answer
    assert "2026" not in answer


def test_deadline_for_semester2_2027():
    """The S2 2027 deadline is 30 April 2027, not the 2026 one."""
    answer, result = retrieval.answer_retrieval_only(
        "When is the application deadline for Semester 2 2027?")
    assert result["intent"] == "deadline"
    assert "30 April 2027" in answer
    assert "30 April 2026" not in answer


def test_date_question_lists_only_current_period():
    """'Is today in an exam period?' names only the period today is in."""
    answer, _ = retrieval.answer_retrieval_only(
        "Is today in an exam period?", today=date(2026, 11, 7))
    assert "Semester 2 2026" in answer
    assert "2027" not in answer
    assert "2028" not in answer


def test_help_with_computer_goes_to_it_support():
    """'How do I get help with my computer?' is an IT question, not 'help'."""
    answer, result = retrieval.answer_retrieval_only(
        "How do I get help with my computer?")
    assert result["intent"] != "help"
    assert result["topic"] == "it_support"
    assert "its.servicedesk@otago.ac.nz" in answer


def test_car_question_reaches_transport():
    """'Can I bring my car to campus?' answers with the parking fact."""
    answer, result = retrieval.answer_retrieval_only(
        "Can I bring my car to campus?")
    assert result["topic"] == "transportation"
    assert "parking spaces" in answer


def test_no_answer_contains_raw_prolog():
    # "predicate(args)." must never appear in answer text -- not even
    # the admissions contact pointer that leaked on 2026-11-07.
    pattern = re.compile(r"[a-z_][a-z0-9_]*\([^)]*\)\.")
    questions = ["How can I apply to Otago?",
                 "What IELTS score do I need?",
                 "When is the application deadline?",
                 "How do I apply?",
                 "Tell me about admissions",
                 "How do I contact AskOtago?",
                 "What is the library email?",
                 "How much is Carrington College?",
                 "When are the Semester 2 exams?",
                 "Is today in an exam period?",
                 "What divisions does Otago have?",
                 "What is the Wi-Fi network?",
                 "What is the minimum entry age?",
                 "What qualifications do I need?"]
    for question in questions:
        answer, _ = retrieval.answer_retrieval_only(question)
        assert not pattern.search(answer), question
        assert "international_admissions_contact" not in answer, question
    # The raw fact must not appear in the answer text itself.
    result = retrieve("Tell me about admissions")
    assert any(f["raw"].startswith("international_admissions_contact(")
               for f in result["facts"])
    # ...but the answer itself must give the real contact, not the pointer.
    answer, _ = retrieval.answer_retrieval_only("Tell me about admissions")
    assert "university@otago.ac.nz" in answer
    # And a general question still gets the whole topic, not one fact.
    assert len(result["facts"]) > 1


def _http_error(code, reason, message):
    """A fake Gemini HTTP error with a JSON body, for the client test."""
    body = json.dumps({"error": {"message": message}}).encode("utf-8")
    return urllib.error.HTTPError("https://example.invalid", code, reason,
                                  {}, io.BytesIO(body))


def test_gemini_error_records_status_and_message():
    client = gemini_client.GeminiClient(api_key="fake-key-for-test")
    # 401: bad or expired key.
    with mock.patch("urllib.request.urlopen",
                    side_effect=_http_error(
                        401, "Unauthorized",
                        "API key not valid. Please pass a valid API key.")):
        assert client.answer("How much is Carrington?", []) is None
    assert client.last_status == "error"
    assert client.last_error is not None
    assert "401" in client.last_error
    assert "API key not valid" in client.last_error
    assert "fake-key-for-test" not in client.last_error
    # 404: model not found.
    with mock.patch("urllib.request.urlopen",
                    side_effect=_http_error(
                        404, "Not Found",
                        "models/gemini-2.5-flash is not found for API "
                        "version v1beta.")):
        assert client.answer("How much is Carrington?", []) is None
    assert "404" in (client.last_error or "")
    assert "not found" in (client.last_error or "").lower()
    # Network failure: generic message, no URL and no key in it.
    with mock.patch("urllib.request.urlopen",
                    side_effect=urllib.error.URLError("boom")):
        assert client.answer("How much is Carrington?", []) is None
    assert client.last_status == "error"
    assert client.last_error is not None
    assert "fake-key-for-test" not in client.last_error
    assert "Network error" in client.last_error


# --- Evaluation set: questions a professor might ask in her own ----
# words. Each expected outcome was checked against the real otago.db
# before it was written down -- nothing here is guessed. These are
# the tests hiba quotes in the project report.
# ---------------------------------------------------------------------

def test_eval_cheapest_place_to_stay():
    answer, result = retrieval.answer_retrieval_only(
        "what's the cheapest place to stay?")
    assert result["intent"] == "cheapest"
    assert result["computed"]["cheapest"][1] == 23701
    assert "23,701" in answer


def test_eval_year_cost_no_college():
    answer, result = retrieval.answer_retrieval_only(
        "how much will a year at Otago cost me?")
    assert result["intent"] == "year_cost"
    assert result["college"] == "carrington"  # cheapest total, named
    cost = result["computed"]["year_cost"]
    assert (cost["grand_min"], cost["grand_max"]) == (45701, 50701)
    assert "45,701-50,701" in answer
    assert "tuition" in answer  # the answer says tuition is not covered


def test_eval_year_cost_named_college_no_total():
    answer, result = retrieval.answer_retrieval_only(
        "how much will a year at Knox College cost?")
    assert result["intent"] == "year_cost"
    assert result["college"] == "knox"
    cost = result["computed"]["year_cost"]
    assert cost["fee"] == 24800 and cost["total"] is None
    assert (cost["grand_min"], cost["grand_max"]) == (46800, 51800)
    assert "46,800-51,800" in answer
    assert "no entry fee" in answer


def test_eval_year_cost_study_phrasing():
    answer, result = retrieval.answer_retrieval_only(
        "how much does a year of study at Otago cost?")
    assert result["intent"] == "year_cost"
    assert "45,701-50,701" in answer


def test_eval_semantic_teaching_start():
    """Meaning-based retrieval: 'teaching start' -> application windows."""
    answer, result = retrieval.answer_retrieval_only(
        "when does teaching start?")
    assert result["intent"] == "semantic"
    predicates = [f["predicate"] for f in result["facts"]]
    assert predicates == ["international_application_window",
                          "international_application_window"]
    assert "July" in answer and "February" in answer
    assert all(score >= 0.15 for score in result["computed"]["scores"])


def test_eval_subjects_question():
    answer, result = retrieval.answer_retrieval_only(
        "what subjects can I study?")
    assert result["fallback"] is False
    assert "languages" in answer  # the humanities description


def test_eval_divisions_question():
    answer, result = retrieval.answer_retrieval_only(
        "what divisions does Otago have?")
    assert result["fallback"] is False
    assert "commerce" in answer.lower()
    assert "humanities" in answer.lower()


def test_eval_printers_question():
    answer, result = retrieval.answer_retrieval_only(
        "can I use the printers?")
    assert result["fallback"] is False
    assert "printers" in answer


def test_eval_bus_discount_question():
    answer, result = retrieval.answer_retrieval_only(
        "is there a discount on bus fares?")
    assert result["fallback"] is False
    assert "discount on bus fares" in answer


def test_eval_semester1_2027_exam_start():
    answer, result = retrieval.answer_retrieval_only(
        "when do Semester 1 2027 exams start?")
    assert result["intent"] == "exam_dates"
    assert "9 June 2027" in answer


def test_eval_compare_table_data():
    """The compare table gets (name, fee, total) for both colleges."""
    result = retrieve("Compare Knox and Carrington.")
    assert result["intent"] == "compare"
    assert result["computed"]["compare"] == [
        ("Carrington College", 22651, 23701),
        ("Knox College", 24800, None)]


def test_eval_single_word_match_falls_back():
    """'classes' alone must not match the entry-age fact: honest fallback."""
    result = retrieve("when do classes start in semester 2?")
    assert result["intent"] == "fallback"
    assert result["fallback"] is True


def test_eval_fallback_gym():
    result = retrieve("is there a gym on campus?")
    assert result["intent"] == "fallback"
    assert result["fallback"] is True


def test_eval_fallback_swimming_pool():
    result = retrieve("is there a swimming pool?")
    assert result["intent"] == "fallback"
    assert result["fallback"] is True


def _http_ok_response(text="OK"):
    """A fake successful Gemini response, for the health check test."""
    body = json.dumps(
        {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    ).encode("utf-8")
    response = mock.MagicMock()
    response.read.return_value = body
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


def test_eval_gemini_health_check():
    client = gemini_client.GeminiClient(api_key="fake-key-for-test")
    with mock.patch("urllib.request.urlopen",
                    return_value=_http_ok_response()):
        assert client.check() is True
    assert client.last_status == "ok"
    with mock.patch("urllib.request.urlopen",
                    side_effect=_http_error(
                        401, "Unauthorized", "API key not valid.")):
        assert client.check() is False
    assert client.last_status == "error"
    assert "fake-key-for-test" not in (client.last_error or "")
    no_key = gemini_client.GeminiClient(api_key=None)
    assert no_key.check() is False
    assert no_key.last_status == "no_key"


# --- Fuller AI answers + eligibility checker -------------------------
# The prompt must carry the database answer as ground truth and no
# raw fact notation; the client must reject a model reply that
# echoes raw notation; the eligibility checker must read its
# thresholds from the DB and run as a multi-turn conversation.
# ---------------------------------------------------------------------

def test_gemini_prompt_has_db_answer_and_no_raw_facts():
    answer, result = retrieval.answer_retrieval_only(
        "How do I get help with my computer?")
    assert "its.servicedesk@otago.ac.nz" in answer
    client = gemini_client.GeminiClient(api_key="fake-key-for-test")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["body"] = request.data
        return _http_ok_response("Expanded answer here.")

    with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
        text = client.answer("How do I get help with my computer?",
                             result["facts"], db_answer=answer)
    assert text == "Expanded answer here."
    prompt = json.loads(captured["body"])["contents"][0]["parts"][0]["text"]
    assert answer in prompt  # the database answer is the ground truth
    assert "The database answer is:" in prompt
    assert "it_support_email(" not in prompt  # no raw fact notation
    assert "exam_period(" not in prompt
    # No "end with a Source line" instruction any more -- instead the
    # prompt explicitly bans raw notation and Source lines.
    assert "End your answer with" not in gemini_client.SYSTEM_PROMPT
    assert "Never include raw fact notation" in gemini_client.SYSTEM_PROMPT


def test_gemini_raw_notation_answer_is_rejected():
    client = gemini_client.GeminiClient(api_key="fake-key-for-test")
    raw = "Call them. Source: exam_period(semester2_2026)."
    with mock.patch("urllib.request.urlopen",
                    return_value=_http_ok_response(raw)):
        assert client.answer("When are the exams?", []) is None
    assert client.last_status == "error"
    assert "fake-key-for-test" not in (client.last_error or "")
    # Normal English with spaced parentheses still passes through.
    clean = "The exams run from 19 October to 7 November (Semester 2 2026)."
    with mock.patch("urllib.request.urlopen",
                    return_value=_http_ok_response(clean)):
        assert client.answer("When are the exams?", []) == clean


def test_eligibility_checker_age():
    verdicts = rules.check_eligibility(age=17)
    assert verdicts["age"]["status"] == "pass"
    assert verdicts["complete"] is False
    assert verdicts["ielts"]["status"] == "missing"
    verdicts = rules.check_eligibility(age=15)
    assert verdicts["age"]["status"] == "fail"
    assert "16" in verdicts["age"]["verdict"]
    assert verdicts["required"]["min_age"] == 16  # read from the DB


def test_eligibility_checker_ielts():
    verdicts = rules.check_eligibility(
        ielts_overall=6.5,
        ielts_bands={"writing": 6.0, "reading": 6.0,
                     "listening": 6.0, "speaking": 6.0})
    assert verdicts["ielts"]["status"] == "pass"
    verdicts = rules.check_eligibility(ielts_overall=6.0,
                                       ielts_bands={"writing": 5.0})
    assert verdicts["ielts"]["status"] == "fail"
    assert "5.0" in verdicts["ielts"]["verdict"]
    verdicts = rules.check_eligibility(ielts_overall=5.5)
    assert verdicts["ielts"]["status"] == "fail"
    verdicts = rules.check_eligibility(ielts_overall=6.5,
                                       ielts_bands={"writing": 6.0})
    assert verdicts["ielts"]["status"] == "partial"  # bands unchecked


def test_eligibility_checker_qualification():
    verdicts = rules.check_eligibility(qualification="high school")
    assert verdicts["qualification"]["status"] == "check"
    assert "high school" in verdicts["qualification"]["verdict"]
    assert "AskOtago" in verdicts["qualification"]["verdict"]
    verdicts = rules.check_eligibility(age=17, ielts_overall=6.5,
                                       qualification="high school")
    assert verdicts["complete"] is True


def test_eligibility_trigger_phrasings():
    questions = [
        "if i tell you some information about myself can you let me know "
        "if i can get into otago?",
        "but you can check the eligibility criteria",
        "can you check if I can get in?",
        "am I eligible to study at Otago?",
        "do I meet the requirements for admission?",
    ]
    for question in questions:
        context = ConversationContext()
        answer, result = retrieval.answer_retrieval_only(question,
                                                         context=context)
        assert result["intent"] == "eligibility_check", question
        assert "age" in answer.lower(), question
        assert "IELTS" in answer, question


def test_eligibility_no_ielts_yet_stays_in_flow():
    ctx = retrieval.ConversationContext()
    _ask("am i eligible?", context=ctx)
    answer, result = _ask("i do not have an ILETS score yet", context=ctx)
    assert result["intent"] == "eligibility_check" and not result["fallback"]
    assert "No problem" in answer and "your age" in answer
    answer, result = _ask("i am 20", context=ctx)
    assert result["intent"] == "eligibility_check" and "Age 20" in answer


def test_eligibility_flow_three_turns():
    context = ConversationContext()
    answer, result = retrieval.answer_retrieval_only(
        "can you check if I can get in?", context=context)
    assert result["intent"] == "eligibility_check"
    assert "Yes, I can check" in answer
    answer, result = retrieval.answer_retrieval_only("I'm 17",
                                                     context=context)
    assert result["intent"] == "eligibility_check"
    assert "Age 17" in answer
    assert "meet the minimum entry age of 16" in answer
    assert "IELTS" in answer  # still asks for the rest
    answer, result = retrieval.answer_retrieval_only(
        "My IELTS is 6.5 overall, 6.0 in writing, 6.0 in reading, "
        "6.5 in listening and 6.0 in speaking", context=context)
    assert result["intent"] == "eligibility_check"
    assert "IELTS overall 6.5" in answer
    assert "Writing 6.0" in answer
    answer, result = retrieval.answer_retrieval_only(
        "I finished high school in France", context=context)
    assert result["intent"] == "eligibility_check"
    assert "Age 17" in answer
    assert "IELTS overall 6.5" in answer
    assert "high school" in answer
    assert "In summary" in answer


def test_eligibility_flow_all_at_once():
    context = ConversationContext()
    answer, result = retrieval.answer_retrieval_only(
        "I'm 17, IELTS 6.5 overall with 6.0 in writing, "
        "I finished high school in France", context=context)
    assert result["intent"] == "eligibility_check"
    assert "Age 17" in answer
    assert "IELTS overall 6.5" in answer
    assert "high school" in answer
    assert "In summary" in answer


def test_eligibility_failing_item_called_out():
    context = ConversationContext()
    retrieval.answer_retrieval_only("can you check if I can get in?",
                                    context=context)
    answer, result = retrieval.answer_retrieval_only("I'm 15",
                                                     context=context)
    assert result["intent"] == "eligibility_check"
    assert "Age 15" in answer
    assert "do not meet the minimum entry age of 16" in answer
    assert "IELTS" in answer  # still asks for the rest
    answer, result = retrieval.answer_retrieval_only(
        "My IELTS overall is 5.5", context=context)
    assert "IELTS overall 5.5" in answer
    assert "below the required 6.0" in answer


def test_eligibility_flow_survives_topic_switch():
    """An unrelated question mid-flow is answered normally, and the
    flow still accepts the next credential -- the college follow-up
    reuse must not swallow "I'm 17" as "How much is Carrington?"."""
    context = ConversationContext()
    retrieval.answer_retrieval_only("can you check if I can get in?",
                                    context=context)
    answer, result = retrieval.answer_retrieval_only(
        "How much is Carrington College?", context=context)
    assert result["intent"] in ("fee", "total")
    assert "23,701" in answer
    answer, result = retrieval.answer_retrieval_only("I'm 17",
                                                     context=context)
    assert result["intent"] == "eligibility_check"
    assert "Age 17" in answer


# --- Added 2026-11-25: fixes found by probing with student questions ---

def _ask(question, today=date(2026, 11, 25), context=None):
    return retrieval.answer_retrieval_only(
        question, today=today, context=context or ConversationContext())


def test_age_and_apply_is_an_eligibility_check():
    answer, result = _ask("i am 15 can i apply")
    assert result["intent"] == "eligibility_check"
    assert "minimum entry age of 16" in answer


def test_student_email_goes_to_account_access():
    answer, result = _ask("how do I get my student email")
    assert result["intent"] == "account_access"
    assert "student email" in answer and "@otago.ac.nz" not in answer


def test_division_name_gets_its_description():
    answer, result = _ask("tell me about commerce")
    assert result["fallback"] is False
    assert "business" in answer


def test_division_list_is_readable():
    answer, _ = _ask("what faculties are there")
    assert "health_sciences" not in answer
    assert answer.startswith("Otago's divisions are")


def test_compare_shows_fees_when_no_total():
    answer, _ = _ask("how much for Selwyn vs Knox")
    assert "25,580" in answer and "24,800" in answer
    assert "differ by NZD 780" in answer


def test_living_cost_and_tuition():
    answer, result = _ask("cost of living")
    assert result["intent"] == "living_cost" and "22,000-27,000" in answer
    answer, result = _ask("tuition fees")
    assert result["fallback"] is True and "aren't in my knowledge" in answer


def test_past_deadlines_are_hidden():
    answer, _ = _ask("when is the application deadline")
    assert "2027" in answer and "30 April 2026" not in answer


def test_typos_are_corrected():
    _, result = _ask("librery email")
    assert result["topic"] == "library"
    answer, _ = _ask("acommodation fees for carington")
    assert "Carrington College" in answer


def test_gibberish_after_a_question_is_not_a_follow_up():
    ctx = ConversationContext()
    _ask("How much is Knox College?", context=ctx)
    _, result = _ask("blorp", context=ctx)
    assert result["fallback"] is True
    # ...and the real follow-up still works afterwards.
    answer, _ = _ask("What about Studholme?", context=ctx)
    assert "Studholme" in answer


def test_wifi_password_is_honest():
    answer, result = _ask("wifi password")
    assert result["intent"] == "wifi" and "uo_wifi" in answer
    assert "don't have password" in answer


def test_where_is_otago():
    answer, _ = _ask("where is otago")
    assert "Dunedin" in answer


def test_fee_numbers_have_commas():
    facts = retrieval._facts_for("accommodation_fee_2027")
    assert all("," in f["text"] for f in facts if int(f["args"][1]) >= 1000)


EVALUATION_TESTS = [
    test_eval_cheapest_place_to_stay,
    test_eval_year_cost_no_college,
    test_eval_year_cost_named_college_no_total,
    test_eval_year_cost_study_phrasing,
    test_eval_semantic_teaching_start,
    test_eval_subjects_question,
    test_eval_divisions_question,
    test_eval_printers_question,
    test_eval_bus_discount_question,
    test_eval_semester1_2027_exam_start,
    test_eval_compare_table_data,
    test_eval_single_word_match_falls_back,
    test_eval_fallback_gym,
    test_eval_fallback_swimming_pool,
    test_eval_gemini_health_check,
]


TESTS = [
    test_fee_question_retrieves_fee_fact,
    test_total_question_for_aquinas_has_no_total,
    test_exam_date_question_retrieves_exam_period,
    test_date_question_with_today,
    test_next_exam_question,
    test_unsupported_question_falls_back,
    test_compare_two_colleges,
    test_cheapest_college,
    test_library_borrowing,
    test_contact_question,
    test_follow_up_uses_context,
    test_greeting_and_help,
    test_thanks_intent,
    test_thanks_plus_question_falls_through,
    test_thanks_keeps_eligibility_state,
    test_system_prompt_explains_no_live_browsing,
    test_gemini_client_without_key_is_unavailable,
    test_suggestions_are_answerable,
    test_ielts_question_returns_only_ielts_fact,
    test_deadline_question_returns_deadline_facts,
    test_how_do_i_apply_returns_method_fact,
    test_typo_missing_space_still_matches,
    test_new_college_fee_has_no_total,
    test_university_college_name_detected,
    test_clarification_lists_new_colleges,
    test_semester_year_detected,
    test_deadline_for_semester2_2027,
    test_date_question_lists_only_current_period,
    test_help_with_computer_goes_to_it_support,
    test_car_question_reaches_transport,
    test_no_answer_contains_raw_prolog,
    test_gemini_error_records_status_and_message,
    test_gemini_prompt_has_db_answer_and_no_raw_facts,
    test_gemini_raw_notation_answer_is_rejected,
    test_eligibility_checker_age,
    test_eligibility_checker_ielts,
    test_eligibility_checker_qualification,
    test_eligibility_trigger_phrasings,
    test_eligibility_no_ielts_yet_stays_in_flow,
    test_eligibility_flow_three_turns,
    test_eligibility_flow_all_at_once,
    test_eligibility_failing_item_called_out,
    test_eligibility_flow_survives_topic_switch,
    test_age_and_apply_is_an_eligibility_check,
    test_student_email_goes_to_account_access,
    test_division_name_gets_its_description,
    test_division_list_is_readable,
    test_compare_shows_fees_when_no_total,
    test_living_cost_and_tuition,
    test_past_deadlines_are_hidden,
    test_typos_are_corrected,
    test_gibberish_after_a_question_is_not_a_follow_up,
    test_wifi_password_is_honest,
    test_where_is_otago,
    test_fee_numbers_have_commas,
] + EVALUATION_TESTS


if __name__ == "__main__":
    failed = 0
    failed_evaluation = 0
    evaluation_names = {test.__name__ for test in EVALUATION_TESTS}
    for test in TESTS:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as error:
            failed += 1
            if test.__name__ in evaluation_names:
                failed_evaluation += 1
            print(f"FAIL {test.__name__}: {error}")
        except Exception as error:  # noqa: BLE001 - report any crash
            failed += 1
            if test.__name__ in evaluation_names:
                failed_evaluation += 1
            print(f"ERROR {test.__name__}: {type(error).__name__}: {error}")
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} tests passed.")
    print(f"Evaluation: {len(EVALUATION_TESTS) - failed_evaluation}/"
          f"{len(EVALUATION_TESTS)} passed.")
    raise SystemExit(1 if failed else 0)

"""AskOtago web server (Flask).

Serves the university landing page (/), the chat page (/chat) and a
small JSON API. All the answering logic is unchanged: retrieval.py
finds the facts in otago.db, rules.py does the dates/fees maths, and
gemini_client.py (optional) rewrites the answer from those facts.

Run locally:        python server.py   (port 8765, or the next free one)
Phone on same Wi-Fi: python server.py  ->  open http://<laptop-ip>:8765
Production:          gunicorn server:app   (see README.md)

Optional AI mode:    GEMINI_API_KEY=your_key python server.py
"""

import io
import json
import os
import threading
import time
from datetime import date, datetime

from flask import (Flask, Response, abort, jsonify, render_template, request,
                   send_from_directory)

import gemini_client
import retrieval
import rules
from retrieval import ConversationContext, answer_retrieval_only

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False

MAX_QUESTION_CHARS = 500
SESSION_TTL_SECONDS = 2 * 60 * 60
MAX_SESSIONS = 1000
RATE_LIMIT_PER_MINUTE = 20

# ---------------------------------------------------------------------
# Gemini (optional). One shared client; health is re-checked lazily.
# ---------------------------------------------------------------------
client = gemini_client.GeminiClient()
_ai_state = {"online": None, "checked_at": 0.0}
_ai_lock = threading.Lock()


def ai_cached():
    """Last known AI state without calling Gemini (None = not checked yet)."""
    return _ai_state["online"] if client.available else False


def ai_online(force=False):
    """True when a key is set and Gemini answered the last health check."""
    if not client.available:
        return False
    with _ai_lock:
        stale = time.time() - _ai_state["checked_at"] > 300
        if force or _ai_state["online"] is None or stale:
            _ai_state["online"] = client.check()
            _ai_state["checked_at"] = time.time()
        return bool(_ai_state["online"])


# ---------------------------------------------------------------------
# Sessions: one ConversationContext per browser tab, kept in memory.
# ---------------------------------------------------------------------
_sessions = {}
_sessions_lock = threading.Lock()


def _new_session():
    return {"ctx": ConversationContext(), "log": [], "feedback": {},
            "hits": [], "last": time.time(), "lock": threading.Lock()}


def get_session(sid):
    """Session for an id, created on first use. Old ones are dropped."""
    now = time.time()
    with _sessions_lock:
        for key in [k for k, s in _sessions.items()
                    if now - s["last"] > SESSION_TTL_SECONDS]:
            del _sessions[key]
        if len(_sessions) >= MAX_SESSIONS and sid not in _sessions:
            oldest = min(_sessions, key=lambda k: _sessions[k]["last"])
            del _sessions[oldest]
        session = _sessions.setdefault(sid, _new_session())
        session["last"] = now
        return session


def valid_sid(sid):
    return (isinstance(sid, str) and 8 <= len(sid) <= 64
            and all(c.isalnum() or c in "-_" for c in sid))


def rate_limited(session):
    now = time.time()
    session["hits"] = [t for t in session["hits"] if now - t < 60]
    if len(session["hits"]) >= RATE_LIMIT_PER_MINUTE:
        return True
    session["hits"].append(now)
    return False


# ---------------------------------------------------------------------
# Data helpers for the landing page and the key-dates panel.
# ---------------------------------------------------------------------
COLLEGE_NAMES = {"castle_192": "Castle Street 192", "unicol": "Unicol"}


def college_name(key):
    return COLLEGE_NAMES.get(key, key.replace("_", " ").title())


def _fmt_date(iso):
    d = date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%B %Y')}"


def key_dates(today=None):
    today = today or date.today()
    out = {"today": today.isoformat(), "exam": None, "deadline": None,
           "in_exam_period": bool(rules.in_exam_period(today))}
    exam = rules.next_exam_period_named(today)
    if exam:
        sem, start, end = exam
        out["exam"] = {
            "label": retrieval._semester_label(sem),
            "start": _fmt_date(start), "end": _fmt_date(end),
            "days_until": (date.fromisoformat(start) - today).days}
    dl = rules.next_application_deadline(today)
    if dl:
        sem, day = dl
        out["deadline"] = {
            "label": retrieval._semester_label(sem), "date": _fmt_date(day),
            "days_until": (date.fromisoformat(day) - today).days}
    return out


CAMPUS = {"lat": -45.864732, "lon": 170.514797,
          "place": "Clocktower (Registry) building",
          "address": "362 Leith Street, North Dunedin, Dunedin 9016"}


def campus_photos():
    """Photos in static/img/campus, with credits from credits.json."""
    folder = os.path.join(app.root_path, "static", "img", "campus")
    try:
        names = sorted(n for n in os.listdir(folder)
                       if n.lower().endswith((".jpg", ".jpeg", ".webp", ".png")))
    except OSError:
        names = []
    try:
        with open(os.path.join(folder, "credits.json"), encoding="utf-8") as fh:
            credits = json.load(fh)
    except (OSError, ValueError):
        credits = {}
    photos = []
    for name in names[:6]:
        info = credits.get(name, {})
        photos.append({"src": f"/static/img/campus/{name}",
                       "title": info.get("title") or "University of Otago campus",
                       "author": info.get("author"),
                       "license": info.get("license"),
                       "license_url": info.get("license_url"),
                       "source": info.get("source")})
    return photos


def landing_data():
    one = lambda pred, default=None: (  # noqa: E731
        (rules.facts(pred) or [[default]])[0][0])
    fees = sorted(((college_name(k), v) for k, v in
                   rules.facts("accommodation_fee_2027")),
                  key=lambda item: (item[1], item[0]))
    return {
        "name": one("university_name", "University of Otago"),
        "website": one("university_website", "https://www.otago.ac.nz"),
        "clubs": one("student_clubs_count", 170),
        "loan_limit": one("library_loan_limit", 100),
        "parking": one("campus_parking_spaces", 2300),
        "fact_count": _fact_count(),
        "colleges": fees,
        "entry_fee": one("accommodation_entry_fee_2027", 1050),
        "living_min": one("living_cost_minimum_nzd", 22000),
        "living_max": one("living_cost_maximum_nzd", 27000),
        "living_weeks": one("living_cost_period_weeks", 40),
        "ask_email": one("ask_otago_email", "university@otago.ac.nz"),
        "ask_nz": one("ask_otago_phone_nz", "0800 80 80 98"),
        "ask_intl": one("ask_otago_phone_international", "+64 3 479 7000"),
        "divisions": [(name, desc) for name, desc in
                      rules.facts("division_description")],
        "min_age": one("minimum_entry_age", 16),
        "ielts": rules.facts("undergraduate_ielts_requirement")[0],
        "keydates": key_dates(),
        "ai": ai_cached(),
        "campus": CAMPUS,
        "photos": campus_photos(),
        "shuttle": one("university_shuttle", False),
        "bus_discount": one("student_bus_discount", True),
    }


def _fact_count():
    import sqlite3
    with sqlite3.connect(rules.DB_PATH) as db:
        return db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]


# ---------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------
@app.route("/")
def landing():
    return render_template("landing.html", d=landing_data())


@app.route("/chat")
def chat_page():
    return render_template("chat.html")


@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory(
        os.path.join(app.root_path, "static"), "manifest.webmanifest",
        mimetype="application/manifest+json")


@app.route("/healthz")
def healthz():
    return jsonify(status="ok", facts=_fact_count())


# ---------------------------------------------------------------------
# JSON API
# ---------------------------------------------------------------------
@app.route("/api/status")
def api_status():
    return jsonify(ai_online=ai_online(), ai_configured=client.available,
                   model=client.model if client.available else None,
                   ai_error=(None if ai_cached() else client.last_error),
                   facts=_fact_count(), keydates=key_dates())


@app.route("/api/keydates")
def api_keydates():
    return jsonify(key_dates())


@app.route("/api/welcome", methods=["POST"])
def api_welcome():
    data = request.get_json(silent=True) or {}
    sid = data.get("sid")
    if not valid_sid(sid):
        abort(400)
    session = get_session(sid)
    with session["lock"]:
        text, result = answer_retrieval_only(
            "hello", today=date.today(), context=session["ctx"])
    return jsonify(answer=text, suggestions=result["suggestions"])


@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(silent=True) or {}
    sid = data.get("sid")
    question = (data.get("message") or "").strip()
    if not valid_sid(sid):
        return jsonify(error="Missing or invalid session id."), 400
    if not question:
        return jsonify(error="Please type a question."), 400
    if len(question) > MAX_QUESTION_CHARS:
        return jsonify(error=f"Please keep questions under "
                             f"{MAX_QUESTION_CHARS} characters."), 400

    session = get_session(sid)
    with session["lock"]:
        if rate_limited(session):
            return jsonify(error="You're sending messages very fast — "
                                 "wait a few seconds and try again."), 429
        ctx = session["ctx"]
        today = date.today()
        answer, result = answer_retrieval_only(question, today=today,
                                               context=ctx)
        mode = "database"
        # Gemini only rewrites answers that are grounded in facts.
        if client.available and result["facts"] and not result["fallback"]:
            llm = client.answer(question, result["facts"],
                                history=ctx.turns, db_answer=answer)
            with _ai_lock:
                _ai_state["online"] = bool(llm)
                _ai_state["checked_at"] = time.time()
            if llm:
                answer, mode = llm, "gemini"

        computed = result["computed"] or {}
        compare = None
        if result["intent"] == "compare" and computed.get("compare"):
            compare = [{"college": n, "fee": f, "total": t}
                       for n, f, t in computed["compare"]]
        message_id = len(session["log"])
        session["log"].append({"q": question, "a": answer, "mode": mode,
                               "time": datetime.now().strftime("%H:%M")})
        ctx.add_turn(question, answer)

    return jsonify(
        id=message_id, answer=answer, mode=mode, intent=result["intent"],
        fallback=bool(result["fallback"]), suggestions=result["suggestions"],
        compare=compare, year_cost=computed.get("year_cost"),
        facts=[f["text"] for f in result["facts"]][:8])


@app.route("/api/feedback", methods=["POST"])
def api_feedback():
    data = request.get_json(silent=True) or {}
    sid, mid, vote = data.get("sid"), data.get("id"), data.get("vote")
    if not valid_sid(sid) or vote not in ("up", "down", None):
        return jsonify(error="Bad request."), 400
    session = get_session(sid)
    if not isinstance(mid, int) or not 0 <= mid < len(session["log"]):
        return jsonify(error="Unknown message."), 400
    if vote is None:
        session["feedback"].pop(mid, None)
    else:
        session["feedback"][mid] = vote
    return jsonify(ok=True)


@app.route("/api/reset", methods=["POST"])
def api_reset():
    data = request.get_json(silent=True) or {}
    sid = data.get("sid")
    if not valid_sid(sid):
        return jsonify(error="Bad request."), 400
    with _sessions_lock:
        _sessions.pop(sid, None)
    return jsonify(ok=True)


@app.route("/api/export")
def api_export():
    sid = request.args.get("sid", "")
    if not valid_sid(sid):
        abort(400)
    session = get_session(sid)
    out = io.StringIO()
    out.write("AskOtago — University of Otago student chatbot\n")
    out.write(f"Exported {datetime.now():%d %B %Y, %H:%M}\n\n")
    ups = downs = 0
    for i, turn in enumerate(session["log"]):
        out.write(f"You ({turn['time']}): {turn['q']}\n")
        out.write(f"AskOtago: {turn['a']}\n")
        vote = session["feedback"].get(i)
        if vote:
            ups += vote == "up"
            downs += vote == "down"
            out.write(f"  [feedback: {'helpful' if vote == 'up' else 'not helpful'}]\n")
        out.write("\n")
    out.write(f"Feedback: {ups} helpful, {downs} not helpful.\n")
    return Response(
        out.getvalue(), mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition":
                 "attachment; filename=askotago_chat.txt"})


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _lan_ip():
    """Best-effort LAN address, so the phone URL can be printed."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def _free_port(preferred):
    """The preferred port if nothing is listening on it, else the next free one.

    Other programs often sit on common ports (Splunk uses 8000, macOS
    uses 5000), and then the link would open the wrong site.
    """
    import socket
    for port in range(preferred, preferred + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:  # nothing listening
                return port
    return preferred


if __name__ == "__main__":
    port = _free_port(int(os.environ.get("PORT", "8765")))
    ip = _lan_ip()
    print("\n  AskOtago is running")
    print(f"  Laptop : http://localhost:{port}")
    if ip:
        print(f"  Phone  : http://{ip}:{port}   (same Wi-Fi as this laptop)")
    print("  AI mode:", "Gemini key found" if client.available
          else "off (no GEMINI_API_KEY) — database answers only", "\n")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)

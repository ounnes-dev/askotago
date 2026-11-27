# AskOtago — student information chatbot for the University of Otago

A Flask website: a landing page about studying at Otago, and a chatbot
that answers questions about admissions, exams, accommodation, the
library, IT support and student life. Deadline: 30 November 2026.

## How it works

1. `otago.db` — 138 verified Otago facts, checked against the
   University of Otago website. Living costs are NZD 22,000–27,000
   for 40 weeks (Otago living-costs page, verified 2026-11-19).
2. `retrieval.py` — finds the facts for a question: keyword/topic
   match, date, fee and contact lookups in `rules.py`, a year-cost
   calculator (accommodation + living costs for a year), and a
   meaning-based TF-IDF search when no keyword matches. Nothing
   matched means an honest "I don't have information" — never a guess.
   It also runs the eligibility checker as a conversation: age,
   IELTS scores and highest qualification, one turn at a time.
3. `gemini_client.py` — asks Gemini (free tier, model
   `gemini-3.5-flash-lite` by default) to answer in natural language
   using ONLY the retrieved facts. No key, no problem: the app falls
   back to direct answers from the database.
4. `server.py` + `templates/` + `static/` — the website itself
   (landing page, chat page, JSON API). The chat keeps the
   conversation, follows it to the latest message, and offers
   follow-up suggestions, thumbs up/down, copy and export.

## Run it

```bash
pip install -r requirements.txt
python server.py
```

It prints two addresses (use exactly what it prints: if port 8765 is
busy it picks the next free one):

- **Laptop:** http://localhost:8765
- **Phone:** http://192.168.x.x:8765 — the phone must be on the same
  Wi-Fi as the laptop (allow Python through the Windows firewall
  if asked).

Pages: `/` is the university landing page, `/chat` is the chatbot.
On a phone, "Add to Home Screen" installs it like an app.

For the natural-language answers, set the key first (never paste it
into code):

```bash
GEMINI_API_KEY=<your key here>
$env:GEMINI_API_KEY="<your key here>"
```

The model can be changed with `GEMINI_MODEL` if the default is ever
retired.

### Campus photos and logo

Real photos are already in `static/img/campus/`, with credits in
`credits.json`: the Clocktower by Ulrich Lange (CC BY-SA) and the
Archway by Benchill (public domain), via Wikimedia Commons. The
University of Otago marks are in `static/img/`: the gold tohu
(header and bot avatar), the 2024 wordmark (footer, on white) and
the coat of arms (favicon). Do not recolour, crop or stretch them.
The map is OpenStreetMap, centred on the Clocktower building.

### Put it online (any phone, anywhere)

Free option: push this folder to GitHub, then on render.com choose
New > Blueprint and pick the repo (`render.yaml` is included). Add
`GEMINI_API_KEY` in the Render dashboard. Keep it at one worker:
chat memory is held in the server process.

## Tests

```bash
python test_server.py      # web pages + API checks
python test_retrieval.py   # retrieval + date + fallback checks
                           # prints "Evaluation: X/Y passed" for the
                           # professor-style questions in the report
python rules.py            # the Python versions of the old Prolog rules
```

70 retrieval tests pass, including the 15-question evaluation
(15/15), and all web tests pass.

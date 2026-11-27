"""Gemini client for the Otago chatbot (free tier).

Calls the Gemini API with the retrieved facts as the ONLY allowed
source of figures and dates. If there is no API key, or the call
fails, it returns None and the app falls back to retrieval-only
answers -- the bot never guesses.

The key comes from the GEMINI_API_KEY environment variable only.
Never hardcode a key, never write one into a file, never ask the
user to paste one into the app.

Model: gemini-3.5-flash-lite by default (free tier, higher quota
than gemini-3.8-flash, which hit the 429 limit on 2026-11-27).
Change it with the GEMINI_MODEL environment variable.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request

DEFAULT_MODEL = "gemini-3.5-flash-lite"
API_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
           "{model}:generateContent")
LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# Raw Prolog notation -- a lowercase word glued to "(...)". Normal
# English with spaced parentheses ("... (Semester 2 2026).") does
# not match: the word must touch the bracket. Used as a safety net:
# if the model echoes raw notation, the answer is unusable.
_RAW_PROLOG = re.compile(r"[a-z_][a-z0-9_]*\([^)]*\)\.")

SYSTEM_PROMPT = """You are AskOtago, a student information chatbot for the
University of Otago (Dunedin, New Zealand). Answer the student's
question in natural, friendly language.

RULES:
- Use ONLY the facts listed below and the database answer given
  below. Do not invent fees, dates, contacts, or any other fact,
  and do not use knowledge from anywhere else.
- The database answer is the correct answer. Expand on it using
  the facts: use ALL the facts that are relevant, add helpful
  context the facts support, and suggest a useful next step where
  the facts support one. Do not contradict the database answer
  and do not re-derive it from the facts.
- Aim for a fuller answer, about 3-5 sentences, that actually
  helps the student -- not a one-line reply.
- Do not start your answer with a greeting such as "Kia ora",
  "Hello" or "Hi" -- go straight to the answer.
- If the facts do not answer the question, say so plainly and
  suggest contacting AskOtago (university@otago.ac.nz).
- Your answers come from a verified database that is refreshed from
  the University of Otago website -- you do NOT browse the live web.
  If asked whether you can look something up on the website, explain
  that and suggest AskOtago (university@otago.ac.nz).
- Never include raw fact notation (like predicate(args)) or a
  "Source:" line in your answer. The sources are shown separately.
"""


def get_api_key():
    """API key from the environment only; None when it is not set."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    return key or None


class GeminiClient:
    """One Gemini model, called over plain HTTPS (no extra package)."""

    def __init__(self, model=None, api_key=None):
        self.model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self.api_key = api_key if api_key is not None else get_api_key()
        self._discovered = False  # model lookup already tried
        self.last_status = None  # ok, no_key, rate_limited, error
        self.last_error = None  # short cause of the last failure, never the key

    @property
    def available(self):
        return self.api_key is not None

    def _flash_models(self):
        """Flash models this key can use, best first (newest, non-lite first).

        Model names change and old ones get retired, so the list comes
        from the API. Best effort: returns [] if it cannot be read.
        """
        url = LIST_URL + "?pageSize=200&key=" + self.api_key
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - discovery is best effort
            return []
        skip = ("preview", "exp", "image", "tts", "live", "audio",
                "robotics", "computer", "embedding", "thinking")
        names = []
        for item in data.get("models", []):
            name = item.get("name", "").replace("models/", "")
            methods = item.get("supportedGenerationMethods", [])
            if ("flash" in name and "generateContent" in methods
                    and not any(word in name for word in skip)):
                names.append(name)

        def rank(name):
            numbers = [int(n) for n in re.findall(r"\d+", name)]
            return ("lite" not in name, numbers)

        return sorted(names, key=rank, reverse=True)

    def _overloaded(self):
        return bool(self.last_error) and self.last_error[:8] in (
            "HTTP 503", "HTTP 500", "HTTP 502", "HTTP 504")

    def _post(self, body):
        """POST one JSON body to the model; parsed response, or None.

        On failure, last_status says what kind it was and last_error
        says why (HTTP code + short message, never the key).
        - Model not found (404): look up a working Flash model, retry.
        - Model overloaded (503 and friends): wait a moment and retry
          once, then try the other Flash models before giving up.
        """
        data = self._post_once(body)
        if data is not None:
            return data
        if self.last_error and self.last_error.startswith("Network error"):
            time.sleep(1.0)  # a brief blip (VPN switch, Wi-Fi) often clears
            data = self._post_once(body)
            if data is not None:
                return data
        if (self.last_error and self.last_error.startswith("HTTP 404")
                and not self._discovered):
            self._discovered = True
            models = self._flash_models()
            if models and models[0] != self.model:
                self.model = models[0]
                return self._post_once(body)
            return None
        if self._overloaded():
            time.sleep(1.5)
            data = self._post_once(body)
            if data is not None:
                return data
            original = self.model
            for model in self._flash_models()[:3]:
                if model == original:
                    continue
                self.model = model
                data = self._post_once(body)
                if data is not None:
                    return data  # keep the model that is working
                if not self._overloaded():
                    break
            self.model = original
        return None

    def _post_once(self, body):
        self.last_error = None
        url = API_URL.format(model=self.model) + "?key=" + self.api_key
        request = urllib.request.Request(
            url, data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code == 429:
                self.last_status = "rate_limited"
            else:
                self.last_status = "error"
            self.last_error = self._short_http_error(error)
            return None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            self.last_status = "error"
            self.last_error = self._network_reason(error)
            return None

    def check(self):
        """One tiny call to see whether the API answers at all.

        Used once at app startup for the sidebar mode badge. Returns
        True when Gemini replies, False otherwise (no key, or any
        failure -- last_status / last_error say which).
        """
        if not self.api_key:
            self.last_status = "no_key"
            return False
        body = json.dumps({
            "contents": [{"role": "user",
                          "parts": [{"text": "Reply with the single word OK."}]}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 5},
        }).encode("utf-8")
        data = self._post(body)
        if data is None:
            return False
        try:
            data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError):
            self.last_status = "error"
            self.last_error = "Unexpected response from the Gemini API."
            return False
        self.last_status = "ok"
        return True

    def answer(self, question, facts, history=None, db_answer=None):
        """Ask Gemini to answer from the retrieved facts.

        facts: list of fact dicts from retrieval.py (only their
        rendered 'text' is sent -- never the raw Prolog form).
        db_answer: the rendered database answer, when there is one.
        It is the ground truth: Gemini expands on it, it never
        re-derives it. That is what stops "is today an exam day"
        failing in AI mode when the database already knows the
        answer is yes. history: recent (question, answer) pairs.
        Returns the answer text, or None when it cannot be used.
        On failure, last_status says what kind it was and last_error
        says why (HTTP code + short message), so the app can show it.
        """
        if not self.api_key:
            self.last_status = "no_key"
            return None

        fact_lines = "\n".join(f"- {fact['text']}" for fact in facts)
        if not fact_lines:
            fact_lines = "- (no facts were retrieved for this question)"

        history_text = ""
        for q, a in (history or [])[-3:]:
            history_text += f"Student: {q}\nAskOtago: {a}\n"

        ground_truth = ""
        if db_answer:
            ground_truth = ("\nThe database answer is:\n" + db_answer
                            + "\nExpand on this answer using the facts "
                              "below. Do not contradict it and do not "
                              "re-derive it from the facts.\n")

        prompt = (SYSTEM_PROMPT
                  + ground_truth
                  + "\nFacts from the University of Otago knowledge base:\n"
                  + fact_lines
                  + "\nConversation so far:\n" + (history_text or "(none)\n")
                  + "\nStudent question: " + question)

        body = json.dumps({
            "contents": [{"role": "user",
                          "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2,
                                 "maxOutputTokens": 600},
        }).encode("utf-8")

        data = self._post(body)
        if data is None:
            return None
        try:
            text = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError):
            self.last_status = "error"
            self.last_error = "Unexpected response from the Gemini API."
            return None
        text = text.strip()
        # Never open with a greeting, even if the model adds one:
        # "Kia ora! ..." / "Hello, ..." at the start of an answer.
        text = re.sub(r"^(kia ora|hello|hi|hey)[,!]?\s+", "", text,
                      flags=re.IGNORECASE)
        if _RAW_PROLOG.search(text):
            # The model echoed raw fact notation despite the prompt:
            # unusable -- the app falls back to the clean database
            # answer instead of showing code to the student.
            self.last_status = "error"
            self.last_error = ("Gemini returned unusable text "
                               "(raw fact notation).")
            return None
        self.last_status = "ok"
        return text

    def _network_reason(self, error):
        """'Network error: ...' with a plain-words cause, never the key."""
        reason = getattr(error, "reason", error)
        text = str(reason)
        low = text.lower()
        if isinstance(reason, TimeoutError) or "timed out" in low:
            cause = "the connection timed out (slow network, VPN or firewall)"
        elif "getaddrinfo" in low or "name or service" in low \
                or "name resolution" in low:
            cause = "DNS lookup failed (no internet, or DNS/VPN problem)"
        elif "certificate" in low or "ssl" in low:
            cause = ("a security-certificate check failed (antivirus or "
                     "proxy intercepting HTTPS)")
        elif "refused" in low or "forcibly closed" in low or "reset" in low:
            cause = "the connection was refused or reset (firewall or VPN)"
        else:
            cause = text[:80] or "unknown"
        message = f"Network error: could not reach the Gemini API — {cause}."
        if self.api_key:
            message = message.replace(self.api_key, "[API key hidden]")
        return message

    def _short_http_error(self, error):
        """'HTTP 401: API key not valid...' -- short, never with the key."""
        message = ""
        try:
            body = error.read().decode("utf-8", errors="replace")
            data = json.loads(body)
            message = str(data.get("error", {}).get("message", "")).strip()
        except Exception:  # noqa: BLE001 - any unreadable body
            message = ""
        if not message:
            message = str(getattr(error, "reason", "")).strip() or "request failed"
        if self.api_key:
            message = message.replace(self.api_key, "[API key hidden]")
        if len(message) > 120:
            message = message[:117] + "..."
        return f"HTTP {error.code}: {message}"

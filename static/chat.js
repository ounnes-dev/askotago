(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var thread = $("thread"), scroller = $("scroll"), input = $("input"),
      form = $("form"), sendBtn = $("send"), sugs = $("sugs");

  // ---- session (per browser tab) + saved transcript -------------------
  function store(kind, key, val) {
    try {
      var s = window[kind];
      if (val === undefined) return s.getItem(key);
      if (val === null) s.removeItem(key); else s.setItem(key, val);
    } catch (e) { return null; }
  }
  function newSid() {
    var a = new Uint8Array(16); crypto.getRandomValues(a);
    return Array.prototype.map.call(a, function (b) { return b.toString(16).padStart(2, "0"); }).join("");
  }
  var sid = store("sessionStorage", "askotago-sid") || newSid();
  store("sessionStorage", "askotago-sid", sid);
  var log = [];
  try { log = JSON.parse(store("sessionStorage", "askotago-log") || "[]"); } catch (e) { log = []; }
  function save() { store("sessionStorage", "askotago-log", JSON.stringify(log.slice(-60))); }

  // ---- tiny helpers ---------------------------------------------------
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function nzd(n) { return n == null ? "—" : "NZD " + Number(n).toLocaleString("en-NZ"); }
  var MARK = '<img src="/static/img/otago-tohu.svg" alt="" width="20" height="20">';
  var ICON_UP = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 11v9H4v-9zM7 11l4-8c1.5 0 2.5 1 2.5 2.5V9H19a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 17.8 20H7"/></svg>';
  var ICON_DOWN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 13V4h3v9zM17 13l-4 8c-1.5 0-2.5-1-2.5-2.5V15H5a2 2 0 0 1-2-2.3l1.2-7A2 2 0 0 1 6.2 4H17"/></svg>';
  var ICON_COPY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/></svg>';

  // Safe text rendering: paragraphs, "- " bullets, **bold**. Never innerHTML.
  function inline(parent, text) {
    text.split(/(\*\*[^*]+\*\*)/g).forEach(function (part) {
      if (/^\*\*[^*]+\*\*$/.test(part)) parent.appendChild(el("strong", null, part.slice(2, -2)));
      else if (part) parent.appendChild(document.createTextNode(part));
    });
  }
  function renderBody(text) {
    var box = el("div", "body"), list = null;
    text.split(/\n/).forEach(function (line) {
      var m = line.match(/^\s*[-•]\s+(.*)$/);
      if (m) {
        if (!list) { list = el("ul"); box.appendChild(list); }
        var li = el("li"); inline(li, m[1]); list.appendChild(li);
      } else if (line.trim()) {
        list = null; var p = el("p"); inline(p, line); box.appendChild(p);
      } else { list = null; }
    });
    return box;
  }

  // Always follow the conversation to the bottom, like a chat app:
  // scroll after the browser has laid the new message out (rAF),
  // and once more a moment later in case fonts/layout shift the height.
  function scrollDown(instant) {
    function go() {
      scroller.scrollTo({ top: scroller.scrollHeight,
                          behavior: instant ? "auto" : "smooth" });
    }
    requestAnimationFrame(go);
    setTimeout(go, 80);
  }
  // "Latest" button: appears only when the user has scrolled up.
  var toBottom = $("toBottom");
  function nearBottom() {
    return scroller.scrollHeight - scroller.scrollTop
           - scroller.clientHeight < 150;
  }
  scroller.addEventListener("scroll", function () {
    if (toBottom) toBottom.hidden = nearBottom();
  }, { passive: true });
  if (toBottom) toBottom.onclick = function () { scrollDown(); };
  addEventListener("resize", function () {
    if (toBottom && toBottom.hidden) scrollDown(true);
  });

  // ---- message rendering ----------------------------------------------
  function addUser(text) {
    var row = el("div", "msg user"), b = el("div", "bubble", text);
    row.appendChild(b); thread.appendChild(row); scrollDown();
  }

  function addBot(m, opts) {
    opts = opts || {};
    var row = el("div", "msg bot"), av = el("div", "avatar"), b = el("div", "bubble");
    av.innerHTML = MARK;
    b.appendChild(renderBody(m.answer));

    if (m.compare && m.compare.length) {
      var t = el("table", "compare"), head = el("tr");
      ["College", "2027 fee", "Total"].forEach(function (h) { head.appendChild(el("th", null, h)); });
      t.appendChild(head);
      var best = null;
      m.compare.forEach(function (r) { if (r.total != null && (best == null || r.total < best)) best = r.total; });
      m.compare.forEach(function (r) {
        var tr = el("tr", r.total != null && r.total === best ? "best" : "");
        tr.appendChild(el("td", null, r.college));
        tr.appendChild(el("td", null, nzd(r.fee)));
        tr.appendChild(el("td", null, nzd(r.total)));
        t.appendChild(tr);
      });
      b.appendChild(t);
    }

    var y = m.year_cost;
    if (y) {
      var c = el("div", "cost-card");
      [["Accommodation fee", nzd(y.fee)], ["Entry fee", nzd(y.entry_fee)],
       ["Living costs (" + y.living_weeks + " weeks)", nzd(y.living_min) + " – " + Number(y.living_max).toLocaleString("en-NZ")]
      ].forEach(function (r) {
        var d = el("div"); d.appendChild(el("span", null, r[0])); d.appendChild(el("span", null, r[1])); c.appendChild(d);
      });
      var tot = el("div", "tot");
      tot.appendChild(el("span", null, "Estimated year"));
      tot.appendChild(el("span", null, nzd(y.grand_min) + " – " + Number(y.grand_max).toLocaleString("en-NZ")));
      c.appendChild(tot); b.appendChild(c);
    }

    if (!opts.plain) {
      var meta = el("div", "meta");
      var up = el("button"), down = el("button"), cp = el("button");
      up.type = down.type = cp.type = "button";
      up.innerHTML = ICON_UP; down.innerHTML = ICON_DOWN; cp.innerHTML = ICON_COPY;
      up.setAttribute("aria-label", "Helpful"); down.setAttribute("aria-label", "Not helpful"); cp.setAttribute("aria-label", "Copy answer");
      up.setAttribute("aria-pressed", m.vote === "up"); down.setAttribute("aria-pressed", m.vote === "down");
      function vote(kind, other, btn, otherBtn) {
        var on = btn.getAttribute("aria-pressed") !== "true";
        btn.setAttribute("aria-pressed", on); otherBtn.setAttribute("aria-pressed", false);
        m.vote = on ? kind : null; save();
        fetch("/api/feedback", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sid: sid, id: m.id, vote: m.vote }) }).catch(function () {});
      }
      up.onclick = function () { vote("up", "down", up, down); };
      down.onclick = function () { vote("down", "up", down, up); };
      cp.onclick = function () {
        if (navigator.clipboard) navigator.clipboard.writeText(m.answer).then(function () {
          cp.setAttribute("aria-label", "Copied"); setTimeout(function () { cp.setAttribute("aria-label", "Copy answer"); }, 1500);
        });
      };
      meta.appendChild(up); meta.appendChild(down); meta.appendChild(cp);
      b.appendChild(meta);
    }
    row.appendChild(av); row.appendChild(b); thread.appendChild(row);
    scrollDown();
    return row;
  }

  function showSuggestions(list) {
    sugs.innerHTML = "";
    (list || []).slice(0, 4).forEach(function (s) {
      var b = el("button", null, s); b.type = "button"; b.onclick = function () { ask(s); }; sugs.appendChild(b);
    });
  }

  var STARTERS = [
    ["How much will a year at Otago cost me?", "Fees plus living costs"],
    ["When are the Semester 1 2027 exams?", "Exam periods and dates"],
    ["Compare Carrington and Aquinas", "Side-by-side college fees"],
    ["Am I eligible to apply?", "Age, IELTS and qualifications"]
  ];
  function renderWelcome() {
    var w = el("div", "welcome");
    w.appendChild(el("h1", null, "What would you like to know?"));
    w.appendChild(el("p", null, "Ask about fees, exam dates, colleges, the library, IT or how to apply to the University of Otago."));
    var grid = el("div", "starters");
    STARTERS.forEach(function (s) {
      var b = el("button"); b.type = "button"; b.appendChild(document.createTextNode(s[0]));
      b.appendChild(el("small", null, s[1])); b.onclick = function () { ask(s[0]); }; grid.appendChild(b);
    });
    w.appendChild(grid); thread.appendChild(w);
  }

  // ---- asking ---------------------------------------------------------
  var busy = false;
  function ask(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    busy = true; sendBtn.disabled = true;
    var wel = thread.querySelector(".welcome"); if (wel) wel.remove();
    addUser(text); log.push({ role: "user", text: text }); save();
    input.value = ""; autosize(); sugs.innerHTML = "";

    var typing = el("div", "msg bot"), av = el("div", "avatar"), tb = el("div", "bubble");
    av.innerHTML = MARK; var dots = el("span", "typing"); dots.setAttribute("aria-label", "AskOtago is typing");
    dots.innerHTML = "<i></i><i></i><i></i>"; tb.appendChild(dots); typing.appendChild(av); typing.appendChild(tb);
    thread.appendChild(typing); scrollDown();

    fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sid: sid, message: text }) })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        typing.remove();
        if (!res.ok) { addBot({ answer: res.j.error || "Something went wrong. Try again." }, { plain: true }).querySelector(".body").classList.add("error"); return; }
        var m = res.j; m.role = "bot"; addBot(m); log.push(m); save(); showSuggestions(m.suggestions);
      })
      .catch(function () {
        typing.remove();
        var r = addBot({ answer: "Can't reach the AskOtago server. Check your connection and send your question again." }, { plain: true });
        r.querySelector(".body").classList.add("error");
      })
      .then(function () { busy = false; sendBtn.disabled = false; if (matchMedia("(pointer:fine)").matches) input.focus(); });
  }

  // ---- composer -------------------------------------------------------
  function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 140) + "px"; }
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  form.addEventListener("submit", function (e) { e.preventDefault(); ask(input.value); });

  // ---- sidebar --------------------------------------------------------
  var side = $("side"), scrim = $("scrim"), menuBtn = $("menuBtn");
  function drawer(open) {
    side.classList.toggle("open", open); scrim.hidden = !open; menuBtn.setAttribute("aria-expanded", open);
  }
  menuBtn.onclick = function () { drawer(!side.classList.contains("open")); };
  scrim.onclick = function () { drawer(false); };
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") drawer(false); });
  Array.prototype.forEach.call(document.querySelectorAll("[data-ask]"), function (b) {
    b.onclick = function () { drawer(false); ask(b.getAttribute("data-ask")); };
  });
  $("exportBtn").onclick = function (e) { e.preventDefault(); location.href = "/api/export?sid=" + encodeURIComponent(sid); };
  $("newChat").onclick = function () {
    fetch("/api/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sid: sid }) }).catch(function () {});
    log = []; save(); thread.innerHTML = ""; sugs.innerHTML = ""; renderWelcome(); drawer(false);
  };
  $("theme").onclick = function () {
    var root = document.documentElement, dark = root.dataset.theme === "dark";
    root.dataset.theme = dark ? "light" : "dark"; store("localStorage", "askotago-theme", root.dataset.theme);
  };

  function days(n) { return n + (n === 1 ? " day" : " days"); }
  fetch("/api/status").then(function (r) { return r.json(); }).then(function (s) {
    var kd = $("kd"); kd.innerHTML = "";
    function item(label, big, sub) {
      var d = el("div", "item"); d.appendChild(el("small", null, label)); d.appendChild(el("b", null, big)); d.appendChild(el("span", null, sub)); kd.appendChild(d);
    }
    var k = s.keydates;
    if (k.exam) item("Next exams · " + k.exam.label, k.exam.days_until > 0 ? days(k.exam.days_until) : "On now", k.exam.start + " – " + k.exam.end);
    if (k.deadline) item("Application deadline · " + k.deadline.label, days(k.deadline.days_until), k.deadline.date);
    if (!kd.children.length) kd.appendChild(el("p", "muted", "No upcoming dates in the database."));
  }).catch(function () {});

  // ---- boot: restore log, or welcome, or auto-ask ?q= -------------
  var q = new URLSearchParams(location.search).get("q");
  if (log.length) {
    log.forEach(function (h) { if (h.role === "user") addUser(h.text); else addBot(h); });
    var last = log[log.length - 1]; if (last && last.role === "bot") showSuggestions(last.suggestions);
  } else {
    renderWelcome();
  }
  if (q) { window.history.replaceState(null, "", "/chat"); ask(q); }
  else if (matchMedia("(pointer:fine)").matches) input.focus();
  scrollDown(true);
})();

"""Tests for the web layer (run: python test_server.py)."""
import server

app = server.app
c = app.test_client()
SID = "testsession12345"
fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


check("landing page loads", b"AskOtago" in c.get("/").data)
landing = c.get("/").data
check("landing has map + directions", b"openstreetmap.org/export/embed.html" in landing and b"-45.864732" in landing)
check("landing has scroll script", b"/static/landing.js" in landing)
check("landing has real campus photo", b"campus-01.jpg" in landing)
check("chat page loads", c.get("/chat").status_code == 200)
check("manifest served", c.get("/manifest.webmanifest").status_code == 200)
check("healthz", c.get("/healthz").get_json()["status"] == "ok")
check("keydates", "exam" in c.get("/api/keydates").get_json())

r = c.post("/api/chat", json={"sid": SID, "message": "Compare Carrington and Aquinas"}).get_json()
check("compare returns table", r["compare"] and r["compare"][0]["total"] == 23701)
r = c.post("/api/chat", json={"sid": SID, "message": "How much will a year at Otago cost me?"}).get_json()
check("year cost card", r["year_cost"]["grand_min"] == 45701)
check("fact lines are readable text", all("(" not in f.split()[0] for f in r["facts"]))
r = c.post("/api/chat", json={"sid": SID, "message": "Is today in an exam period?"}).get_json()
check("exam answer", r["answer"].startswith(("No", "Yes")))

check("empty message rejected", c.post("/api/chat", json={"sid": SID, "message": "  "}).status_code == 400)
check("long message rejected", c.post("/api/chat", json={"sid": SID, "message": "x" * 501}).status_code == 400)
check("bad sid rejected", c.post("/api/chat", json={"sid": "../x", "message": "hi"}).status_code == 400)
check("feedback saved", c.post("/api/feedback", json={"sid": SID, "id": 0, "vote": "up"}).status_code == 200)
check("feedback bad id", c.post("/api/feedback", json={"sid": SID, "id": 99, "vote": "up"}).status_code == 400)
exp = c.get(f"/api/export?sid={SID}")
check("export has chat + feedback", b"Carrington" in exp.data and b"helpful" in exp.data)
check("reset", c.post("/api/reset", json={"sid": SID}).status_code == 200)
for _ in range(25):
    last = c.post("/api/chat", json={"sid": "ratelimit-sid-1", "message": "hello"})
check("rate limit kicks in", last.status_code == 429)

print("\nAll web tests passed." if not fails else f"\n{fails} FAILED")
raise SystemExit(1 if fails else 0)

"""FastAPI Embedded Telegram Mini App (Dark Obsidian CBT Exam UI) + Health/Leaderboard API."""

from __future__ import annotations

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

import config
from database import db
from question_engine import engine

app = FastAPI(title="EGO NEET & JEE Auto Quiz WebApp", version="1.0.0")


class SubmitPayload(BaseModel):
    user_id: int = 0
    stream: str = "NEET"
    subject: str = "ALL"
    correct: int = 0
    wrong: int = 0
    skipped: int = 0
    time_taken_sec: int = 0


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "bot": db.get_bot_name(),
        "questions": engine.get_counts(),
        "stats": db.get_bot_stats(),
    }


@app.get("/api/questions")
def api_questions(
    stream: str = Query("BOTH"),
    subject: str = Query("ALL"),
    count: int = Query(10, ge=1, le=30),
) -> JSONResponse:
    items = engine.sample(count=count, stream=stream, subject=subject)
    return JSONResponse({"count": len(items), "questions": items})


@app.get("/api/leaderboard")
def api_leaderboard(limit: int = Query(15, ge=1, le=50)) -> JSONResponse:
    return JSONResponse({"leaderboard": db.get_global_leaderboard(limit=limit)})


@app.post("/api/submit")
def api_submit(payload: SubmitPayload) -> JSONResponse:
    if payload.user_id:
        db.upsert_user(payload.user_id, "", "WebApp Aspirant")
        test_id = db.save_mock_test(
            user_id=payload.user_id,
            stream=payload.stream,
            subject=payload.subject,
            chapter="WebApp CBT",
            total_questions=payload.correct + payload.wrong + payload.skipped,
            correct=payload.correct,
            wrong=payload.wrong,
            skipped=payload.skipped,
            time_taken_sec=payload.time_taken_sec,
            details=[],
        )
        return JSONResponse({"saved": True, "test_id": test_id})
    return JSONResponse({"saved": False})


@app.get("/", response_class=HTMLResponse)
def webapp_home() -> str:
    bot_name = db.get_bot_name()
    counts = engine.get_counts()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{bot_name} — CBT Mock Portal</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {{
    --bg: #070b14; --card: #111827; --border: #1f2937;
    --accent: #3b82f6; --amber: #f59e0b; --green: #10b981; --red: #ef4444;
    --text: #f8fafc; --muted: #94a3b8;
  }}
  * {{ box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif; }}
  body {{ margin: 0; background: var(--bg); color: var(--text); padding: 16px; }}
  .wrap {{ max-width: 720px; margin: 0 auto; }}
  .hero {{ background: linear-gradient(135deg, #0f172a, #1e293b); border: 1px solid var(--border);
           border-radius: 16px; padding: 18px; margin-bottom: 16px; }}
  .badge {{ display: inline-block; background: rgba(59,130,246,.18); color: #93c5fd;
            padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
  h1 {{ margin: 8px 0 4px; font-size: 20px; }}
  p.sub {{ margin: 0; color: var(--muted); font-size: 13px; }}
  .controls {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; margin: 14px 0; }}
  select, button {{ width: 100%; padding: 11px 12px; border-radius: 10px; border: 1px solid var(--border);
                    background: var(--card); color: var(--text); font-size: 14px; font-weight: 600; }}
  button.primary {{ background: var(--accent); border-color: var(--accent); cursor: pointer; }}
  button.primary:hover {{ filter: brightness(1.08); }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 16px; margin-bottom: 14px; }}
  .meta {{ display: flex; justify-content: space-between; color: var(--muted); font-size: 12px; margin-bottom: 8px; }}
  .qtext {{ font-size: 15.5px; line-height: 1.5; margin-bottom: 14px; font-weight: 500; }}
  .opt {{ display: block; width: 100%; text-align: left; margin-bottom: 8px; padding: 12px;
          border-radius: 10px; background: #0b1220; border: 1px solid var(--border);
          color: var(--text); cursor: pointer; font-size: 14px; }}
  .opt.correct {{ border-color: var(--green); background: rgba(16,185,129,.16); }}
  .opt.wrong {{ border-color: var(--red); background: rgba(239,68,68,.16); }}
  .expl {{ margin-top: 10px; padding: 10px 12px; border-radius: 10px; background: rgba(245,158,11,.12);
           border: 1px solid rgba(245,158,11,.35); font-size: 13px; color: #fde68a; display: none; }}
  .stats {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-top: 12px; }}
  .stat {{ background: #0b1220; border: 1px solid var(--border); border-radius: 10px; padding: 10px; text-align: center; }}
  .stat b {{ display: block; font-size: 18px; color: var(--amber); }}
  .stat span {{ font-size: 11px; color: var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <span class="badge">NTA +4 / -1 CBT ENGINE • {counts['Total']} QUESTIONS</span>
    <h1>{bot_name}</h1>
    <p class="sub">Physics • Chemistry • Biology (NEET) • Mathematics (JEE)</p>
    <div class="controls">
      <select id="stream">
        <option value="NEET">NEET (PCB)</option>
        <option value="JEE">JEE (PCM)</option>
        <option value="BOTH" selected>NEET + JEE</option>
      </select>
      <select id="subject">
        <option value="ALL">All Subjects</option>
        <option value="Biology">Biology</option>
        <option value="Chemistry">Chemistry</option>
        <option value="Physics">Physics</option>
        <option value="Mathematics">Mathematics</option>
      </select>
      <button class="primary" onclick="startQuiz()">Start 10-Q CBT</button>
    </div>
  </div>

  <div id="quizBox" style="display:none;" class="card">
    <div class="meta">
      <span id="qMeta">Subject</span>
      <span id="qCounter">1 / 10</span>
    </div>
    <div id="qText" class="qtext"></div>
    <div id="opts"></div>
    <div id="expl" class="expl"></div>
    <button id="nextBtn" class="primary" style="margin-top:12px;display:none;" onclick="nextQuestion()">Next Question →</button>
  </div>

  <div id="resultBox" style="display:none;" class="card">
    <h2 style="margin-top:0;">🏆 CBT Score Card</h2>
    <div class="stats">
      <div class="stat"><b id="rScore">0</b><span>NTA Score</span></div>
      <div class="stat"><b id="rCorrect" style="color:var(--green)">0</b><span>Correct (+4)</span></div>
      <div class="stat"><b id="rWrong" style="color:var(--red)">0</b><span>Wrong (-1)</span></div>
      <div class="stat"><b id="rAcc">0%</b><span>Accuracy</span></div>
    </div>
    <button class="primary" style="margin-top:14px;" onclick="startQuiz()">Practice Again</button>
  </div>
</div>

<script>
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) tg.expand();
let qs = [], idx = 0, correct = 0, wrong = 0, startTime = 0, locked = false;

async function startQuiz() {{
  const stream = document.getElementById('stream').value;
  const subject = document.getElementById('subject').value;
  const res = await fetch(`/api/questions?stream=${{stream}}&subject=${{subject}}&count=10`);
  const data = await res.json();
  qs = data.questions || [];
  if (!qs.length) {{ alert('No questions found for this filter.'); return; }}
  idx = 0; correct = 0; wrong = 0; startTime = Date.now();
  document.getElementById('resultBox').style.display = 'none';
  document.getElementById('quizBox').style.display = 'block';
  renderQ();
}}

function renderQ() {{
  locked = false;
  const q = qs[idx];
  document.getElementById('qMeta').innerText = `${{q.subject}} • ${{q.chapter}} ${{q.year ? '['+q.year+']' : ''}}`;
  document.getElementById('qCounter').innerText = `${{idx + 1}} / ${{qs.length}}`;
  document.getElementById('qText').innerText = q.question;
  document.getElementById('expl').style.display = 'none';
  document.getElementById('nextBtn').style.display = 'none';
  const optsEl = document.getElementById('opts');
  optsEl.innerHTML = '';
  const labels = ['A', 'B', 'C', 'D'];
  q.options.forEach((opt, i) => {{
    const btn = document.createElement('button');
    btn.className = 'opt';
    btn.innerText = `${{labels[i]}}) ${{opt}}`;
    btn.onclick = () => choose(i, btn);
    optsEl.appendChild(btn);
  }});
}}

function choose(i, btn) {{
  if (locked) return;
  locked = true;
  const q = qs[idx];
  const buttons = document.querySelectorAll('.opt');
  buttons[q.correct_index].classList.add('correct');
  if (i === q.correct_index) {{ correct++; }}
  else {{ wrong++; btn.classList.add('wrong'); }}
  const expl = document.getElementById('expl');
  expl.innerText = '💡 ' + (q.explanation || 'NCERT Verified Answer.');
  expl.style.display = 'block';
  document.getElementById('nextBtn').style.display = 'block';
}}

async function nextQuestion() {{
  idx++;
  if (idx < qs.length) {{ renderQ(); return; }}
  document.getElementById('quizBox').style.display = 'none';
  document.getElementById('resultBox').style.display = 'block';
  const score = correct * 4 - wrong;
  const acc = qs.length ? Math.round((correct / qs.length) * 100) : 0;
  document.getElementById('rScore').innerText = `${{score}} / ${{qs.length * 4}}`;
  document.getElementById('rCorrect').innerText = correct;
  document.getElementById('rWrong').innerText = wrong;
  document.getElementById('rAcc').innerText = `${{acc}}%`;
  const uid = tg && tg.initDataUnsafe && tg.initDataUnsafe.user ? tg.initDataUnsafe.user.id : 0;
  if (uid) {{
    await fetch('/api/submit', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{
        user_id: uid,
        stream: document.getElementById('stream').value,
        subject: document.getElementById('subject').value,
        correct, wrong, skipped: 0,
        time_taken_sec: Math.round((Date.now() - startTime) / 1000)
      }})
    }});
  }}
}}
</script>
</body>
</html>"""

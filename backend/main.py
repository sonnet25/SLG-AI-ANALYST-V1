import asyncio, json, os, urllib.request, urllib.error
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

def env(k, d=""): return os.environ.get(k, d).strip()

def get_active_model(key):
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/models",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "SLG-AI/1.0"}
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        models = [m["id"] for m in json.loads(r.read().decode()).get("data", [])]
    skip = ("whisper", "tts", "guard", "orpheus")
    chats = [m for m in models if not any(s in m.lower() for s in skip)]
    for pref in ("llama", "qwen", "gpt", "deepseek", "gemma", "mixtral"):
        for m in chats:
            if pref in m.lower():
                return m
    return chats[0] if chats else env("GROQ_MODEL", "llama-3.3-70b-versatile")

def call_groq():
    key = env("GROQ_API_KEY", "demo")
    if not key or key == "demo":
        return {"ok": False, "error": "GROQ_API_KEY is still demo"}
    try:
        model = get_active_model(key)
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "Give a brief 2-line SMC/ICT market outlook for XAUUSD & EURUSD today."}],
            "max_tokens": 120
        }).encode()
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions", data=body,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "SLG-AI/1.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
            return {"ok": True, "model": model, "reply": data["choices"][0]["message"]["content"]}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {e.read().decode()[:200]}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def send_tg(chat_id, text):
    tok = env("TELEGRAM_BOT_TOKEN", "demo")
    if not tok or tok == "demo" or not chat_id or str(chat_id) == "0":
        return {"sent": False, "reason": "Telegram token or chat_id not set"}
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return {"sent": True, "result": json.loads(r.read().decode()).get("ok", False)}
    except Exception as e:
        return {"sent": False, "reason": str(e)}

async def home(request):
    groq_ok = env("GROQ_API_KEY", "demo") not in ("", "demo")
    tg_ok = env("TELEGRAM_BOT_TOKEN", "demo") not in ("", "demo")
    ct_env = env("CTRADER_ENV", "demo").upper()
    html = f"""<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SLG AI Analyst V1.0</title><style>
body{{margin:0;font-family:system-ui,sans-serif;background:#0b1120;color:#e2e8f0;padding:20px}}
.card{{max-width:720px;margin:20px auto;background:#111827;border:1px solid #1f2937;border-radius:14px;padding:20px}}
h1{{color:#38bdf8;margin-top:0}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}}
.box{{background:#1e293b;padding:12px;border-radius:10px}} .lbl{{font-size:12px;color:#94a3b8}} .val{{font-size:17px;font-weight:700;margin-top:4px}}
.ok{{color:#34d399}} .warn{{color:#fbbf24}}
button{{background:#0284c7;color:#fff;border:none;padding:12px 18px;border-radius:8px;cursor:pointer;font-weight:600;width:100%;font-size:15px}}
pre{{background:#020617;padding:12px;border-radius:8px;overflow:auto;color:#38bdf8;white-space:pre-wrap}}
</style></head><body><div class="card">
<h1>SLG AI Analyst V1.0</h1>
<div class="grid">
  <div class="box"><div class="lbl">Groq AI</div><div class="val {'ok' if groq_ok else 'warn'}">{'CONNECTED' if groq_ok else 'DEMO'}</div></div>
  <div class="box"><div class="lbl">Telegram Bot</div><div class="val {'ok' if tg_ok else 'warn'}">{'CONNECTED' if tg_ok else 'DEMO'}</div></div>
  <div class="box"><div class="lbl">cTrader Mode</div><div class="val">{ct_env}</div></div>
</div>
<button onclick="out.textContent='Running Groq AI & Telegram...';fetch('/api/analyze').then(r=>r.json()).then(d=>out.textContent=JSON.stringify(d,null,2))">Run Live Groq AI & Send Telegram</button>
<pre id="out">Click button to test live Groq AI + Telegram...</pre>
</div></body></html>"""
    return HTMLResponse(html)

async def health(request): return JSONResponse({"status": "ok"})

async def analyze(request):
    ai = await asyncio.to_thread(call_groq)
    cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
    tg = await asyncio.to_thread(send_tg, cid, f"🤖 SLG AI ({ai.get('model','')}):\n{ai.get('reply', ai.get('error', ''))}") if ai.get("ok") else {"sent": False}
    return JSONResponse({"groq_ai": ai, "telegram": tg})

async def tg_webhook(request):
    try:
        data = await request.json()
        msg = data.get("message") or {}
        cid = (msg.get("chat") or {}).get("id")
        txt = (msg.get("text") or "").strip()
        if cid and txt.startswith("/start"):
            await asyncio.to_thread(send_tg, cid, f"✅ SLG AI Analyst V1.0 Connected!\nYour Chat ID: {cid}\nSend /analyze for live AI outlook.")
        elif cid and txt.startswith("/analyze"):
            ai = await asyncio.to_thread(call_groq)
            await asyncio.to_thread(send_tg, cid, f"🤖 SLG AI:\n{ai.get('reply', ai.get('error', ''))}")
    except Exception:
        pass
    return JSONResponse({"ok": True})

app = Starlette(
    routes=[Route("/", home), Route("/health", health), Route("/api/analyze", analyze), Route("/telegram/webhook", tg_webhook, methods=["POST"])],
    middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])]
)

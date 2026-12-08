import asyncio, json, os, time, urllib.request, urllib.error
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
            if pref in m.lower(): return m
    return chats[0] if chats else env("GROQ_MODEL", "llama-3.3-70b-versatile")

def call_groq():
    key = env("GROQ_API_KEY", "demo")
    if not key or key == "demo":
        return {"ok": False, "error": "GROQ_API_KEY is still demo"}
    try:
        model = get_active_model(key)
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "Give a crisp 2-line SMC/ICT trade idea for XAUUSD today (bias + key level)."}],
            "max_tokens": 110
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

def tg_api(method, payload):
    tok = env("TELEGRAM_BOT_TOKEN", "demo")
    if not tok or tok == "demo":
        return {"ok": False, "reason": "Telegram token not set"}
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"ok": False, "reason": str(e)}

def send_signal_card(chat_id, ai_text, model=""):
    if not chat_id or str(chat_id) == "0":
        return {"sent": False, "reason": "chat_id not set"}
    sig_id = int(time.time()) % 100000
    msg = (
        f"🚨 SLG AI TRADE SIGNAL #{sig_id}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📊 Pair: XAUUSD (Gold) | 15m/1H\n"
        f"📈 Direction: BUY (SMC Setup)\n"
        f"🎯 R:R Target: 1 : 3.0 | Risk: 0.5%\n"
        f"🧠 AI ({model}):\n{ai_text}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"⏳ Status: PENDING YOUR APPROVAL"
    )
    markup = {"inline_keyboard": [[
        {"text": "✅ APPROVE", "callback_data": f"APPROVE:{sig_id}"},
        {"text": "❌ REJECT", "callback_data": f"REJECT:{sig_id}"}
    ]]}
    res = tg_api("sendMessage", {"chat_id": chat_id, "text": msg, "reply_markup": markup})
    return {"sent": res.get("ok", False), "result": res}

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
<button onclick="out.textContent='Sending Signal Card to Telegram...';fetch('/api/analyze').then(r=>r.json()).then(d=>out.textContent=JSON.stringify(d,null,2))">Send Signal Card (Approve/Reject) to Telegram</button>
<pre id="out">Click button to test live Groq AI + Telegram Approve/Reject Card...</pre>
</div></body></html>"""
    return HTMLResponse(html)

async def health(request): return JSONResponse({"status": "ok"})

async def analyze(request):
    ai = await asyncio.to_thread(call_groq)
    cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
    tg = await asyncio.to_thread(send_signal_card, cid, ai.get("reply", ai.get("error", "")), ai.get("model", "")) if ai.get("ok") else {"sent": False}
    return JSONResponse({"groq_ai": ai, "telegram": tg})

async def tg_webhook(request):
    try:
        data = await request.json()
        if "callback_query" in data:
            cq = data["callback_query"]
            action, sig_id = (cq.get("data") or "REJECT:0").split(":", 1)
            msg = cq.get("message") or {}
            cid, mid = (msg.get("chat") or {}).get("id"), msg.get("message_id")
            old_txt = (msg.get("text") or "").replace("⏳ Status: PENDING YOUR APPROVAL", "").strip()
            badge = f"✅ APPROVED (#{sig_id}) — Ready for cTrader {env('CTRADER_ENV','demo').upper()}" if action == "APPROVE" else f"❌ REJECTED (#{sig_id}) — Trade Cancelled"
            await asyncio.to_thread(tg_api, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": badge})
            await asyncio.to_thread(tg_api, "editMessageText", {"chat_id": cid, "message_id": mid, "text": f"{old_txt}\n\n{badge}"})
            return JSONResponse({"ok": True})
        msg = data.get("message") or {}
        cid = (msg.get("chat") or {}).get("id")
        txt = (msg.get("text") or "").strip()
        if cid and txt.startswith("/start"):
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"✅ SLG AI Analyst V1.0 Connected!\nYour Chat ID: {cid}\nSend /analyze to get a live Signal Card with Approve/Reject buttons."})
        elif cid and txt.startswith("/analyze"):
            ai = await asyncio.to_thread(call_groq)
            await asyncio.to_thread(send_signal_card, cid, ai.get("reply", ai.get("error", "")), ai.get("model", ""))
    except Exception:
        pass
    return JSONResponse({"ok": True})

app = Starlette(
    routes=[Route("/", home), Route("/health", health), Route("/api/analyze", analyze), Route("/telegram/webhook", tg_webhook, methods=["POST"])],
    middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])]
)

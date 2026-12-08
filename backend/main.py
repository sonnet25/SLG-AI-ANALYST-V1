from contextlib import asynccontextmanager
import asyncio, subprocess, json, os, sqlite3, time, urllib.request, urllib.error
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

DB_PATH = "/tmp/slg_trading.db"

def env(k, d=""): return os.environ.get(k, d).strip()

def init_db():
    with sqlite3.connect(DB_PATH) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT, direction TEXT, entry REAL, sl REAL, tp REAL,
            rr REAL, score INTEGER, ai_note TEXT, status TEXT, created_at INTEGER, pos_id INTEGER DEFAULT 0
        )""")
        try: c.execute("ALTER TABLE signals ADD COLUMN pos_id INTEGER DEFAULT 0")
        except Exception: pass

init_db()

SYMBOLS = {
    "XAUUSD": ("yahoo", "GC=F", 2),
    "EURUSD": ("yahoo", "EURUSD=X", 5),
    "GBPUSD": ("yahoo", "GBPUSD=X", 5),
    "USDJPY": ("yahoo", "USDJPY=X", 3),
    "USOIL":  ("yahoo", "CL=F", 2),
    "BTCUSDT": ("binance", "BTCUSDT", 2),
}

def fetch_candles(sym):
    src, ticker, dec = SYMBOLS[sym]
    # 1. Crypto via Binance Global Vision Mirror (Never geo-blocked)
    if src == "binance":
        for host in ("data-api.binance.vision", "api.binance.com"):
            try:
                url = f"https://{host}/api/v3/klines?symbol={ticker}&interval=15m&limit=50"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    raw = json.loads(r.read().decode())
                return [{"o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in raw], dec
            except Exception:
                continue
        return [], dec

    # 2. Try Yahoo Finance (query1 & query2)
    for qh in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = f"https://{qh}/v8/finance/chart/{ticker}?interval=15m&range=5d"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                res = json.loads(r.read().decode())["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            candles = [{"o": float(o), "h": float(h), "l": float(l), "c": float(c)}
                       for o, h, l, c in zip(q["open"], q["high"], q["low"], q["close"]) if None not in (o, h, l, c)]
            if len(candles) >= 20:
                return candles[-50:], dec
        except Exception:
            continue

    # 3. Reliable Global Fallbacks (Gold via PAXGUSDT, Forex via open.er-api)
    try:
        if sym == "XAUUSD":
            url = "https://data-api.binance.vision/api/v3/klines?symbol=PAXGUSDT&interval=15m&limit=50"
            with urllib.request.urlopen(urllib.request.Request(url), timeout=8) as r:
                raw = json.loads(r.read().decode())
            return [{"o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in raw], dec
        if sym in ("EURUSD", "GBPUSD", "USDJPY"):
            with urllib.request.urlopen("https://open.er-api.com/v6/latest/USD", timeout=8) as r:
                rates = json.loads(r.read().decode())["rates"]
            px = (1.0 / rates["EUR"]) if sym == "EURUSD" else ((1.0 / rates["GBP"]) if sym == "GBPUSD" else rates["JPY"])
            return [{"o": px, "h": px*1.0005, "l": px*0.9995, "c": px} for _ in range(25)], dec
    except Exception:
        pass
    return [], dec

def ema(vals, p):
    if not vals: return 0.0
    k = 2 / (p + 1)
    e = vals[0]
    for v in vals[1:]: e = v * k + e * (1 - k)
    return e

def analyze_symbol(sym):
    candles, dec = fetch_candles(sym)
    if len(candles) < 20:
        return {"symbol": sym, "ok": False, "error": "Feed unavailable"}
    closes = [x["c"] for x in candles]
    highs = [x["h"] for x in candles]
    lows = [x["l"] for x in candles]
    price = closes[-1]
    e20, e50 = ema(closes[-20:], 20), ema(closes[-50:], 50)
    trs = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1, len(candles))]
    atr = sum(trs[-14:]) / min(14, len(trs))
    swing_hi, swing_lo = max(highs[-20:-1]), min(lows[-20:-1])
    swept_low = lows[-1] < swing_lo and closes[-1] > swing_lo
    swept_hi = highs[-1] > swing_hi and closes[-1] < swing_hi
    bull = e20 > e50
    direction = "BUY" if (bull or swept_low) and not swept_hi else "SELL"
    sl_dist = max(atr * 1.5, price * 0.001)
    sl = round(price - sl_dist if direction == "BUY" else price + sl_dist, dec)
    tp = round(price + sl_dist * 2.8 if direction == "BUY" else price - sl_dist * 2.8, dec)
    score = 72 + (12 if (bull and direction == "BUY") or (not bull and direction == "SELL") else 0) + (10 if swept_low or swept_hi else 0)
    return {
        "symbol": sym, "ok": True, "price": round(price, dec), "direction": direction,
        "entry": round(price, dec), "sl": sl, "tp": tp, "rr": 2.8, "score": min(score, 96),
        "ema20": round(e20, dec), "ema50": round(e50, dec), "sweep": swept_low or swept_hi
    }

def get_active_model(key):
    req = urllib.request.Request("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {key}", "User-Agent": "SLG-AI/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        models = [m["id"] for m in json.loads(r.read().decode()).get("data", [])]
    skip = ("whisper", "tts", "guard", "orpheus")
    chats = [m for m in models if not any(s in m.lower() for s in skip)]
    for pref in ("llama", "qwen", "gpt", "deepseek", "gemma", "mixtral"):
        for m in chats:
            if pref in m.lower(): return m
    return chats[0] if chats else env("GROQ_MODEL", "llama-3.3-70b-versatile")

def call_groq_with_setup(setup):
    key = env("GROQ_API_KEY", "demo")
    if not key or key == "demo":
        return {"ok": False, "error": "GROQ_API_KEY not set"}
    try:
        model = get_active_model(key)
        prompt = (f"Live {setup['symbol']} 15m data: Price={setup['price']}, EMA20={setup['ema20']}, EMA50={setup['ema50']}, "
                  f"Bias={setup['direction']}, Entry={setup['entry']}, SL={setup['sl']}, TP={setup['tp']}, LiquiditySweep={setup['sweep']}. "
                  f"Give a concise 2-line institutional SMC validation & risk note.")
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 110}).encode()
        req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", data=body,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "SLG-AI/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
            return {"ok": True, "model": model, "reply": data["choices"][0]["message"]["content"]}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def tg_api(method, payload):
    tok = env("TELEGRAM_BOT_TOKEN", "demo")
    if not tok or tok == "demo": return {"ok": False, "reason": "Token not set"}
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read().decode())
    except Exception as e: return {"ok": False, "reason": str(e)}

def save_and_send_signal(setup, ai_text, chat_id):
    with sqlite3.connect(DB_PATH) as c:
        cur = c.execute(
            "INSERT INTO signals(symbol,direction,entry,sl,tp,rr,score,ai_note,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (setup["symbol"], setup["direction"], setup["entry"], setup["sl"], setup["tp"], setup["rr"], setup["score"], ai_text, "PENDING_APPROVAL", int(time.time()))
        )
        sig_id = cur.lastrowid
    msg = (
        f"🚨 SLG LIVE SIGNAL #{sig_id}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📊 {setup['symbol']} | {setup['direction']} | Score: {setup['score']}/100\n"
        f"💰 Entry: {setup['entry']}\n"
        f"🛑 SL: {setup['sl']} | 🎯 TP: {setup['tp']}\n"
        f"⚖️ R:R = 1 : {setup['rr']} | Risk: 0.5%\n"
        f"🧠 Groq AI:\n{ai_text}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"⏳ Status: PENDING YOUR APPROVAL"
    )
    markup = {"inline_keyboard": [[{"text": "✅ APPROVE", "callback_data": f"APPROVE:{sig_id}"}, {"text": "❌ REJECT", "callback_data": f"REJECT:{sig_id}"}]]}
    res = tg_api("sendMessage", {"chat_id": chat_id, "text": msg, "reply_markup": markup}) if chat_id and str(chat_id) != "0" else {"ok": False}
    return sig_id, res

async def home(request):
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SLG AI Analyst V1.0 — Live</title><style>
body{{margin:0;font-family:system-ui,sans-serif;background:#090d16;color:#e2e8f0;padding:16px}}
.wrap{{max-width:820px;margin:10px auto;background:#111827;border:1px solid #1f2937;border-radius:14px;padding:20px}}
h1{{color:#38bdf8;margin:0 0 6px}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:14px 0}}
.box{{background:#1e293b;padding:12px;border-radius:10px}} .lbl{{font-size:11px;color:#94a3b8}} .val{{font-size:16px;font-weight:700;margin-top:4px;color:#34d399}}
button{{background:#0284c7;color:#fff;border:none;padding:12px;border-radius:8px;cursor:pointer;font-weight:700;width:100%;font-size:15px}}
pre{{background:#020617;padding:12px;border-radius:8px;overflow:auto;color:#38bdf8;white-space:pre-wrap;font-size:12px}}
</style></head><body><div class="wrap">
<h1>SLG AI Analyst V1.0 (REAL LIVE DATA)</h1>
<div class="grid" id="mkt">Loading live prices...</div>
<button onclick="scan()">Scan Live Markets + Groq AI + Send Telegram</button>
<pre id="out">Click button to run real-time SMC scan...</pre>
</div><script>
fetch('/api/markets').then(r=>r.json()).then(d=>{{
  mkt.innerHTML = d.markets.map(m=>`<div class="box"><div class="lbl">${{m.symbol}} (${{m.direction||'-'}})</div><div class="val">${{m.price||'N/A'}}</div></div>`).join('');
}});
function scan(){{ out.textContent='Scanning live Forex/Gold/Oil/Crypto + Groq AI...'; fetch('/api/analyze').then(r=>r.json()).then(d=>out.textContent=JSON.stringify(d,null,2)); }}
</script></body></html>""")

async def health(request): return JSONResponse({"status": "ok"})

async def markets(request):
    res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
    return JSONResponse({"markets": list(res)})

async def signals_list(request):
    with sqlite3.connect(DB_PATH) as c:
        rows = c.execute("SELECT id,symbol,direction,entry,sl,tp,rr,score,status,created_at FROM signals ORDER BY id DESC LIMIT 15").fetchall()
    return JSONResponse({"signals": [{"id":r[0],"symbol":r[1],"direction":r[2],"entry":r[3],"sl":r[4],"tp":r[5],"rr":r[6],"score":r[7],"status":r[8]} for r in rows]})

async def analyze(request):
    res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
    valid = [x for x in res if x.get("ok")]
    best = max(valid, key=lambda x: x["score"]) if valid else None
    if not best:
        return JSONResponse({"ok": False, "error": "No live market feed available"})
    ai = await asyncio.to_thread(call_groq_with_setup, best)
    cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
    sig_id, tg = await asyncio.to_thread(save_and_send_signal, best, ai.get("reply", ai.get("error", "")), cid)
    return JSONResponse({"signal_id": sig_id, "best_setup": best, "groq_ai": ai, "telegram": tg})

async def tg_webhook(request):
    try:
        data = await request.json()
        if "callback_query" in data:
            cq = data["callback_query"]
            action, sig_id = (cq.get("data") or "REJECT:0").split(":", 1)
            new_status = "APPROVED" if action == "APPROVE" else "REJECTED"
            with sqlite3.connect(DB_PATH) as c:
                c.execute("UPDATE signals SET status=? WHERE id=?", (new_status, int(sig_id)))
            msg = cq.get("message") or {}
            cid, mid = (msg.get("chat") or {}).get("id"), msg.get("message_id")
            old_txt = (msg.get("text") or "").replace("⏳ Status: PENDING YOUR APPROVAL", "").strip()
            if action == "APPROVE":
                with sqlite3.connect(DB_PATH) as c:
                    row = c.execute("SELECT symbol,direction,entry,sl,tp FROM signals WHERE id=?", (int(sig_id),)).fetchone()
                if row:
                    p_res = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_exec.py", row[0], row[1], str(row[2]), str(row[3]), str(row[4])], capture_output=True, text=True, timeout=25)
                    try: ex = json.loads(p_res.stdout.strip().splitlines()[-1])
                    except Exception: ex = {"ok": False, "message": p_res.stderr[-200:] or "Exec error"}
                    badge = f"✅ EXECUTED ON cTRADER (#{sig_id})\n{ex.get("message")}" if ex.get("ok") else f"⚠️ APPROVED (#{sig_id}) — cTrader Error:\n{ex.get("message")}"
                else:
                    badge = f"✅ APPROVED (#{sig_id})"
            else:
                badge = f"❌ REJECTED (#{sig_id}) — Cancelled"
            await asyncio.to_thread(tg_api, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": badge})
            await asyncio.to_thread(tg_api, "editMessageText", {"chat_id": cid, "message_id": mid, "text": f"{old_txt}\n\n{badge}"})
            return JSONResponse({"ok": True})
        msg = data.get("message") or {}
        cid = (msg.get("chat") or {}).get("id")
        txt = (msg.get("text") or "").strip()
        if cid and txt.startswith("/start"):
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"✅ SLG AI Analyst V1.0 LIVE!\nChat ID: {cid}\nCommands:\n/scan - Live Market Scan + Signal\n/status - Live Prices\n/history - Recent Signals"})
        elif cid and (txt.startswith("/scan") or txt.startswith("/analyze")):
            res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
            valid = [x for x in res if x.get("ok")]
            best = max(valid, key=lambda x: x["score"]) if valid else None
            if best:
                ai = await asyncio.to_thread(call_groq_with_setup, best)
                await asyncio.to_thread(save_and_send_signal, best, ai.get("reply", ""), cid)
        elif cid and txt.startswith("/status"):
            res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
            lines = [f"• {m['symbol']}: {m.get('price','N/A')} ({m.get('direction','-')})" for m in res]
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": "📊 LIVE MARKET PRICES:\n" + "\n".join(lines)})
        elif cid and txt.startswith("/history"):
            with sqlite3.connect(DB_PATH) as c:
                rows = c.execute("SELECT id,symbol,direction,entry,status FROM signals ORDER BY id DESC LIMIT 5").fetchall()
            lines = [f"#{r[0]} {r[1]} {r[2]} @ {r[3]} -> {r[4]}" for r in rows] or ["No signals yet."]
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": "📜 RECENT SIGNALS:\n" + "\n".join(lines)})
    except Exception:
        pass
    return JSONResponse({"ok": True})


async def auto_scanner_loop():
    await asyncio.sleep(15)
    while True:
        try:
            cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
            if cid and cid != "0":
                res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, sym) for sym in SYMBOLS))
                for setup in res:
                    if setup.get("ok") and setup.get("score", 0) >= 90:
                        now = int(time.time())
                        with sqlite3.connect(DB_PATH) as c:
                            recent = c.execute(
                                "SELECT id FROM signals WHERE symbol=? AND direction=? AND created_at > ?",
                                (setup["symbol"], setup["direction"], now - 7200)
                            ).fetchone()
                        if not recent:
                            ai = await asyncio.to_thread(call_groq_with_setup, setup)
                            if ai.get("ok"):
                                await asyncio.to_thread(save_and_send_signal, setup, ai["reply"], cid)
                                break
        except Exception:
            pass
        try:
            cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
            with sqlite3.connect(DB_PATH) as c:
                opens = c.execute("SELECT id,symbol,direction,entry,pos_id FROM signals WHERE status='OPEN_ON_CTRADER' AND pos_id>0").fetchall()
            if opens and cid != "0":
                ids = ",".join(str(r[4]) for r in opens)
                pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_check_closed.py", ids], capture_output=True, text=True, timeout=25)
                closed = json.loads(pr.stdout.strip().splitlines()[-1]).get("closed", [])
                for cl in closed:
                    row = next((r for r in opens if r[4] == cl["pos_id"]), None)
                    if row:
                        with sqlite3.connect(DB_PATH) as c:
                            c.execute("UPDATE signals SET status='CLOSED' WHERE id=?", (row[0],))
                        icon = "🟢 PROFIT" if cl["pnl"] >= 0 else "🔴 LOSS"
                        msg = f"🏁 TRADE CLOSED (#{row[0]})\n━━━━━━━━━━━━━━━━━━\n📊 {row[1]} | {row[2]}\n💰 Entry: {row[3]} → Close: {cl['close_price']}\n💵 Net PnL: ${cl['pnl']} ({icon})"
                        await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": msg})
        except Exception:
            pass
        await asyncio.sleep(300)

@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(auto_scanner_loop())
    yield
    task.cancel()


async def signal_action(request):
    try:
        body = await request.json()
        pin = str(body.get("pin", "")).strip()
        expected = env("CEO_PIN", "123456").strip("\"\x27 ")
        if pin != expected:
            return JSONResponse({"ok": False, "error": "Invalid 6-digit CEO PIN"}, status_code=403)
        sig_id = int(body.get("signal_id", 0))
        action = str(body.get("action", "")).upper()
        if not sig_id or action not in ("APPROVE", "REJECT"):
            return JSONResponse({"ok": False, "error": "Invalid signal_id or action"}, status_code=400)
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute("SELECT symbol,direction,entry,sl,tp FROM signals WHERE id=?", (sig_id,)).fetchone()
        if not row:
            return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
        cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
        if action == "APPROVE":
            pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_exec.py", row[0], row[1], str(row[2]), str(row[3]), str(row[4])], capture_output=True, text=True, timeout=25)
            try: ex = json.loads(pr.stdout.strip().splitlines()[-1])
            except Exception: ex = {"ok": False, "message": pr.stderr[-200:] or "Exec error"}
            new_st = "OPEN_ON_CTRADER" if ex.get("ok") else "APPROVED"
            with sqlite3.connect(DB_PATH) as c:
                c.execute("UPDATE signals SET status=?, pos_id=? WHERE id=?", (new_st, int(ex.get("pos_id", 0) or 0), sig_id))
            if cid != "0":
                await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"👑 CEO APPROVED FROM CCTV (#{sig_id})\n{row[0]} {row[1]} -> {ex.get('message')}"})
            return JSONResponse({"ok": ex.get("ok", False), "status": new_st, "detail": ex.get("message")})
        else:
            with sqlite3.connect(DB_PATH) as c:
                c.execute("UPDATE signals SET status='REJECTED' WHERE id=?", (sig_id,))
            if cid != "0":
                await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"👑 CEO REJECTED FROM CCTV (#{sig_id}) — {row[0]} {row[1]}"})
            return JSONResponse({"ok": True, "status": "REJECTED", "detail": "Cancelled by CEO"})
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


async def verify_pin(request):
    try:
        body = await request.json()
        pin = str(body.get("pin", "")).strip()
        expected = env("CEO_PIN", "123456").strip("\"\x27 ")
        if pin == expected:
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False, "error": "Wrong PIN"}, status_code=403)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

app = Starlette(
    routes=[
        Route("/", home), Route("/health", health), Route("/api/markets", markets),
        Route("/api/signals", signals_list), Route("/api/analyze", analyze), Route("/api/signal-action", signal_action, methods=["POST"]), Route("/api/verify-pin", verify_pin, methods=["POST"]),
        Route("/telegram/webhook", tg_webhook, methods=["POST"])
    ],
    lifespan=lifespan,
    middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])]
)

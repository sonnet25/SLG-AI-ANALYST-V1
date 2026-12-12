from contextlib import asynccontextmanager
from datetime import datetime, timezone
import asyncio, json, os, sqlite3, subprocess, time, urllib.request, urllib.error
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

DB_PATH = "/tmp/slg_trading.db"
MKT_CACHE = {"ts": 0, "data": []}
ENGINE = {
    "phase": "SCANNING", "detail": "Intraday (1H) Engine Scanning...",
    "last_scan": 0, "next_scan": 0, "best_symbol": "-", "best_score": 0,
    "ai_verdict": "Waiting for valid intraday A+ setup..."
}

def env(k, d=""): return os.environ.get(k, d).strip()

def init_db():
    with sqlite3.connect(DB_PATH) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, direction TEXT,
            entry REAL, sl REAL, tp REAL, rr REAL, score INTEGER, ai_note TEXT,
            status TEXT, created_at INTEGER, pos_id INTEGER DEFAULT 0, tg_msg_id INTEGER DEFAULT 0
        )""")
init_db()

CRYPTO_SYMS = ["BTCUSDT", "SOLUSDT", "ADAUSDT", "BNBUSDT"]
SYMBOLS = {
    "XAUUSD": ("yahoo", "GC=F", 2, 4.0),
    "EURUSD": ("yahoo", "EURUSD=X", 5, 0.0020),
    "GBPUSD": ("yahoo", "GBPUSD=X", 5, 0.0025),
    "USDJPY": ("yahoo", "USDJPY=X", 3, 0.30),
    "USOIL":  ("yahoo", "CL=F", 2, 0.45),
    "BTCUSDT": ("binance", "BTCUSDT", 2, 350.0),
    "SOLUSDT": ("binance", "SOLUSDT", 2, 2.5),
    "ADAUSDT": ("binance", "ADAUSDT", 4, 0.015),
    "BNBUSDT": ("binance", "BNBUSDT", 2, 10.0),
}

def is_forex_weekend():
    now = datetime.now(timezone.utc)
    wd, hr = now.weekday(), now.hour
    return wd == 5 or (wd == 4 and hr >= 22) or (wd == 6 and hr < 22)

def fetch_candles(sym, interval="1h"):
    src, ticker, dec, _ = SYMBOLS[sym]
    if src == "binance":
        for host in ("data-api.binance.vision", "api.binance.com"):
            try:
                url = f"https://{host}/api/v3/klines?symbol={ticker}&interval={interval}&limit=60"
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
                    raw = json.loads(r.read().decode())
                return [{"o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in raw], dec
            except Exception: continue
        return [], dec
    for qh in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = f"https://{qh}/v8/finance/chart/{ticker}?interval=1h&range=1mo"
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
                res = json.loads(r.read().decode())["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            candles = [{"o": float(o), "h": float(h), "l": float(l), "c": float(c)}
                       for o, h, l, c in zip(q["open"], q["high"], q["low"], q["close"]) if None not in (o, h, l, c)]
            if len(candles) >= 25: return candles[-60:], dec
        except Exception: continue
    return [], dec

def ema(vals, p):
    if not vals: return 0.0
    k = 2 / (p + 1); e = vals[0]
    for v in vals[1:]: e = v * k + e * (1 - k)
    return e

def calc_rsi(closes, p=14):
    if len(closes) < p + 1: return 50.0
    gains = [max(closes[i]-closes[i-1], 0) for i in range(-p, 0)]
    losses = [max(closes[i-1]-closes[i], 0) for i in range(-p, 0)]
    ag, al = sum(gains)/p, sum(losses)/p
    return 100.0 if al == 0 else round(100 - (100 / (1 + ag / al)), 1)

def analyze_symbol(sym):
    _, _, dec, min_sl = SYMBOLS[sym]
    candles, _ = fetch_candles(sym, "1h")
    if len(candles) < 30: return {"symbol": sym, "ok": False, "error": "Feed unavailable"}
    closes, highs, lows = [x["c"] for x in candles], [x["h"] for x in candles], [x["l"] for x in candles]
    price, e20, e50, rsi = closes[-1], ema(closes[-20:], 20), ema(closes[-50:], 50), calc_rsi(closes, 14)
    trs = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1, len(candles))]
    atr = sum(trs[-14:]) / min(14, len(trs))
    swing_hi, swing_lo = max(highs[-24:-1]), min(lows[-24:-1])
    swept_low, swept_hi = lows[-1] < swing_lo and closes[-1] > swing_lo, highs[-1] > swing_hi and closes[-1] < swing_hi
    bull = e20 > e50
    direction = "BUY" if (bull or swept_low) and not swept_hi else "SELL"
    sl_dist = max(atr * 1.6, min_sl)
    sl = round(price - sl_dist if direction == "BUY" else price + sl_dist, dec)
    tp = round(price + sl_dist * 2.8 if direction == "BUY" else price - sl_dist * 2.8, dec)
    trend_ok = (bull and direction == "BUY") or (not bull and direction == "SELL")
    rsi_ok = (direction == "BUY" and 40 <= rsi <= 68) or (direction == "SELL" and 32 <= rsi <= 60)
    score = 60 + (15 if trend_ok else 0) + (10 if rsi_ok else 0) + (12 if (swept_low or swept_hi) else 0)
    return {"symbol": sym, "ok": True, "price": round(price, dec), "direction": direction,
            "entry": round(price, dec), "sl": sl, "tp": tp, "rr": 2.8, "score": min(score, 97),
            "ema20": round(e20, dec), "ema50": round(e50, dec), "rsi": rsi, "sweep": swept_low or swept_hi}

def get_active_model(key):
    req = urllib.request.Request("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {key}", "User-Agent": "SLG-AI/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        models = [m["id"] for m in json.loads(r.read().decode()).get("data", [])]
    chats = [m for m in models if not any(s in m.lower() for s in ("whisper", "tts", "guard", "orpheus"))]
    for pref in ("llama", "qwen", "gpt", "deepseek", "gemma", "mixtral"):
        for m in chats:
            if pref in m.lower(): return m
    return chats[0] if chats else env("GROQ_MODEL", "llama-3.3-70b-versatile")

def call_groq_with_setup(setup):
    key = env("GROQ_API_KEY", "demo")
    if not key or key == "demo": return {"ok": False, "error": "GROQ_API_KEY not set"}
    try:
        model = get_active_model(key)
        prompt = f"Intraday 1H {setup['symbol']}: Price={setup['price']}, Bias={setup['direction']}, SL={setup['sl']}, TP={setup['tp']}. Give 2-line SMC validation."
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 110}).encode()
        req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", data=body,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "SLG-AI/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return {"ok": True, "model": model, "reply": json.loads(r.read().decode())["choices"][0]["message"]["content"]}
    except Exception as e: return {"ok": False, "error": str(e)}

def tg_api(method, payload):
    tok = env("TELEGRAM_BOT_TOKEN", "demo")
    if not tok or tok == "demo": return {"ok": False}
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}", data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read().decode())
    except Exception as e: return {"ok": False, "reason": str(e)}

def save_and_send_signal(setup, ai_text, chat_id):
    with sqlite3.connect(DB_PATH) as c:
        sig_id = c.execute("INSERT INTO signals(symbol,direction,entry,sl,tp,rr,score,ai_note,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (setup["symbol"], setup["direction"], setup["entry"], setup["sl"], setup["tp"], setup["rr"], setup["score"], ai_text, "PENDING_APPROVAL", int(time.time()))).lastrowid
    line = "\u2501" * 18
    fee = (f"\u2696\ufe0f R:R = 1:{setup['rr']} | Spot Fee: 0.20% | Net TP: +{round(abs(setup['tp']-setup['entry'])/setup['entry']*100 - 0.20, 2)}%\n"
           if setup["symbol"] in CRYPTO_SYMS else f"\u2696\ufe0f R:R = 1:{setup['rr']} | Min Target: $5-$10+\n")
    msg = (f"\U0001f6a8 SLG INTRADAY SIGNAL #{sig_id}\n{line}\n\U0001f4ca {setup['symbol']} (1H) | {setup['direction']} | Score: {setup['score']}/100\n"
           f"\U0001f4b0 Entry: {setup['entry']}\n\U0001f6d1 SL: {setup['sl']} | \U0001f3af TP: {setup['tp']}\n{fee}\U0001f9e0 Groq AI:\n{ai_text}\n{line}\n\u23f3 Valid 60m | PENDING APPROVAL")
    markup = {"inline_keyboard": [[{"text": "\u2705 APPROVE", "callback_data": f"APPROVE:{sig_id}"}, {"text": "\u274c REJECT", "callback_data": f"REJECT:{sig_id}"}]]}
    res = tg_api("sendMessage", {"chat_id": chat_id, "text": msg, "reply_markup": markup}) if chat_id and str(chat_id) != "0" else {"ok": False}
    if res.get("ok") and res.get("result", {}).get("message_id"):
        with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET tg_msg_id=? WHERE id=?", (res["result"]["message_id"], sig_id))
    return sig_id, res

async def validate_pending_signals(cid):
    now = int(time.time())
    with sqlite3.connect(DB_PATH) as c:
        pendings = c.execute("SELECT id,symbol,direction,entry,sl,tp,created_at,tg_msg_id FROM signals WHERE status='PENDING_APPROVAL'").fetchall()
    for sid, sym, dir_, entry, sl, tp, cat, mid in pendings:
        reason = "Expired (60 mins passed)" if now - cat > 3600 else None
        if not reason:
            st = await asyncio.to_thread(analyze_symbol, sym)
            if st.get("ok"):
                px = st["price"]
                if (dir_ == "BUY" and px <= sl) or (dir_ == "SELL" and px >= sl): reason = f"SL invalidated before entry ({px})"
                elif abs(px - entry) > abs(tp - entry)*0.55 and ((dir_=="BUY" and px>entry) or (dir_=="SELL" and px<entry)): reason = f"Entry missed ({px})"
        if reason:
            with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='INVALIDATED' WHERE id=?", (sid,))
            ENGINE["phase"], ENGINE["detail"] = "RETURNED_TO_GROQUE", f"Setup #{sid} Invalidated"
            if cid != "0":
                if mid: await asyncio.to_thread(tg_api, "editMessageReplyMarkup", {"chat_id": cid, "message_id": mid, "reply_markup": {"inline_keyboard": []}})
                await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"\u26a0\ufe0f SETUP INVALIDATED (#{sid})\n{sym} | {dir_}\nEntry: {entry} | SL: {sl} | TP: {tp}\n\u274c {reason}"})

async def auto_scanner_loop():
    await asyncio.sleep(25)
    while True:
        now, wknd = int(time.time()), is_forex_weekend()
        active_syms = CRYPTO_SYMS if wknd else list(SYMBOLS.keys())
        ENGINE.update({"phase": "SCANNING", "last_scan": now, "next_scan": now + 120,
                       "detail": "WEEKEND MODE: Scanning BTC, SOL, ADA & BNB 24/7..." if wknd else "Intraday (1H) Scanning..."})
        cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
        try:
            await validate_pending_signals(cid)
            res = list(await asyncio.gather(*(asyncio.to_thread(analyze_symbol, sym) for sym in active_syms)))
            MKT_CACHE["data"], MKT_CACHE["ts"] = res, now
            valid = [x for x in res if x.get("ok")]
            if valid:
                best = max(valid, key=lambda x: x["score"])
                ENGINE["best_symbol"], ENGINE["best_score"] = f"{best['symbol']} ({best['direction']})", best["score"]
                if best["score"] >= 85 and cid != "0":
                    with sqlite3.connect(DB_PATH) as c:
                        dup = c.execute("SELECT id FROM signals WHERE symbol=? AND (status IN ('PENDING_APPROVAL','OPEN_ON_CTRADER') OR (direction=? AND created_at>?))",
                                        (best["symbol"], best["direction"], now - 14400)).fetchone()
                    if not dup:
                        ENGINE["phase"] = "TRANSFER_TO_BOT"
                        ai = await asyncio.to_thread(call_groq_with_setup, best)
                        if ai.get("ok"):
                            ENGINE["ai_verdict"] = ai["reply"]
                            await asyncio.to_thread(save_and_send_signal, best, ai["reply"], cid)
        except Exception: pass
        await asyncio.sleep(120)

@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(auto_scanner_loop()); yield; task.cancel()

async def home(r): return JSONResponse({"status": "ok", "weekend_mode": is_forex_weekend(), "engine": ENGINE})
async def health(r): return JSONResponse({"status": "ok"})
async def engine_state(r): return JSONResponse({"engine": ENGINE, "weekend_mode": is_forex_weekend(), "server_time": int(time.time())})

async def markets(r):
    now = int(time.time())
    if MKT_CACHE["data"] and now - MKT_CACHE["ts"] < 45:
        return JSONResponse({"markets": MKT_CACHE["data"], "weekend_mode": is_forex_weekend()})
    syms = CRYPTO_SYMS if is_forex_weekend() else list(SYMBOLS.keys())
    res = list(await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in syms)))
    MKT_CACHE["data"], MKT_CACHE["ts"] = res, now
    return JSONResponse({"markets": res, "weekend_mode": is_forex_weekend()})

async def signals_list(r):
    with sqlite3.connect(DB_PATH) as c:
        rows = c.execute("SELECT id,symbol,direction,entry,sl,tp,rr,score,status FROM signals ORDER BY id DESC LIMIT 15").fetchall()
    return JSONResponse({"signals": [{"id":x[0],"symbol":x[1],"direction":x[2],"entry":x[3],"sl":x[4],"tp":x[5],"rr":x[6],"score":x[7],"status":x[8]} for x in rows]})

async def open_positions(r):
    try: ct = json.loads((await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_positions.py"], capture_output=True, text=True, timeout=22)).stdout.strip().splitlines()[-1])
    except Exception as e: ct = {"ok": False, "positions": [], "error": str(e)}
    return JSONResponse({"ctrader_live": ct})

async def analyze(r):
    syms = CRYPTO_SYMS if is_forex_weekend() else list(SYMBOLS.keys())
    valid = [x for x in await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in syms)) if x.get("ok")]
    if not valid: return JSONResponse({"ok": False})
    best = max(valid, key=lambda x: x["score"]); ai = await asyncio.to_thread(call_groq_with_setup, best)
    sid, tg = await asyncio.to_thread(save_and_send_signal, best, ai.get("reply",""), env("TELEGRAM_AUTHORIZED_CHAT_ID","0"))
    return JSONResponse({"signal_id": sid, "best_setup": best, "groq_ai": ai, "telegram": tg})

async def signal_action(request):
    body = await request.json(); sid, act = int(body.get("signal_id",0)), str(body.get("action","")).upper()
    with sqlite3.connect(DB_PATH) as c: row = c.execute("SELECT symbol,direction,entry,sl,tp FROM signals WHERE id=?", (sid,)).fetchone()
    if not row: return JSONResponse({"ok": False}, status_code=404)
    if act == "APPROVE":
        pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_exec.py", row[0], row[1], str(row[2]), str(row[3]), str(row[4])], capture_output=True, text=True, timeout=25)
        ex = json.loads(pr.stdout.strip().splitlines()[-1])
        with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status=?, pos_id=? WHERE id=?", ("OPEN_ON_CTRADER" if ex.get("ok") else "EXEC_FAILED", int(ex.get("pos_id",0) or 0), sid))
        return JSONResponse(ex)
    with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='REJECTED' WHERE id=?", (sid,))
    return JSONResponse({"ok": True, "status": "REJECTED"})

async def tg_webhook(request):
    try:
        data = await request.json()
        if "callback_query" in data:
            cq = data["callback_query"]; act, sid = (cq.get("data") or "REJECT:0").split(":", 1)
            msg = cq.get("message") or {}; cid, mid = (msg.get("chat") or {}).get("id"), msg.get("message_id")
            with sqlite3.connect(DB_PATH) as c: row = c.execute("SELECT symbol,direction,entry,sl,tp FROM signals WHERE id=?", (int(sid),)).fetchone()
            if act == "APPROVE" and row:
                pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_exec.py", row[0], row[1], str(row[2]), str(row[3]), str(row[4])], capture_output=True, text=True, timeout=25)
                ex = json.loads(pr.stdout.strip().splitlines()[-1])
                with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status=?, pos_id=? WHERE id=?", ("OPEN_ON_CTRADER" if ex.get("ok") else "EXEC_FAILED", int(ex.get("pos_id",0) or 0), int(sid)))
                badge = f"\u2705 {ex.get('message')}" if ex.get("ok") else f"\U0001f504 {ex.get('message')}"
            else:
                with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='REJECTED' WHERE id=?", (int(sid),))
                badge = f"\u274c REJECTED (#{sid})"
            await asyncio.to_thread(tg_api, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": badge[:180]})
            await asyncio.to_thread(tg_api, "editMessageText", {"chat_id": cid, "message_id": mid, "text": (msg.get("text") or "") + f"\n\n{badge}"})
            return JSONResponse({"ok": True})
        msg = data.get("message") or {}; cid, txt = (msg.get("chat") or {}).get("id"), (msg.get("text") or "").strip()
        if cid and txt.startswith("/start"): await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"\u2705 SLG Intraday AI LIVE! Chat ID: {cid}\n/scan | /status | /history"})
        elif cid and (txt.startswith("/scan") or txt.startswith("/analyze")):
            syms = CRYPTO_SYMS if is_forex_weekend() else list(SYMBOLS.keys())
            valid = [x for x in await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in syms)) if x.get("ok")]
            if valid:
                best = max(valid, key=lambda x: x["score"]); ai = await asyncio.to_thread(call_groq_with_setup, best)
                await asyncio.to_thread(save_and_send_signal, best, ai.get("reply",""), cid)
        elif cid and txt.startswith("/status"):
            syms = CRYPTO_SYMS if is_forex_weekend() else list(SYMBOLS.keys())
            res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in syms))
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": "\U0001f4ca LIVE 1H:\n" + "\n".join(f"{m['symbol']}: {m.get('price','N/A')}" for m in res)})
        elif cid and txt.startswith("/history"):
            with sqlite3.connect(DB_PATH) as c: rows = c.execute("SELECT id,symbol,direction,entry,status FROM signals ORDER BY id DESC LIMIT 5").fetchall()
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": "\n".join(f"#{r[0]} {r[1]} {r[2]} @ {r[3]} -> {r[4]}" for r in rows) or "No signals yet."})
    except Exception: pass
    return JSONResponse({"ok": True})

app = Starlette(lifespan=lifespan, routes=[
    Route("/", home), Route("/health", health), Route("/api/engine-state", engine_state),
    Route("/api/markets", markets), Route("/api/signals", signals_list), Route("/api/open-positions", open_positions),
    Route("/api/analyze", analyze), Route("/api/signal-action", signal_action, methods=["POST"]),
    Route("/telegram/webhook", tg_webhook, methods=["POST"])
], middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])])

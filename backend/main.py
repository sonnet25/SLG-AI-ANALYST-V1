from contextlib import asynccontextmanager
import asyncio, json, os, sqlite3, subprocess, time, urllib.request, urllib.error
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

DB_PATH = "/tmp/slg_trading.db"
MKT_CACHE = {"ts": 0, "data": []}
ENGINE = {
    "phase": "SCANNING",
    "detail": "Groque AI scanning live Forex, Gold, Oil & Crypto...",
    "last_scan": 0, "next_scan": 0,
    "best_symbol": "-", "best_score": 0,
    "ai_verdict": "Waiting for next scan..."
}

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

def fetch_candles(sym):
    src, ticker, dec, *_ = SYMBOLS[sym]
    if src == "binance":
        for host in ("data-api.binance.vision", "api.binance.com"):
            try:
                url = f"https://{host}/api/v3/klines?symbol={ticker}&interval=15m&limit=50"
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
                    raw = json.loads(r.read().decode())
                return [{"o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in raw], dec
            except Exception: continue
        return [], dec
    for qh in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = f"https://{qh}/v8/finance/chart/{ticker}?interval=15m&range=5d"
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
                res = json.loads(r.read().decode())["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            candles = [{"o": float(o), "h": float(h), "l": float(l), "c": float(c)}
                       for o, h, l, c in zip(q["open"], q["high"], q["low"], q["close"]) if None not in (o, h, l, c)]
            if len(candles) >= 20: return candles[-50:], dec
        except Exception: continue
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
    except Exception: pass
    return [], dec

def ema(vals, p):
    if not vals: return 0.0
    k = 2 / (p + 1); e = vals[0]
    for v in vals[1:]: e = v * k + e * (1 - k)
    return e

def analyze_symbol(sym):
    candles, dec = fetch_candles(sym)
    if len(candles) < 20: return {"symbol": sym, "ok": False, "error": "Feed unavailable"}
    closes, highs, lows = [x["c"] for x in candles], [x["h"] for x in candles], [x["l"] for x in candles]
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
    return {"symbol": sym, "ok": True, "price": round(price, dec), "direction": direction,
            "entry": round(price, dec), "sl": sl, "tp": tp, "rr": 2.8, "score": min(score, 96),
            "ema20": round(e20, dec), "ema50": round(e50, dec), "sweep": swept_low or swept_hi}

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
    if not key or key == "demo": return {"ok": False, "error": "GROQ_API_KEY not set"}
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
    except Exception as e: return {"ok": False, "error": str(e)}

def tg_api(method, payload):
    tok = env("TELEGRAM_BOT_TOKEN", "demo")
    if not tok or tok == "demo": return {"ok": False, "reason": "Token not set"}
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}", data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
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
    line = "\u2501" * 18
    msg = (
        f"\U0001f6a8 SLG LIVE SIGNAL #{sig_id}\n{line}\n"
        f"\U0001f4ca {setup['symbol']} | {setup['direction']} | Score: {setup['score']}/100\n"
        f"\U0001f4b0 Entry: {setup['entry']}\n"
        f"\U0001f6d1 SL: {setup['sl']} | \U0001f3af TP: {setup['tp']}\n"
        f"\u2696\ufe0f R:R = 1 : {setup['rr']} | Risk: 0.5%\n"
        f"\U0001f9e0 Groq AI:\n{ai_text}\n{line}\n"
        f"\u23f3 Status: PENDING YOUR APPROVAL"
    )
    markup = {"inline_keyboard": [[{"text": "\u2705 APPROVE", "callback_data": f"APPROVE:{sig_id}"}, {"text": "\u274c REJECT", "callback_data": f"REJECT:{sig_id}"}]]}
    res = tg_api("sendMessage", {"chat_id": chat_id, "text": msg, "reply_markup": markup}) if chat_id and str(chat_id) != "0" else {"ok": False}
    return sig_id, res

async def auto_scanner_loop():
    await asyncio.sleep(5)
    while True:
        now = int(time.time())
        ENGINE["phase"] = "SCANNING"
        ENGINE["last_scan"] = now
        ENGINE["next_scan"] = now + 60
        ENGINE["detail"] = "Groque AI scanning live Binance, Yahoo & FX candles..."
        try:
            res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, sym) for sym in SYMBOLS))
            valid = [x for x in res if x.get("ok")]
            if valid:
                best = max(valid, key=lambda x: x["score"])
                ENGINE["best_symbol"] = f"{best['symbol']} ({best['direction']})"
                ENGINE["best_score"] = best["score"]
                cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
                if best["score"] >= 84 and cid != "0":
                    with sqlite3.connect(DB_PATH) as c:
                        recent = c.execute("SELECT id FROM signals WHERE symbol=? AND direction=? AND created_at > ?",
                                           (best["symbol"], best["direction"], now - 3600)).fetchone()
                    if not recent:
                        ENGINE["phase"] = "TRANSFER_TO_BOT"
                        ENGINE["detail"] = f"Setup {best['symbol']} ({best['score']}/100) -> Groq AI -> Telegram Bot!"
                        ai = await asyncio.to_thread(call_groq_with_setup, best)
                        if ai.get("ok"):
                            ENGINE["ai_verdict"] = ai["reply"]
                            await asyncio.to_thread(save_and_send_signal, best, ai["reply"], cid)
            with sqlite3.connect(DB_PATH) as c:
                opens = c.execute("SELECT id,symbol,direction,entry,pos_id FROM signals WHERE status='OPEN_ON_CTRADER' AND pos_id>0").fetchall()
            if opens and env("TELEGRAM_AUTHORIZED_CHAT_ID", "0") != "0":
                ids = ",".join(str(r[4]) for r in opens)
                pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_check_closed.py", ids], capture_output=True, text=True, timeout=25)
                closed = json.loads(pr.stdout.strip().splitlines()[-1]).get("closed", [])
                for cl in closed:
                    row = next((r for r in opens if r[4] == cl["pos_id"]), None)
                    if row:
                        with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='CLOSED' WHERE id=?", (row[0],))
                        icon = "\U0001f7e2 PROFIT" if cl["pnl"] >= 0 else "\U0001f534 LOSS"
                        msg = f"\U0001f3c1 TRADE CLOSED (#{row[0]})\n" + "\u2501"*18 + f"\n\U0001f4ca {row[1]} | {row[2]}\n\U0001f4b0 Entry: {row[3]} -> Close: {cl['close_price']}\n\U0001f4b5 Net PnL: ${cl['pnl']} ({icon})"
                        await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": env("TELEGRAM_AUTHORIZED_CHAT_ID"), "text": msg})
        except Exception: pass
        await asyncio.sleep(60)

@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(auto_scanner_loop())
    yield
    task.cancel()

async def home(request): return JSONResponse({"status": "ok", "engine": ENGINE})
async def health(request): return JSONResponse({"status": "ok"})
async def engine_state(request): return JSONResponse({"engine": ENGINE, "server_time": int(time.time())})

async def markets(request):
    res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
    return JSONResponse({"markets": list(res)})

async def signals_list(request):
    with sqlite3.connect(DB_PATH) as c:
        rows = c.execute("SELECT id,symbol,direction,entry,sl,tp,rr,score,status,created_at FROM signals ORDER BY id DESC LIMIT 15").fetchall()
    return JSONResponse({"signals": [{"id":r[0],"symbol":r[1],"direction":r[2],"entry":r[3],"sl":r[4],"tp":r[5],"rr":r[6],"score":r[7],"status":r[8]} for r in rows]})

async def analyze(request):
    ENGINE["phase"] = "SCANNING"
    res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
    valid = [x for x in res if x.get("ok")]
    best = max(valid, key=lambda x: x["score"]) if valid else None
    if not best: return JSONResponse({"ok": False, "error": "No live feed"})
    ENGINE["phase"] = "TRANSFER_TO_BOT"
    ENGINE["detail"] = f"Manual Scan: {best['symbol']} {best['direction']} -> Telegram Bot"
    ai = await asyncio.to_thread(call_groq_with_setup, best)
    if ai.get("ok"): ENGINE["ai_verdict"] = ai["reply"]
    cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
    sig_id, tg = await asyncio.to_thread(save_and_send_signal, best, ai.get("reply", ai.get("error", "")), cid)
    return JSONResponse({"signal_id": sig_id, "best_setup": best, "groq_ai": ai, "telegram": tg})

async def signal_action(request):
    try:
        body = await request.json()
        sig_id = int(body.get("signal_id", 0))
        action = str(body.get("action", "")).upper()
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute("SELECT symbol,direction,entry,sl,tp FROM signals WHERE id=?", (sig_id,)).fetchone()
        if not row: return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
        cid = env("TELEGRAM_AUTHORIZED_CHAT_ID", "0")
        if action == "APPROVE":
            ENGINE["phase"] = "EXECUTING"
            ENGINE["detail"] = f"Telegram Bot executing #{sig_id} {row[0]} {row[1]} on cTrader..."
            pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_exec.py", row[0], row[1], str(row[2]), str(row[3]), str(row[4])], capture_output=True, text=True, timeout=25)
            try: ex = json.loads(pr.stdout.strip().splitlines()[-1])
            except Exception: ex = {"ok": False, "message": pr.stderr[-200:] or "Exec error"}
            new_st = "OPEN_ON_CTRADER" if ex.get("ok") else "EXEC_FAILED"
            ENGINE["phase"] = "EXECUTED" if ex.get("ok") else "RETURNED_TO_GROQUE"
            ENGINE["detail"] = f"cTrader Filled #{sig_id}" if ex.get("ok") else f"Broker Cancelled #{sig_id} -> Returned to Groque AI!"
            with sqlite3.connect(DB_PATH) as c:
                c.execute("UPDATE signals SET status=?, pos_id=? WHERE id=?", (new_st, int(ex.get("pos_id", 0) or 0), sig_id))
            if cid != "0": await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"\U0001f916 #{sig_id} {row[0]} -> {ex.get('message')}"})
            return JSONResponse({"ok": ex.get("ok", False), "status": new_st, "detail": ex.get("message")})
        else:
            ENGINE["phase"] = "RETURNED_TO_GROQUE"
            ENGINE["detail"] = f"Order #{sig_id} Rejected -> Returned to Groque AI!"
            with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='REJECTED' WHERE id=?", (sig_id,))
            if cid != "0": await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"\u274c REJECTED (#{sig_id}) -> Returned to Groque AI"})
            return JSONResponse({"ok": True, "status": "REJECTED"})
    except Exception as e: return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

async def tg_webhook(request):
    try:
        data = await request.json()
        if "callback_query" in data:
            cq = data["callback_query"]
            action, sig_id = (cq.get("data") or "REJECT:0").split(":", 1)
            msg = cq.get("message") or {}
            cid, mid = (msg.get("chat") or {}).get("id"), msg.get("message_id")
            old_txt = (msg.get("text") or "").replace("\u23f3 Status: PENDING YOUR APPROVAL", "").strip()
            if action == "APPROVE":
                ENGINE["phase"] = "EXECUTING"
                with sqlite3.connect(DB_PATH) as c:
                    row = c.execute("SELECT symbol,direction,entry,sl,tp FROM signals WHERE id=?", (int(sig_id),)).fetchone()
                if row:
                    pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_exec.py", row[0], row[1], str(row[2]), str(row[3]), str(row[4])], capture_output=True, text=True, timeout=25)
                    try: ex = json.loads(pr.stdout.strip().splitlines()[-1])
                    except Exception: ex = {"ok": False, "message": pr.stderr[-200:] or "Exec error"}
                    if ex.get("ok"):
                        ENGINE["phase"] = "EXECUTED"
                        ENGINE["detail"] = f"cTrader Executed #{sig_id} ({row[0]} {row[1]})"
                        with sqlite3.connect(DB_PATH) as c:
                            c.execute("UPDATE signals SET status='OPEN_ON_CTRADER', pos_id=? WHERE id=?", (int(ex.get("pos_id", 0) or 0), int(sig_id)))
                        badge = f"\u2705 EXECUTED ON cTRADER (#{sig_id})\n{ex.get('message')}"
                    else:
                        ENGINE["phase"] = "RETURNED_TO_GROQUE"
                        ENGINE["detail"] = f"Broker Rejected #{sig_id} -> Returned to Groque AI!"
                        with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='EXEC_FAILED' WHERE id=?", (int(sig_id),))
                        badge = f"\U0001f504 BROKER CANCELLED (#{sig_id}) -> RETURNED TO GROQUE\n{ex.get('message')}"
                else: badge = f"\u2705 APPROVED (#{sig_id})"
            else:
                ENGINE["phase"] = "RETURNED_TO_GROQUE"
                ENGINE["detail"] = f"CEO Rejected #{sig_id} -> Returned to Groque AI!"
                with sqlite3.connect(DB_PATH) as c: c.execute("UPDATE signals SET status='REJECTED' WHERE id=?", (int(sig_id),))
                badge = f"\u274c REJECTED (#{sig_id}) -> Returned to Groque AI"
            await asyncio.to_thread(tg_api, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": badge[:180]})
            await asyncio.to_thread(tg_api, "editMessageText", {"chat_id": cid, "message_id": mid, "text": f"{old_txt}\n\n{badge}"})
            return JSONResponse({"ok": True})
        msg = data.get("message") or {}
        cid, txt = (msg.get("chat") or {}).get("id"), (msg.get("text") or "").strip()
        if cid and txt.startswith("/start"):
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": f"\u2705 SLG AI Analyst V1.0 LIVE!\nChat ID: {cid}\n/scan | /status | /history"})
        elif cid and (txt.startswith("/scan") or txt.startswith("/analyze")):
            res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
            valid = [x for x in res if x.get("ok")]
            best = max(valid, key=lambda x: x["score"]) if valid else None
            if best:
                ai = await asyncio.to_thread(call_groq_with_setup, best)
                await asyncio.to_thread(save_and_send_signal, best, ai.get("reply", ""), cid)
        elif cid and txt.startswith("/status"):
            res = await asyncio.gather(*(asyncio.to_thread(analyze_symbol, s) for s in SYMBOLS))
            lines = [f"â€¢ {m['symbol']}: {m.get('price','N/A')} ({m.get('direction','-')})" for m in res]
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": "\U0001f4ca LIVE PRICES:\n" + "\n".join(lines)})
        elif cid and txt.startswith("/history"):
            with sqlite3.connect(DB_PATH) as c:
                rows = c.execute("SELECT id,symbol,direction,entry,status FROM signals ORDER BY id DESC LIMIT 5").fetchall()
            lines = [f"#{r[0]} {r[1]} {r[2]} @ {r[3]} -> {r[4]}" for r in rows] or ["No signals yet."]
            await asyncio.to_thread(tg_api, "sendMessage", {"chat_id": cid, "text": "\U0001f4dc RECENT:\n" + "\n".join(lines)})
    except Exception: pass
    return JSONResponse({"ok": True})


async def open_positions(request):
    try:
        pr = await asyncio.to_thread(subprocess.run, ["python3", "backend/ctrader_positions.py"], capture_output=True, text=True, timeout=22)
        ct = json.loads(pr.stdout.strip().splitlines()[-1])
    except Exception as e:
        ct = {"ok": False, "positions": [], "error": str(e)}
    with sqlite3.connect(DB_PATH) as c:
        rows = c.execute("SELECT id,symbol,direction,entry,sl,tp,status,pos_id FROM signals WHERE status IN ('OPEN_ON_CTRADER','PENDING_APPROVAL') ORDER BY id DESC LIMIT 10").fetchall()
    db_sig = [{"id":r[0],"symbol":r[1],"direction":r[2],"entry":r[3],"sl":r[4],"tp":r[5],"status":r[6],"pos_id":r[7]} for r in rows]
    return JSONResponse({"ctrader_live": ct, "tracked_signals": db_sig})

app = Starlette(
    lifespan=lifespan,
    routes=[
        Route("/", home), Route("/health", health), Route("/api/engine-state", engine_state),
        Route("/api/markets", markets), Route("/api/signals", signals_list), Route("/api/open-positions", open_positions),
        Route("/api/analyze", analyze), Route("/api/signal-action", signal_action, methods=["POST"]),
        Route("/telegram/webhook", tg_webhook, methods=["POST"])
    ],
    middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])]
)
import os
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SLG AI Analyst V1.0</title>
<style>
  body{margin:0;font-family:system-ui,sans-serif;background:#0b1120;color:#e2e8f0;padding:20px}
  .card{max-width:720px;margin:20px auto;background:#111827;border:1px solid #1f2937;border-radius:14px;padding:20px}
  h1{color:#38bdf8;margin-top:0} .badge{background:#065f46;color:#6ee7b7;padding:4px 10px;border-radius:99px;font-size:12px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}
  .box{background:#1e293b;padding:12px;border-radius:10px} .lbl{font-size:12px;color:#94a3b8} .val{font-size:18px;font-weight:700;margin-top:4px}
  button{background:#0284c7;color:#fff;border:none;padding:10px 16px;border-radius:8px;cursor:pointer;font-weight:600}
  pre{background:#020617;padding:12px;border-radius:8px;overflow:auto;color:#38bdf8}
</style>
</head>
<body>
<div class="card">
  <h1>SLG AI Analyst V1.0 <span class="badge">LIVE</span></h1>
  <p>Multi-Market AI Trading Intelligence (Forex • Gold • Oil • Crypto)</p>
  <div class="grid">
    <div class="box"><div class="lbl">Broker Mode</div><div class="val">cTrader Demo</div></div>
    <div class="box"><div class="lbl">AI Engine</div><div class="val">Groq Llama-3.3</div></div>
    <div class="box"><div class="lbl">Execution</div><div class="val">Telegram HITL</div></div>
  </div>
  <button onclick="fetch('/api/signals').then(r=>r.json()).then(d=>out.textContent=JSON.stringify(d,null,2))">Test Live API (/api/signals)</button>
  <pre id="out">Click button to test API...</pre>
</div>
</body></html>"""

async def home(request): return HTMLResponse(HTML_PAGE)
async def health(request): return JSONResponse({"status": "ok", "app": "SLG AI Analyst V1.0"})
async def signals(request): return JSONResponse({"signals": [
    {"symbol": "XAUUSD", "direction": "BUY", "rr": 3.0, "status": "PENDING_TELEGRAM_APPROVAL"},
    {"symbol": "EURUSD", "direction": "SELL", "rr": 2.6, "status": "SCANNING"}
]})

app = Starlette(routes=[Route("/", home), Route("/health", health), Route("/api/signals", signals)])

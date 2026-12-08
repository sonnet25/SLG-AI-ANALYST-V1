import json, os, sys, urllib.parse, urllib.request
from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq,
    ProtoOASymbolsListReq, ProtoOASymbolByIdReq, ProtoOANewOrderReq,
    ProtoOAErrorRes, ProtoOAExecutionEvent
)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAOrderType, ProtoOATradeSide
from twisted.internet import reactor

TOKEN_FILE = "/tmp/ctrader_tokens.json"

def load_tokens():
    at = os.environ.get("CTRADER_ACCESS_TOKEN", "").strip()
    rt = os.environ.get("CTRADER_REFRESH_TOKEN", "").strip()
    if os.path.exists(TOKEN_FILE):
        try:
            d = json.load(open(TOKEN_FILE))
            at = d.get("accessToken") or at
            rt = d.get("refreshToken") or rt
        except Exception:
            pass
    return at, rt

def refresh_tokens(cid, csec, rtok):
    if not rtok or "YOUR_" in rtok:
        return None, None, "No CTRADER_REFRESH_TOKEN set"
    qs = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rtok, "client_id": cid, "client_secret": csec})
    req = urllib.request.Request(f"https://openapi.ctrader.com/apps/token?{qs}", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            d = json.loads(r.read().decode())
        new_at = d.get("accessToken") or d.get("access_token")
        new_rt = d.get("refreshToken") or d.get("refresh_token") or rtok
        if new_at:
            json.dump({"accessToken": new_at, "refreshToken": new_rt}, open(TOKEN_FILE, "w"))
            return new_at, new_rt, None
        return None, None, f"Refresh failed: {d}"
    except Exception as e:
        return None, None, str(e)

def out(ok, msg, pos_id=0):
    print(json.dumps({"ok": ok, "message": msg, "pos_id": pos_id}))
    if reactor.running: reactor.stop()

def main():
    sym, side, entry, sl, tp = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5])
    cid = os.environ.get("CTRADER_CLIENT_ID", "").strip()
    csec = os.environ.get("CTRADER_CLIENT_SECRET", "").strip()
    acct = int(os.environ.get("CTRADER_ACCOUNT_ID", "0") or 0)
    env_mode = os.environ.get("CTRADER_ENV", "demo").strip().lower()
    tok, rtok = load_tokens()
    if not all([cid, csec, tok]) or acct == 0 or "YOUR_" in tok:
        return out(False, "Missing CTRADER_ACCESS_TOKEN or CTRADER_ACCOUNT_ID")

    host = EndPoints.PROTOBUF_LIVE_HOST if env_mode == "live" else EndPoints.PROTOBUF_DEMO_HOST
    client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)
    state = {"retried": False, "tok": tok, "rtok": rtok, "vol": 0}

    def on_err(failure): out(False, str(failure.getErrorMessage()))

    def on_order(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes):
            return out(False, f"{data.errorCode}: {data.description}")
        if isinstance(data, ProtoOAExecutionEvent):
            err_code = getattr(data, "errorCode", "")
            if err_code or data.executionType == 7:
                return out(False, f"cTrader Rejected ({data.executionType}): {err_code}")
            pos_id = data.position.positionId if data.HasField("position") else 0
            return out(True, f"FILLED! PosID: {pos_id} | Vol: {state['vol']} | {sym} {side}", pos_id)
        out(False, f"Unexpected response: {type(data).__name__}")

    def on_sym_detail(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes):
            return out(False, f"{data.errorCode}: {data.description}")
        s = data.symbol[0]
        state["vol"] = s.minVolume
        req = ProtoOANewOrderReq()
        req.ctidTraderAccountId = acct
        req.symbolId = s.symbolId
        req.orderType = ProtoOAOrderType.MARKET
        req.tradeSide = ProtoOATradeSide.BUY if side == "BUY" else ProtoOATradeSide.SELL
        req.volume = s.minVolume
        req.relativeStopLoss = max(1000, int(abs(entry - sl) * 100000))
        req.relativeTakeProfit = max(2500, int(abs(tp - entry) * 100000))
        client.send(req).addCallbacks(on_order, on_err)

    def on_symbols(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes):
            return out(False, f"{data.errorCode}: {data.description}")
        match = next((s for s in data.symbol if s.symbolName.upper() == sym.upper()), None)
        if not match: return out(False, f"Symbol {sym} not found on broker")
        req = ProtoOASymbolByIdReq()
        req.ctidTraderAccountId = acct
        req.symbolId.append(match.symbolId)
        client.send(req).addCallbacks(on_sym_detail, on_err)

    def send_symbols():
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = acct
        req.includeArchivedSymbols = False
        client.send(req).addCallbacks(on_symbols, on_err)

    def on_acct(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes):
            if not state["retried"] and "TOKEN" in str(data.errorCode).upper():
                state["retried"] = True
                new_at, new_rt, err = refresh_tokens(cid, csec, state["rtok"])
                if new_at:
                    state["tok"], state["rtok"] = new_at, new_rt
                    req = ProtoOAAccountAuthReq()
                    req.ctidTraderAccountId = acct
                    req.accessToken = new_at
                    return client.send(req).addCallbacks(on_acct, on_err)
                return out(False, f"Token expired & refresh failed: {err}")
            return out(False, f"{data.errorCode}: {data.description}")
        send_symbols()

    def on_app(res):
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = acct
        req.accessToken = state["tok"]
        client.send(req).addCallbacks(on_acct, on_err)

    def connected(c):
        req = ProtoOAApplicationAuthReq()
        req.clientId = cid
        req.clientSecret = csec
        c.send(req).addCallbacks(on_app, on_err)

    client.setConnectedCallback(connected)
    client.setDisconnectedCallback(lambda c, r: None)
    client.startService()
    reactor.callLater(22, lambda: out(False, "cTrader timeout"))
    reactor.run()

if __name__ == "__main__":
    main()

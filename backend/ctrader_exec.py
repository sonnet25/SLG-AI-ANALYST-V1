import json, os, sys
from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq,
    ProtoOASymbolsListReq, ProtoOANewOrderReq
)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAOrderType, ProtoOATradeSide
from twisted.internet import reactor

def out(ok, msg):
    print(json.dumps({"ok": ok, "message": msg}))
    if reactor.running: reactor.stop()

def main():
    sym, side, entry, sl, tp = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5])
    cid = os.environ.get("CTRADER_CLIENT_ID", "").strip()
    csec = os.environ.get("CTRADER_CLIENT_SECRET", "").strip()
    tok = os.environ.get("CTRADER_ACCESS_TOKEN", "").strip()
    acct = int(os.environ.get("CTRADER_ACCOUNT_ID", "0") or 0)
    env_mode = os.environ.get("CTRADER_ENV", "demo").strip().lower()
    if not all([cid, csec, tok]) or acct == 0 or "YOUR_" in tok:
        return out(False, "Missing CTRADER_ACCESS_TOKEN or CTRADER_ACCOUNT_ID in Render Environment")

    host = EndPoints.PROTOBUF_LIVE_HOST if env_mode == "live" else EndPoints.PROTOBUF_DEMO_HOST
    client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)

    def on_err(failure): out(False, str(failure.getErrorMessage()))

    def on_order(res):
        data = Protobuf.extract(res)
        out(True, f"Order Sent to cTrader {env_mode.upper()}! {sym} {side} | Resp: {getattr(data, 'order', 'OK')}")

    def on_symbols(res):
        data = Protobuf.extract(res)
        match = next((s for s in data.symbol if s.symbolName.upper() == sym.upper()), None)
        if not match: return out(False, f"Symbol {sym} not found on cTrader account")
        req = ProtoOANewOrderReq()
        req.ctidTraderAccountId = acct
        req.symbolId = match.symbolId
        req.orderType = ProtoOAOrderType.MARKET
        req.tradeSide = ProtoOATradeSide.BUY if side == "BUY" else ProtoOATradeSide.SELL
        req.volume = 100 if "XAU" in sym or "OIL" in sym else 100000
        req.relativeStopLoss = max(1000, int(abs(entry - sl) * 100000))
        req.relativeTakeProfit = max(2500, int(abs(tp - entry) * 100000))
        client.send(req).addCallbacks(on_order, on_err)

    def on_acct(res):
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = acct
        req.includeArchivedSymbols = False
        client.send(req).addCallbacks(on_symbols, on_err)

    def on_app(res):
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = acct
        req.accessToken = tok
        client.send(req).addCallbacks(on_acct, on_err)

    def connected(c):
        req = ProtoOAApplicationAuthReq()
        req.clientId = cid
        req.clientSecret = csec
        c.send(req).addCallbacks(on_app, on_err)

    client.setConnectedCallback(connected)
    client.setDisconnectedCallback(lambda c, r: None)
    client.startService()
    reactor.callLater(20, lambda: out(False, "cTrader timeout"))
    reactor.run()

if __name__ == "__main__":
    main()

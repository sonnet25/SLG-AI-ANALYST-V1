import json, os
from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq,
    ProtoOASymbolsListReq, ProtoOAReconcileReq, ProtoOAErrorRes
)
from twisted.internet import reactor

TOKEN_FILE = "/tmp/ctrader_tokens.json"

def load_tok():
    at = os.environ.get("CTRADER_ACCESS_TOKEN", "").strip()
    if os.path.exists(TOKEN_FILE):
        try: at = json.load(open(TOKEN_FILE)).get("accessToken") or at
        except Exception: pass
    return at

def out(ok, positions, err=""):
    print(json.dumps({"ok": ok, "positions": positions, "error": err}))
    if reactor.running: reactor.stop()

def main():
    cid = os.environ.get("CTRADER_CLIENT_ID", "").strip()
    csec = os.environ.get("CTRADER_CLIENT_SECRET", "").strip()
    tok = load_tok()
    acct = int(os.environ.get("CTRADER_ACCOUNT_ID", "0") or 0)
    env_mode = os.environ.get("CTRADER_ENV", "demo").strip().lower()
    if not all([cid, csec, tok]) or acct == 0:
        return out(False, [], "Missing cTrader credentials")

    host = EndPoints.PROTOBUF_LIVE_HOST if env_mode == "live" else EndPoints.PROTOBUF_DEMO_HOST
    client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)
    sym_map = {}

    def on_err(f): out(False, [], str(f.getErrorMessage()))

    def on_reconcile(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes):
            return out(False, [], f"{data.errorCode}: {data.description}")
        pos_list = []
        for p in data.position:
            td = p.tradeData
            pos_list.append({
                "position_id": p.positionId,
                "symbol": sym_map.get(td.symbolId, str(td.symbolId)),
                "side": "BUY" if td.tradeSide == 1 else "SELL",
                "volume": td.volume,
                "entry": p.price,
                "sl": getattr(p, "stopLoss", 0) or None,
                "tp": getattr(p, "takeProfit", 0) or None
            })
        out(True, pos_list)

    def on_symbols(res):
        data = Protobuf.extract(res)
        if not isinstance(data, ProtoOAErrorRes):
            for s in data.symbol: sym_map[s.symbolId] = s.symbolName
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = acct
        client.send(req).addCallbacks(on_reconcile, on_err)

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
    reactor.callLater(18, lambda: out(False, [], "cTrader timeout"))
    reactor.run()

if __name__ == "__main__":
    main()

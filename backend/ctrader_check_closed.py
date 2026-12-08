import json, os, sys, time
from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq,
    ProtoOAReconcileReq, ProtoOADealListReq, ProtoOAErrorRes
)
from twisted.internet import reactor

TOKEN_FILE = "/tmp/ctrader_tokens.json"

def load_tok():
    at = os.environ.get("CTRADER_ACCESS_TOKEN", "").strip()
    if os.path.exists(TOKEN_FILE):
        try: at = json.load(open(TOKEN_FILE)).get("accessToken") or at
        except Exception: pass
    return at

def out(closed):
    print(json.dumps({"closed": closed}))
    if reactor.running: reactor.stop()

def main():
    pos_ids = [int(x) for x in sys.argv[1].split(",") if x.strip().isdigit()]
    if not pos_ids: return out([])
    cid = os.environ.get("CTRADER_CLIENT_ID", "").strip()
    csec = os.environ.get("CTRADER_CLIENT_SECRET", "").strip()
    tok = load_tok()
    acct = int(os.environ.get("CTRADER_ACCOUNT_ID", "0") or 0)
    env_mode = os.environ.get("CTRADER_ENV", "demo").strip().lower()
    if not all([cid, csec, tok]) or acct == 0: return out([])

    host = EndPoints.PROTOBUF_LIVE_HOST if env_mode == "live" else EndPoints.PROTOBUF_DEMO_HOST
    client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)
    state = {"closed_ids": []}

    def on_err(f): out([])

    def on_deals(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes): return out([])
        results = []
        for pid in state["closed_ids"]:
            for d in reversed(data.deal):
                if d.positionId == pid and d.HasField("closePositionDetail"):
                    cpd = d.closePositionDetail
                    div = 10 ** (getattr(d, "moneyDigits", 2) or 2)
                    net = round((cpd.grossProfit + cpd.swap + cpd.commission) / div, 2)
                    results.append({"pos_id": pid, "close_price": d.executionPrice, "pnl": net})
                    break
        out(results)

    def on_reconcile(res):
        data = Protobuf.extract(res)
        if isinstance(data, ProtoOAErrorRes): return out([])
        open_ids = {p.positionId for p in data.position}
        state["closed_ids"] = [pid for pid in pos_ids if pid not in open_ids]
        if not state["closed_ids"]: return out([])
        now_ms = int(time.time() * 1000)
        req = ProtoOADealListReq()
        req.ctidTraderAccountId = acct
        req.fromTimestamp = now_ms - 7 * 86400 * 1000
        req.toTimestamp = now_ms
        req.maxRows = 100
        client.send(req).addCallbacks(on_deals, on_err)

    def on_acct(res):
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = acct
        client.send(req).addCallbacks(on_reconcile, on_err)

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
    reactor.callLater(20, lambda: out([]))
    reactor.run()

if __name__ == "__main__":
    main()

"""Stand-in TWS: speaks the ib_async 3.x protobuf wire protocol. State in state.json."""
import asyncio, calendar, importlib, json, math, os, random, struct, sys, time
from ib_async import _pb_msgids as M
from ib_async._server_versions import MIN_CLIENT_VER
P=lambda n: getattr(importlib.import_module(f"ib_async._pb.{n}_pb2"), n)
acct=sys.argv[1]; port=int(sys.argv[2]); st="state.json"
state=json.load(open(st)) if os.path.exists(st) else {"pos":{}, "oid":1}
CROSS=float(os.environ.get("CROSS_AT",0)); closes=[100-.2*i for i in range(1,16)]+[97+.3*i for i in range(1,9)]
ids={"AAPL":1,"SPY":2,"QQQ":3,"MSFT":4,"NVDA":5,"BTC":6,"ETH":7}
def log(*a): print(time.strftime("%H:%M:%S",time.gmtime()),*a,flush=True)
def price(sym,start):
    if sym!="NVDA" or not CROSS: return 100.,100
    i=int((start-CROSS)/300)+len(closes)-1
    return (100.,100) if i<0 else (closes[i],400 if i==len(closes)-1 else 100) if i<len(closes) else (99.5,100)
def con(sym):
    c=P("Contract")(); c.conId=ids[sym]; c.symbol=sym; c.secType="CRYPTO" if sym in("BTC","ETH") else "STK"
    c.exchange="PAXOS" if c.secType=="CRYPTO" else "SMART"; c.currency="USD"; c.localSymbol=sym; return c
async def client(r,w):
    def send(i,m): b=struct.pack(">I",i+200)+m.SerializeToString(); w.write(struct.pack(">I",len(b))+b)
    def pos(sym):
        p=P("Position")(); p.account=acct; p.contract.CopyFrom(con(sym)); q,a=state["pos"].get(sym,[0,0]); p.position=str(q); p.avgCost=a; send(61,p)
    try:
        await r.readexactly(4); n=struct.unpack(">I",await r.readexactly(4))[0]; await r.readexactly(n)
        b=f"{MIN_CLIENT_VER}\0now\0".encode(); w.write(struct.pack(">I",len(b))+b); log("client connected, account",acct)
        while True:
            n=struct.unpack(">I",await r.readexactly(4))[0]; b=await r.readexactly(n); mid=struct.unpack(">I",b[:4])[0]-200; b=b[4:]
            o=lambda name:(m:=P(name)(),m.ParseFromString(b))[0]
            if mid==71:
                m=P("NextValidId")(); m.orderId=state["oid"]; send(9,m); m=P("ManagedAccounts")(); m.accountsList=acct; send(15,m)
            elif mid==61:
                for s in state["pos"]: pos(s)
                send(62,P("PositionEnd")())
            elif mid in(5,16): send(53,P("OpenOrdersEnd")())
            elif mid==108: m=P('ConfigResponse')(); m.reqId=o('ConfigRequest').reqId; send(110,m)
            elif mid==99: send(102,P("CompletedOrdersEnd")())
            elif mid==6:
                m=P("AccountValue")(); m.key="NetLiquidation"; m.value="250000"; m.currency="USD"; m.accountName=acct; send(6,m)
                m=P("AccountDataEnd")(); m.accountName=acct; send(54,m)
            elif mid==76: m=P("AccountUpdateMultiEnd")(); m.reqId=o("AccountUpdatesMultiRequest").reqId; send(74,m)
            elif mid==7: m=P("ExecutionDetailsEnd")(); m.reqId=o("ExecutionRequest").reqId; send(55,m)
            elif mid==9:
                q=o("ContractDataRequest"); m=P("ContractData")(); m.reqId=q.reqId; m.contract.CopyFrom(con(q.contract.symbol)); m.contractDetails.minTick="0.01"; send(10,m)
                m=P("ContractDataEnd")(); m.reqId=q.reqId; send(52,m)
            elif mid==20:
                q=o("HistoricalDataRequest"); m=P("HistoricalData")(); m.reqId=q.reqId; now=time.time()-60*float(os.environ.get("DATA_DELAY_MIN",0)); last=int(now//300*300)
                for t in range(last-300*100,last+1,300):
                    c,v=price(q.contract.symbol,t); x=m.historicalDataBars.add(); x.date=str(t); x.open=x.high=x.low=x.close=c; x.volume=str(v); x.WAP=str(c); x.barCount=1
                if q.endDateTime:  # `tradebot history`: RTH random walk for the 30 days before it
                    del m.historicalDataBars[:]; stop=calendar.timegm(time.strptime(q.endDateTime,"%Y%m%d %H:%M:%S UTC"))
                    for t in range((stop-30*86400+299)//300*300,stop,300):
                        g=time.gmtime(t); mins=g.tm_hour*60+g.tm_min
                        if g.tm_wday>4 or not 870<=mins<1260: continue
                        c=100+5*math.sin(t/90000)+random.Random(t).gauss(0,.2)
                        x=m.historicalDataBars.add(); x.date=str(t); x.open=x.high=x.low=x.close=c; x.volume=str(100+t//300%7*40); x.WAP=str(c); x.barCount=1
                    log("HISTORY",q.contract.symbol,q.endDateTime,q.duration,len(m.historicalDataBars))
                send(17,m); m=P("HistoricalDataEnd")(); m.reqId=q.reqId; send(108,m)
            elif mid==4:
                m=P("OrderStatus")(); m.orderId=o("CancelOrderRequest").orderId; m.status="Cancelled"; m.filled="0"; m.clientId=17; send(3,m); log("CANCEL")
            elif mid==3:
                q=o("PlaceOrderRequest"); s=q.contract.symbol; a=q.order; sz=float(a.totalQuantity); sg=1 if a.action=="BUY" else -1
                if a.action==os.environ.get("NO_FILL"):
                    m=P("OrderStatus")(); m.orderId=q.orderId; m.status="Submitted"; m.filled="0"; m.remaining=str(sz); m.clientId=17; send(3,m); log("ORDER left unfilled",a.action,s); await w.drain(); continue
                have=state["pos"].get(s,[0,0])[0]+sg*sz; state["pos"][s]=[have,a.lmtPrice if have else 0]; state["oid"]=q.orderId+1
                json.dump(state,open(st,"w")); log("ORDER",a.action,sz,s,"@",round(a.lmtPrice,2),"-> position",have)
                m=P("OrderStatus")(); m.orderId=q.orderId; m.status="Filled"; m.filled=str(sz); m.remaining="0"; m.avgFillPrice=a.lmtPrice; m.lastFillPrice=a.lmtPrice; m.permId=q.orderId+1000; m.clientId=17; send(3,m); pos(s)
            else: log("unhandled",mid)
            await w.drain()
    except (asyncio.IncompleteReadError,ConnectionError): log("client gone")
async def main():
    async with await asyncio.start_server(client,"127.0.0.1",port) as s: log("fake TWS up",acct); await s.serve_forever()
asyncio.run(main())

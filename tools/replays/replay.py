"""replay.py <code dir> <data pkl> <capacity> <refill/s> <gapdown positions 0|1> [v]  -> one JSON line"""
import sys,os,json,pickle,tempfile,socket,types,datetime,io,contextlib
code,pk,C,R,gd=sys.argv[1],sys.argv[2],float(sys.argv[3]),float(sys.argv[4]),sys.argv[5]=="1"; V=len(sys.argv)>6
home=tempfile.mkdtemp(prefix="d2_"); os.chdir(home)
os.environ.update(TRADER_HOME=home,TRADER_MODE="paper",TRADER_QUIET="1"); sys.path.insert(0,code); sys.dont_write_bytecode=True
import numpy,pandas,time
def no(*a,**k): raise OSError("network blocked")
socket.socket.connect=no; socket.getaddrinfo=no
from zoneinfo import ZoneInfo
ny=ZoneInfo("America/New_York"); X=pickle.load(open(pk,"rb"))
vt=[datetime.datetime(2026,12,10,8,5,tzinfo=ny).timestamp()]
time.time=lambda:vt[0]
def sl(s): vt[0]+=s
time.sleep=sl
_D=datetime.datetime
class VD(_D):
    @classmethod
    def now(cls,tz=None): return _D.fromtimestamp(vt[0],tz)
datetime.datetime=VD
import trader.robinhood as RH, trader.learnmode as LM, trader.selloff as SO, trader.common as CM
assert os.path.normcase(os.path.abspath(RH.__file__)).startswith(os.path.normcase(os.path.abspath(code)))
old=not hasattr(RH,"lenient_results")
now=lambda:_D.fromtimestamp(vt[0],ny)
SPREAD={"AZZ":.0086,"AGX":.0077,"ALG":.0065}
def px(s):
    b=X["b5"].get(s) or {}; k=[t for t in b if t<=vt[0]]
    return b[max(k)] if k else X["prev"].get(s) or (600.0 if s=="QQQ" else None)
class Srv:
    tok=C; at=vt[0]; n=0; thr=0; cash=5000.0; pos={}; orders={}; pend=[]; tl=[]
    def list_tools(self):
        sch=lambda p,r:{"type":"object","properties":p,"required":r}; s={"type":"string"}
        T=lambda n,p=None,r=():types.SimpleNamespace(name=n,input_schema=sch(p or {},list(r)))
        a={"account_number":s}
        return [T("get_accounts"),T("get_equity_quotes",{"symbols":{"type":"array","items":s}},["symbols"]),T("get_portfolio",a,a),
          T("get_equity_positions",a,a),T("get_equity_orders",{**a,"order_id":s,"symbol":s},a),T("cancel_equity_order",{**a,"order_id":s},a),
          T("place_equity_order",{**a,"symbol":s,"side":{"type":"string","enum":["buy","sell"]},"quantity":s,"type":{"type":"string","enum":["market","limit"]},
            "limit_price":s,"time_in_force":{"type":"string","enum":["gfd","gtc"]}},["account_number","symbol","side","quantity","type"])]
    def call(self,name,args):
        c=Srv
        if name=="get_accounts": return {"accounts":[{"account_number":"900000001","agentic_allowed":True}]}
        c.tok=min(C,c.tok+(vt[0]-c.at)*R); c.at=vt[0]
        vt[0]+={"get_equity_quotes":.17,"place_equity_order":.6}.get(name,.3)
        if c.tok<1:
            c.thr+=1; c.tl.append((now().strftime("%H:%M:%S"),"THROTTLED",name)); raise RuntimeError(f"{name}: Request was throttled.")
        c.tok-=1; c.n+=1
        for p in [p for p in c.pend if p[0]<=vt[0]]: c.cash+=p[1]; c.pend.remove(p)
        if name=="get_equity_quotes":
            res=[];nf=[]
            for s in args["symbols"]:
                p=px(s)
                if "-" in s or p is None: nf.append(s); continue
                sp=SPREAD.get(s,.001)
                res.append({"symbol":s,"last_trade_price":str(p),"bid_price":str(p*(1-sp/2)),"ask_price":str(p*(1+sp/2)),
                            "adjusted_previous_close":str(X["prev"].get(s,600.0)),"state":"active","has_traded":True})
            if nf and old: raise RuntimeError("Invalid structured content returned by tool get_equity_quotes: 'not_found'")
            return {"results":res,**({"not_found":nf} if nf else {})}
        if name=="get_portfolio":
            eq=c.cash+sum(q*(px(s) or a) for s,(q,a) in c.pos.items()); return {"buying_power":str(c.cash),"total_equity":str(eq)}
        if name=="get_equity_positions": return {"positions":[{"symbol":s,"quantity":str(q),"average_buy_price":str(a)} for s,(q,a) in c.pos.items()]}
        if name=="place_equity_order":
            s,q=args["symbol"],float(args["quantity"]); p=px(s); oid=f"order-{len(c.orders):05d}"
            c.orders[oid]=(s,args["side"].lower(),q,p,now().strftime("%H:%M:%S"))
            if args["side"].lower()=="buy": c.cash-=q*p; c.pos[s]=(q,p)
            else: c.pend.append((vt[0]+4,q*p)); c.pos.pop(s,None)
            c.tl.append((now().strftime("%H:%M:%S"),"FILLED",args["side"],s,q))
            return {"id":oid,"state":"queued"}
        if name=="get_equity_orders":
            o=c.orders.get(args.get("order_id")); return {"orders":[{"id":args["order_id"],"symbol":o[0],"side":o[1],"state":"filled","average_price":str(o[3])}] if o else []}
        return {}
srv=Srv(); buf=io.StringIO()
cfg={"tickers":[],"sessions":["premarket","regular","afterhours"],"paper_cash":5000,"advanced":dict(CM.ADVANCED_DEFAULTS),"analyst":{},
 "management":{**CM.MANAGEMENT_DEFAULTS,"exit_mode":"policy","entry_mode":"gapdown","setups":["selloff"]},
 "limits":{"max_order_usd":1e9,"max_position_usd":1e9,"max_total_usd":1e9,"daily_loss_usd":1e9,"max_trades_per_day":10,"stop_distance_pct":[.02,.15]}}
with contextlib.redirect_stdout(buf):
    b=RH.RobinhoodBroker(cfg,conn=srv)
    t=LM.LearnTrader(cfg,b,intraday_loader=lambda s:[],daily_loader=lambda s:[],clock=lambda:vt[0],et_now=now)
    t.overnight_reader=lambda:None
    t.so_liquid_loader=lambda syms:list(X["liq"])
    t.so_beta_loader=lambda syms:SO.betas_from_daily({s:X["bars"][s] for s in list(syms)+["SPY"] if s in X["bars"]},syms,datetime.date(2026,12,10))
    if not old: t.so_allday_loader=lambda syms:{s:{"overnight":X["al"].get(s)} for s in syms}
    def go():
        try: t.tick(CM.current_session(now()),[])
        except Exception as e: Srv.tl.append((now().strftime("%H:%M:%S"),"LOOP ERROR",repr(e)[:160]))
        vt[0]+=5
    go()
    vt[0]=_D(2026,12,10,15,41,tzinfo=ny).timestamp()
    if gd:
        for s,q in (("CLSK",10),("MARA",20),("INTC",30)):   # the share counts are made up
            p=px(s); Srv.pos[s]=(q,p); Srv.cash-=q*p
            t.state["positions"][s]={"entry":p,"at":vt[0]-20000,"kind":"gap-down","qty":q,"filled":True,"cost_confirmed":True,"entry_context":{"features":{},"levels":{}},
              "last_assess":vt[0],"id":s+"-1","ekind":"gapdown","policy":"gd_close"}
    b._pf_time=0;b._pos_cache=None;b._portfolio=None
    LM.GUARD_FILE().unlink(missing_ok=True)
    vt[0]=_D(2026,12,10,15,48,tzinfo=ny).timestamp()
    end=_D(2026,12,10,15,58,30,tzinfo=ny).timestamp(); n0=Srv.n
    while vt[0]<end: go()
buys=[(o[0],o[4],o[2]) for o in Srv.orders.values() if o[1]=="buy"]
ev=[json.loads(l) for l in open(CM.JOURNAL,encoding="utf-8")] if CM.JOURNAL.exists() else []
def u(e): return _D.fromisoformat(e["ts"]).astimezone(ny).strftime("%H:%M:%S")
sig=[e for e in ev if e["event"]=="selloff_signal"]; miss=[e for e in ev if e["event"]=="selloff_missed"]
out=dict(C=C,R=R,gd=gd,buys=buys,sig=(u(sig[0]),sig[0].get("picks_by_beta")) if sig else None,missed=[(u(e),e["quotes"],e["of"]) for e in miss],calls=Srv.n-n0,throttles=Srv.thr,
 first_thr=next((x[0] for x in Srv.tl if x[1]=="THROTTLED"),None),failed=sum(e["event"]=="ORDER FAILED" for e in ev),errs=[u(e) for e in ev if e["event"]=="setup_error"][:12],
 loop=[x for x in Srv.tl if x[1]=="LOOP ERROR"][:3],guard=[(u(e),e["event"]) for e in ev if e["event"] in("guard_check","ACCOUNT_GUARD")][:3])
print(json.dumps(out))
if V:
    for e in ev:
        if u(e)>="15:4" : print(u(e),e["event"],{k:v for k,v in e.items() if k not in("ts","event","why","size","note")} if e["event"]!="ORDER FAILED" else e.get("ticker"))

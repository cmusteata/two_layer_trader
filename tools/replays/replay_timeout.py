"""replay_timeout.py <code dir> <data pkl> <capacity> <refill/s> <none|through|lost|unknown> <n-th buy>: the replay of replay.py with one order that times out.
through = it did reach Robinhood, lost = it did not, unknown = lost and the order list cannot be read. One JSON line."""
import sys,os,io,contextlib,concurrent.futures as cf,datetime as _dt
kind,nth=sys.argv[5],int(sys.argv[6]); here=os.path.dirname(os.path.abspath(__file__))
src=open(os.path.join(here,"replay.py"),encoding="utf-8").read()
def r(a,b):
    global src
    assert src.count(a)==1,(src.count(a),a); src=src.replace(a,b)
r('sys.argv[5]=="1"; V=len(sys.argv)>6','False; V=False')
r('            s,q=args["symbol"],float(args["quantity"]); p=px(s); oid=','''            c.nb=getattr(c,"nb",0)+(args["side"].lower()=="buy"); hit=KIND!="none" and args["side"].lower()=="buy" and c.nb==NTH
            if hit and KIND!="through": vt[0]+=30; c.tl.append((now().strftime("%H:%M:%S"),"TIMEOUT",args["symbol"])); raise cf.TimeoutError()
            c.made=getattr(c,"made",{}); s,q=args["symbol"],float(args["quantity"]); p=px(s); oid=''')
r('            c.orders[oid]=(s,','            c.made[oid]=vt[0]; c.lim=getattr(c,"lim",{}); c.lim[oid]=args["limit_price"]; c.orders[oid]=(s,')
r('            return {"id":oid,"state":"queued"}','''            if hit: vt[0]+=30; c.tl.append((now().strftime("%H:%M:%S"),"TIMEOUT",s)); raise cf.TimeoutError()
            return {"data":{"order":{"id":oid,"state":"queued","symbol":s,"side":args["side"].lower()}}}''')
r('            o=c.orders.get(args.get("order_id")); return','''            if KIND=="unknown": raise RuntimeError("get_equity_orders: API error 502")
            if "order_id" not in args: return {"data":{"orders":[{"id":k,"symbol":o[0],"side":o[1],"state":"filled","quantity":str(o[2]),"cumulative_quantity":str(o[2]),"price":str(c.lim[k]),"average_price":str(o[3]),"created_at":_D.fromtimestamp(c.made[k],datetime.timezone.utc).isoformat()} for k,o in c.orders.items() if o[0]==args["symbol"]][::-1],"next":""}}
            o=c.orders.get(args.get("order_id")); return''')
r('print(json.dumps(out))','''out["tout"]=[x for x in Srv.tl if x[1]=="TIMEOUT"]; out["kinds"]={s:p.get("ekind") for s,p in t.state["positions"].items()}
out["slots"]=sorted({e["size"].split("($")[1].split(")")[0].split(",")[0] for e in ev if e.get("side")=="buy" and "($" in str(e.get("size"))}); out["what"]=[(u(e),e["event"],e.get("ticker")) for e in ev if e["event"] in ("order_found","order_not_placed","order_unconfirmed","ORDER UNANSWERED")]
print(json.dumps(out))''')
exec(compile(src,"replay_timeout","exec"),{**globals(),"KIND":kind,"NTH":nth,"cf":cf})

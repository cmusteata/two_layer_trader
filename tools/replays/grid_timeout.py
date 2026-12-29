"""grid_timeout.py <code dir>: December 10 (15 requests, then 0.6/s) and a normal day (60, 2/s), each without trouble and with one timed-out order"""
import sys,subprocess,json,os
from concurrent.futures import ThreadPoolExecutor
S=os.path.dirname(os.path.abspath(__file__))
g=[(C,R,k,n) for C,R in ((15,0.6),(60,2)) for k,n in (("none",0),("through",1),("lost",1),("through",3),("lost",3),("through",5),("lost",5),("unknown",2))]
def f(a):
    p=subprocess.run([sys.executable,S+"/replay_timeout.py",sys.argv[1],S+"/dec10.pkl",*map(str,a)],capture_output=True,text=True)
    try: return a,json.loads(p.stdout.strip().splitlines()[-1])
    except Exception: return a,{"bad":(p.stderr or p.stdout)[-600:]}
for a,r in ThreadPoolExecutor(6).map(f,g):
    if "bad" in r: print(a,r["bad"]); continue
    print(f"{'Dec 10' if a[0]==15 else 'normal'} {a[2]:8}{a[3] or ' '} | positions {len(r['buys'])} {[b[0]+' '+b[1]+' x'+format(b[2],'g') for b in r['buys']]} | picks {[p.split()[0] for p in r['sig'][1]] if r['sig'] else None} | kinds {sorted(set(map(str,r['kinds'].values())))} {len(r['kinds'])} | slot {r['slots']} | {[(w[0][3:],w[1],w[2]) for w in r['what']]} | {r['loop'][:1]}")

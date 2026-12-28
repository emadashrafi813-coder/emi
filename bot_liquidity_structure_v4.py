"""Gold Liquidity Structure V4: H1/M15 in both sessions, OHLC proxy fixed-expiry paper research. No order execution."""
import argparse, csv, json, math, os, re, sqlite3, time
from statistics import median
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

UTC = timezone.utc
TEHRAN = ZoneInfo("Asia/Tehran")
MIN = timedelta(minutes=1)
LAG = timedelta(seconds=8)
PRICE_DELAY = timedelta(minutes=2)

def dt(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)

def iso(d): return d.astimezone(UTC).isoformat()
def minute(d): return d.replace(second=0, microsecond=0)
def local(d): return d.astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M")
def now(): return datetime.now(UTC)
def session(t):
    x=t.astimezone(TEHRAN)
    day=x.replace(hour=0,minute=0,second=0,microsecond=0)
    if 19*60+30<=x.hour*60+x.minute<22*60: e=day+timedelta(hours=22); sday=day.date()
    elif x.hour>=22: e=day+timedelta(days=1,hours=1,minutes=30); sday=day.date()
    elif x.hour==0 or (x.hour==1 and x.minute<30): e=day+timedelta(hours=1,minutes=30); sday=(day-timedelta(days=1)).date()
    else: return None
    if sday.weekday()>=5: return None
    return e.astimezone(UTC)


@dataclass(frozen=True)
class Bar:
    t: datetime
    o: float
    h: float
    l: float
    c: float

def aggregate(bars, cutoff, width, count):
    """Completed UTC-aligned candles ONLY, with every constituent minute present."""
    end = datetime.fromtimestamp(int(cutoff.timestamp())//(width*60)*(width*60), UTC)
    out = []
    # Walk back across closures; only complete candles count.
    for i in range(count*4):
        t = end - timedelta(minutes=width*(i+1))
        block = [bars.get(t + j*MIN) for j in range(width)]
        if all(b is not None for b in block):
            out.append(Bar(t, block[0].o,max(b.h for b in block),min(b.l for b in block),block[-1].c))
            if len(out)==count: break
    return list(reversed(out))

def _pivots(series, width, tolerance, kind):
    """Confirmed swing only: two candles on each side, all already closed."""
    out=[]
    for i in range(2,len(series)-2):
        b=series[i]
        neighbors=series[i-2:i]+series[i+1:i+3]
        if kind==1:
            if b.h<max(x.h for x in neighbors) or not any(b.h>x.h for x in neighbors): continue
            price=b.h
            if any(x.h>price+tolerance for x in series[i+1:]): continue
        else:
            if b.l>min(x.l for x in neighbors) or not any(b.l<x.l for x in neighbors): continue
            price=b.l
            if any(x.l<price-tolerance for x in series[i+1:]): continue
        out.append((price,b.t+width*MIN))
    return out

def pools(m,h,price,scale,extra,width):
    """Session-specific lower timeframe liquidity pools."""
    tol=.15*scale; result=[]
    for d in (1,-1):
        p=[]; piv=_pivots(m,width,tol,d)
        for level,stamp in piv:
            peers=[(v,t) for v,t in piv if abs(v-level)<=tol]
            if len(peers)<2 or max(t for _,t in peers)-min(t for _,t in peers)<3*width*MIN:continue
            val=(max if d==1 else min)(v for v,_ in peers)
            p.append((val,f'M{width} equals',len(peers)))
        for val,stamp in _pivots(h,60,tol,d):
            after=[x for x in m if x.t>=stamp]
            if d==1 and any(x.h>val+tol for x in after):continue
            if d==-1 and any(x.l<val-tol for x in after):continue
            p.append((val,'H1 swing',1))
        p += [(v,'prior session extreme',2) for v in extra if d*(v-price)>tol]
        distinct=[]
        for v,typ,n in sorted(set(p),key=lambda q:(abs(q[0]-price),q[0],q[1],q[2])):
            if d*(v-price)<tol or any(abs(v-x[0])<tol for x in distinct):continue
            distinct.append((v,typ,n))
        result.append(distinct)
    return result

def sgn(v):return (v>0)-(v<0)

def structure_pivots(seq):
    highs=[];lows=[]
    for i in range(2,len(seq)-2):
        c=seq[i]; others=seq[i-2:i]+seq[i+1:i+3]
        if all(c.h>x.h for x in others):highs.append((i,c.h))
        if all(c.l<x.l for x in others):lows.append((i,c.l))
    return highs,lows

def structure_direction(highs,lows):
    if len(highs)<2 or len(lows)<2:return 0
    a=sgn(highs[-1][1]-highs[-2][1]);c=sgn(lows[-1][1]-lows[-2][1])
    return a if a==c else 0

def structure_events(seq):
    """Only pivots confirmed before each event candle opens are eligible."""
    events=[]
    for i in range(max(3,len(seq)-4),len(seq)):
        h,l=structure_pivots(seq[:i])
        if not h or not l:continue
        d=structure_direction(h,l); prev=seq[i-1].c; close=seq[i].c
        up=prev<=h[-1][1]<close
        down=prev>=l[-1][1]>close
        if up and not down:cross=1
        elif down and not up:cross=-1
        else:continue
        events.append((i,cross,'BOS' if cross==d else 'CHoCH' if d==-cross else 'BREAK'))
    return events

def opposing_break(seq,d):
    hi,lo=structure_pivots(seq)
    ev=structure_events(seq)
    latest=ev[-1] if ev else None
    opposing_now=bool(lo and seq[-1].c<lo[-1][1]) if d==1 else bool(hi and seq[-1].c>hi[-1][1])
    return bool(opposing_now or (latest and latest[1]==-d)),latest,structure_direction(hi,lo)

def previous_expiry(end):
    x=end.astimezone(TEHRAN)
    day=x.replace(hour=0,minute=0,second=0,microsecond=0)
    if x.hour==1:
        return (day-timedelta(days=1)+timedelta(hours=22)).astimezone(UTC)
    # First session: previous weekday's second session expired at 01:30 the following day.
    # Monday's previous trading session is Friday night, ending Saturday morning.
    prior=day-timedelta(days=1)
    while prior.weekday()>=5: prior-=timedelta(days=1)
    return (prior+timedelta(days=1,hours=1,minutes=30)).astimezone(UTC)

def interval_extrema(bars,start,end,m5=None):
    """Cover every minute, using completed native M5 blocks only if explicitly available."""
    if start>=end: return None
    hi=-math.inf; lo=math.inf; t=start
    while t<end:
        # Prefer M1; use aligned M5 when an entire 5-minute block fits.
        if t in bars:
            c=bars[t]; t+=MIN
        elif m5 is not None and t.minute%5==0 and t+5*MIN<=end and t in m5:
            c=m5[t]; t+=5*MIN
        else:return None
        hi=max(hi,c.h); lo=min(lo,c.l)
    return hi,lo

def prior_levels(bars,cut,prev_exp,m5=None):
    if prev_exp is None or prev_exp>=cut or cut-prev_exp>timedelta(days=7):return [],False
    dur=150 if prev_exp.astimezone(TEHRAN).hour==22 else 210
    prior=interval_extrema(bars,prev_exp-dur*MIN,prev_exp,m5)
    subsequent=interval_extrema(bars,prev_exp,cut,m5)
    if prior is None or subsequent is None:return [],False
    hi,lo=prior; after_hi,after_lo=subsequent; extra=[]
    if after_hi<hi:extra.append(hi)
    if after_lo>lo:extra.append(lo)
    return extra,True

def lower_width(expiry):
    return 15  # Both fixed-expiry sessions use M15.

def decision(t,bars,h1=None,lower=None,prev_exp=None,*,prior_m5=None):
    """H1 structure and opposing session-specific lower frame break veto; complete bars only."""
    end=session(t)
    if end is None or t.astimezone(TEHRAN).minute%15:return None
    width=lower_width(end)
    remaining=(end-t).total_seconds()/60
    if remaining<10:return None
    cutoff=minute(t)-PRICE_DELAY
    last=bars.get(cutoff-MIN)
    if last is None:return None
    h=aggregate(bars,cutoff,60,48) if h1 is None else native_complete(h1,cutoff,60,48)
    m=aggregate(bars,cutoff,width,60) if lower is None else native_complete(lower,cutoff,width,60)
    if len(h)<24 or len(m)<40:return None
    # Match research aggregation and refuse unavailable recent bars in live caller.
    scale=median(x.h-x.l for x in m[-24:])
    if scale<=0:return None
    extra,covered=prior_levels(bars,cutoff,prev_exp,prior_m5)
    price=last.c
    highs,lows=pools(m,h,price,scale,extra,width)
    if not highs or not lows:return None
    cap=.5*scale*math.sqrt(remaining/width)
    def score(p):
        return sum((1.5 if typ.startswith('H1') else min(3,n)) / (1+abs(level-price)/scale)**2 for level,typ,n in p[:5])
    u,v=score(highs),score(lows)
    balance=cap*(u-v)/(u+v)
    if balance==0:return None
    d=sgn(balance)
    htrend=structure_direction(*structure_pivots(h))
    if htrend!=d:return None
    veto,event,mtrend=opposing_break(m,d)
    if veto:return None
    return dict(h1_structure="HH/HL" if d==1 else "LH/LL",
                lower_tf=f"M{width}",lower_structure=mtrend,lower_event=event[2] if event else "NONE",
                lower_event_direction=event[1] if event else 0,time=iso(t),settle=iso(end),side="BUY" if balance>0 else "SELL",
                entry=price,target=price+balance,remaining=remaining,pressure_up=u,pressure_down=v,
                upper_pool=highs[0][0],lower_pool=lows[0][0],prior_covered=int(covered),scale=scale,
                projected_move=balance)

def result(side, entry, settle):
    if settle is None: return "UNKNOWN", None
    if entry==settle: return "TIE",0
    win = (settle>entry)==(side=="BUY")
    return ("WIN",100) if win else ("LOSS",-100)

def read_bars(path):
    out={}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            t=dt(r["timestamp"])
            b=Bar(t,*(float(r[k]) for k in ("open","high","low","close")))
            if t!=minute(t) or not valid(b): raise ValueError(f"Invalid bar at {t}")
            if t in out: raise ValueError(f"Duplicate minute {t}")
            out[t]=b
    return out

def valid(b):
    return all(math.isfinite(x) and x>0 for x in (b.o,b.h,b.l,b.c)) and b.l<=min(b.o,b.c)<=max(b.o,b.c)<=b.h

def write_csv(path, rows, fields):
    with open(path,"w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)

def backtest(bars,start=None,end=None):
    signals=[]; hc={}; mc={}; prev_exp=None; last_exp=None
    for stamp in sorted(bars):
        t=stamp+MIN+PRICE_DELAY+LAG
        expiry=session(t)
        if not expiry:continue
        x=expiry.astimezone(TEHRAN)
        sday=x.date() if x.hour==22 else x.date()-timedelta(days=1)
        if start and sday<start or end and sday>end:continue
        if expiry!=last_exp:
            prev_exp=last_exp;last_exp=expiry
        if t.astimezone(TEHRAN).minute%15 or (expiry-t).total_seconds()<600:continue
        cut=minute(t)-PRICE_DELAY
        width=lower_width(expiry)
        hkey=cut.replace(minute=0);mkey=(width,cut.replace(minute=cut.minute//width*width))
        if hkey not in hc:hc[hkey]={v.t:v for v in aggregate(bars,cut,60,48)}
        if mkey not in mc:mc[mkey]={v.t:v for v in aggregate(bars,cut,width,60)}
        s=decision(t,bars,hc[hkey],mc[mkey],prev_exp)
        if not s:continue
        b=bars.get(expiry-MIN); settlement=b.c if b else None
        filltime=minute(t)+MIN;fill=bars.get(filltime)
        execution=fill.o if fill is not None and filltime<expiry else None
        s["execution_time"]=iso(filltime);s["settle_price"]=settlement;s["execution_entry"]=execution
        s["reference_result"],s["reference_pnl"]=result(s["side"],s["entry"],settlement)
        s["result"],s["pnl"]=result(s["side"],execution,settlement) if execution is not None else ("UNKNOWN",None)
        signals.append(s)
    return signals

def stats(rows):
    counts={k:sum(r["result"]==k for r in rows) for k in ("WIN","LOSS","TIE","UNKNOWN")}
    n=counts["WIN"]+counts["LOSS"]
    return dict(total=len(rows),**counts,win_rate=round(100*counts["WIN"]/n,2) if n else None,
                pnl=sum(r["pnl"] or 0 for r in rows))

def get_json(url, params=None, post=False):
    data=urlencode(params or {}).encode()
    req=Request(url if post or not data else url+"?"+data.decode(),data=data if post else None,
                headers={"User-Agent":"GoldNewsResearch/1.0"})
    try:
        with urlopen(req, timeout=15) as f: return json.load(f)
    except Exception as exc:
        # Never log URLs with secrets.
        raise RuntimeError(f"API request failed: {type(exc).__name__} {getattr(exc,'code','')}") from None

def required(k):
    v=os.getenv(k)
    if not v: raise SystemExit(f"Missing environment variable: {k}")
    return v

def fetch_bars(key, size, **dates):
    j=get_json("https://api.twelvedata.com/time_series",dict(symbol="XAU/USD",interval="1min",
        timezone="UTC",outputsize=size,apikey=key,**dates))
    if not isinstance(j,dict) or not isinstance(j.get("values"),list): raise RuntimeError("Twelve Data returned no series; check plan/quota")
    out={}
    for x in j["values"]:
        b=Bar(dt(x["datetime"]),*(float(x[k]) for k in ("open","high","low","close")))
        if valid(b): out[b.t]=b
    return out

def native_complete(bars,cutoff,width,count):
    return sorted((b for b in bars.values() if b.t+width*MIN<=cutoff and int(b.t.timestamp())%(width*60)==0),key=lambda b:b.t)[-count:]

def price_source():
    v=os.getenv("PRICE_SOURCE","twelvedata").lower()
    if v not in ("twelvedata","biquote"): raise SystemExit("PRICE_SOURCE must be twelvedata or biquote")
    return v

def db_path():
    return os.getenv("STRUCTURE_V4_BOT_DB") or "signals_liquidity_structure_v4_"+price_source()+".sqlite3"

def fetch_biquote_bars(interval="1m",limit=300):
    data=get_json("https://biquote.io/api/XAUUSD/ohlc",{"interval":interval,"limit":limit})
    return parse_biquote_bars(data)

def parse_biquote_bars(data):
    if not isinstance(data,dict) or not isinstance(data.get("bars"),list):
        raise RuntimeError("Biquote candle feed unavailable")
    out={}
    for x in data["bars"]:
        if x.get("isOpen") is not False: continue
        b=Bar(dt(x["openTime"]),*(float(x[k]) for k in ("open","high","low","close")))
        if valid(b): out[b.t]=b
    return out

def connect(path):
    con=sqlite3.connect(path)
    con.row_factory=sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS signals(time TEXT PRIMARY KEY,settle TEXT,side TEXT,entry REAL,pressure_up REAL,pressure_down REAL,upper_pool REAL,lower_pool REAL,prior_covered INTEGER,target REAL,observed_at TEXT,execution_time TEXT,execution_entry REAL,reference_result TEXT,reference_pnl REAL,settle_price REAL,result TEXT,pnl REAL,h1_structure TEXT,lower_tf TEXT,lower_structure INTEGER,lower_event TEXT,lower_event_direction INTEGER);
    CREATE TABLE IF NOT EXISTS candles(t TEXT PRIMARY KEY,o REAL,h REAL,l REAL,c REAL);
    CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY,body TEXT,sent INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sessions(settle TEXT PRIMARY KEY);
    """)
    required_fields={"target","execution_time","execution_entry","reference_result","reference_pnl","pressure_up","pressure_down","prior_covered","observed_at","h1_structure","lower_tf","lower_structure","lower_event","lower_event_direction"}
    if not required_fields.issubset({r[1] for r in con.execute("PRAGMA table_info(signals)")}):
        con.close(); raise RuntimeError("Use a separate liquidity database; do not point STRUCTURE_V4_BOT_DB at any earlier database.")
    return con

def message(s):
    return (("🟢 خرید BUY" if s["side"]=="BUY" else "🔴 فروش SELL")+f" | Gold Liquidity Structure V4 ({price_source()})\n"
            f"روند H1: {s['h1_structure']} | {s['lower_tf']}: {s['lower_event']} | شکست مخالف: ندارد\n"
            f"قیمت مرجع: {s['entry']:.5f} (با ۲ دقیقه تأخیر)\n"
            f"عدد پیش‌بینی تسویه: {s['target']:.5f}\n"
            f"نقدینگی بالا: {s['upper_pool']:.5f} | پایین: {s['lower_pool']:.5f}\n"
            f"فشار بالا: {s['pressure_up']:.3f} | پایین: {s['pressure_down']:.3f}\n"
            f"زمان برنامه‌ریزی: {dt(s['time']).astimezone(TEHRAN):%Y-%m-%d %H:%M:%S} تهران\n"
            f"زمان مشاهده: {dt(s.get('observed_at',s['time'])).astimezone(TEHRAN):%H:%M:%S} تهران\n"
            f"زمان ورود فرضی: {local(minute(dt(s['time']))+MIN)}\n"
            f"تسویه: {local(dt(s['settle']))} تهران\n"
            f"پوشش کامل بازه قبلی: {'بله' if s['prior_covered'] else 'خیر؛ سطح بازه قبلی حذف شد'}\n"
            "عدد ورود از کندل دقیقه بعد ثبت می‌شود. فقط آزمایشی؛ نه سفارش واقعی.")

def add_signal(con,s):
    t=dt(s["time"])
    with con:
        con.execute("INSERT OR IGNORE INTO sessions VALUES(?)",(s["settle"],))
        row=dict(s,execution_time=iso(minute(t)+MIN),observed_at=s.get("observed_at",s["time"]))
        c=con.execute("INSERT OR IGNORE INTO signals(time,settle,side,entry,pressure_up,pressure_down,upper_pool,lower_pool,prior_covered,target,observed_at,execution_time,h1_structure,lower_tf,lower_structure,lower_event,lower_event_direction) VALUES(:time,:settle,:side,:entry,:pressure_up,:pressure_down,:upper_pool,:lower_pool,:prior_covered,:target,:observed_at,:execution_time,:h1_structure,:lower_tf,:lower_structure,:lower_event,:lower_event_direction)",row)
        if c.rowcount:con.execute("INSERT INTO outbox(id,body) VALUES(?,?)",("signal:"+s["time"],message(s)))
        return bool(c.rowcount)

def cache_bars(con,new,received):
    with con:
        con.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?)",[(iso(v.t),v.o,v.h,v.l,v.c) for v in new.values() if v.t+MIN<=minute(received)])
        con.execute("DELETE FROM candles WHERE t<?",(iso(received-timedelta(days=7)),))

def cached_bars(con):
    return {dt(r["t"]):Bar(dt(r["t"]),r["o"],r["h"],r["l"],r["c"]) for r in con.execute("SELECT * FROM candles")}

def settle_pending(con,bars,t):
    with con:
        # Capture the opening of the next minute once that candle has appeared.
        # This is a paper execution proxy and never an input to the signal.
        for r in con.execute("SELECT * FROM signals WHERE result IS NULL AND execution_entry IS NULL").fetchall():
            when=dt(r["execution_time"]); b=bars.get(when)
            if b is not None and when+MIN<=minute(t) and when<dt(r["settle"]):
                con.execute("UPDATE signals SET execution_entry=? WHERE time=?",(b.o,r["time"]))
        for r in con.execute("SELECT * FROM signals WHERE result IS NULL AND settle<=?",(iso(t),)).fetchall():
            end=dt(r["settle"]); b=bars.get(end-MIN)
            if t<end+PRICE_DELAY+LAG: continue
            if b is None and t<end+timedelta(hours=2): continue
            price=b.c if b else None
            reference,refpnl=result(r["side"],r["entry"],price)
            outcome,pnl=result(r["side"],r["execution_entry"],price) if r["execution_entry"] is not None else ("UNKNOWN",None)
            con.execute("UPDATE signals SET settle_price=?,result=?,pnl=?,reference_result=?,reference_pnl=? WHERE time=?",(price,outcome,pnl,reference,refpnl,r["time"]))
        for r in con.execute("SELECT settle FROM sessions WHERE settle<=? AND NOT EXISTS (SELECT 1 FROM signals WHERE signals.settle=sessions.settle AND result IS NULL)",(iso(t-PRICE_DELAY-LAG),)).fetchall():
            end=r["settle"]; items=list(con.execute("SELECT * FROM signals WHERE settle=?",(end,)))
            st=stats(items)
            body=f"گزارش آزمایشی Liquidity Structure V4 (ورود تقریبی بازشدن دقیقه بعد)\nتسویه {local(dt(end))} تهران\nتعداد: {st['total']} | برد: {st['WIN']} | باخت: {st['LOSS']} | مساوی: {st['TIE']} | نامشخص: {st['UNKNOWN']}\nدرصد برد: {st['win_rate']}% | سود/زیان فرضی: {st['pnl']} دلار"
            if items:
                body+="\n"+ "\n".join(f"{local(dt(q['execution_time']))[-5:]} {q['side']} | ورود {q['execution_entry'] if q['execution_entry'] is not None else 'نامشخص'} | تسویه {q['settle_price'] if q['settle_price'] is not None else 'نامشخص'} | {q['result']}" for q in items)
            con.execute("INSERT OR IGNORE INTO outbox(id,body) VALUES(?,?)",("report:"+end,body))

def send_outbox(con,token,chat):
    for r in con.execute("SELECT * FROM outbox WHERE sent=0 ORDER BY rowid").fetchall():
        j=get_json("https://api.telegram.org/bot"+token+"/sendMessage",{"chat_id":chat,"text":r["body"]},post=True)
        if not j.get("ok"): raise RuntimeError("Telegram rejected message")
        with con: con.execute("UPDATE outbox SET sent=1 WHERE id=?",(r["id"],))

def run_window(which, t):
    """Single Tehran trading session; reject late or premature manual runs."""
    x=t.astimezone(TEHRAN)
    day=x.replace(hour=0,minute=0,second=0,microsecond=0)
    if which=="second" and x.hour<2:
        day-=timedelta(days=1)
    if day.weekday()>=5:
        raise ValueError("No weekday session today")
    if which=="first":
        start,end=day+timedelta(hours=19,minutes=30),day+timedelta(hours=22)
    elif which=="second":
        start,end=day+timedelta(hours=22),day+timedelta(days=1,hours=1,minutes=30)
    else:
        raise ValueError("Unknown session")
    if not start-timedelta(minutes=30)<=x<end:
        raise ValueError("Start this job no earlier than 30 minutes before its session and before expiry.")
    return start.astimezone(UTC),end.astimezone(UTC)

def scoped_session(t, window=None):
    e=session(t)
    return e if window is None or (window[0]<=t<window[1] and e==window[1]) else None

def live(window=None):
    source=price_source(); key=required("TWELVE_DATA_API_KEY") if source=="twelvedata" else None
    token=required("TELEGRAM_BOT_TOKEN"); chat=required("TELEGRAM_CHAT_ID")
    con=connect(db_path()); bars=cached_bars(con); h1=m5=lower=None
    print(f"Gold Liquidity Structure V4 Bot started (paper signals). Prices: {source}; H1 HH/HL or LH/LL + M15 opposing-break veto; sessions: 19:30/22:00/01:30 Tehran",flush=True)
    while True:
        t=now()
        if window is not None and t>=window[1]+PRICE_DELAY+LAG+MIN:
            unresolved=con.execute("SELECT 1 FROM signals WHERE result IS NULL LIMIT 1").fetchone()
            unsent=con.execute("SELECT 1 FROM outbox WHERE sent=0 LIMIT 1").fetchone()
            if not unresolved and not unsent:
                print("Session completed.",flush=True)
                con.close()
                return
            if t>=window[1]+timedelta(hours=2,minutes=5):
                con.close()
                raise RuntimeError("Session ended with unresolved signals or Telegram messages")
        target=minute(t)+LAG
        if t>=target: target+=MIN
        time.sleep(max(0,(target-now()).total_seconds()))
        t=now()
        # Fetch only when needed: active sessions and unresolved settlements.
        active=scoped_session(t,window) is not None
        if active:
            with con: con.execute("INSERT OR IGNORE INTO sessions VALUES(?)",(iso(scoped_session(t,window)),))
        pending=con.execute("SELECT 1 FROM signals WHERE result IS NULL LIMIT 1").fetchone()
        if active or pending:
            try:
                new=fetch_bars(key,5000 if not bars or max(bars)<t-timedelta(minutes=110) else 120) if source=="twelvedata" else fetch_biquote_bars()
                if not new: raise RuntimeError("No price candles")
                received=now()
                cache_bars(con,new,received)
                bars.update({k:v for k,v in new.items() if k+MIN<=minute(received)})
                bars={k:v for k,v in bars.items() if k>=received-timedelta(days=7)}
                settle_pending(con,bars,received)
            except Exception as e:
                print("Price/settlement:",str(e),flush=True); new=None
            if active and new is not None and target.astimezone(TEHRAN).minute%15==0:
                try:
                    expiry=scoped_session(target,window)
                    if expiry is None:continue
                    width=lower_width(expiry)
                    if source=="biquote":
                        # Native higher frames avoid the rolling 300 M1 bar history limit.
                        h1=fetch_biquote_bars("1h",80); m5=fetch_biquote_bars("5m",300)
                        lower=fetch_biquote_bars("15m",80) if width==15 else m5
                    observed=now()
                    # Reject late/stale cycles instead of pretending entry was earlier.
                    if minute(observed)==minute(target) and scoped_session(observed,window) and minute(observed)-PRICE_DELAY-MIN in new:
                        # Only scheduled snapshots; record actual observation separately.
                        cutoff=minute(target)-PRICE_DELAY
                        if source=="biquote":
                            h=native_complete(h1,cutoff,60,48); m=native_complete(lower,cutoff,width,60)
                            if not h or not m or h[-1].t+60*MIN<cutoff-60*MIN or m[-1].t+width*MIN<cutoff-(width-1)*MIN:
                                continue
                        s=decision(target,bars,h1,lower,previous_expiry(expiry),prior_m5=m5 if source=="biquote" else None)
                        if s:
                            s["observed_at"]=iso(observed)
                            add_signal(con,s)
                        else:print("No eligible liquidity snapshot:",local(target),flush=True)
                except Exception as e: print("Liquidity:",str(e),flush=True)
        try:
            if not active and not pending: settle_pending(con,{},now())
            send_outbox(con,token,chat)
        except Exception as e: print("Telegram:",str(e),flush=True)

def download(start,end,out):
    key=required("TWELVE_DATA_API_KEY"); a=dt(start); z=dt(end)
    if a>=z: raise ValueError("start must precede end")
    rows={}
    while a<z:
        b=min(z,a+timedelta(days=2))
        fmt=lambda d:d.strftime("%Y-%m-%d %H:%M:%S")
        rows.update({k:v for k,v in fetch_bars(key,5000,start_date=fmt(a),end_date=fmt(b)).items() if a<=k<b and k+MIN<=now()})
        a=b
        time.sleep(float(os.getenv("DOWNLOAD_PAUSE","8")))
    write_csv(out,[dict(timestamp=iso(v.t),open=v.o,high=v.h,low=v.l,close=v.c) for v in sorted(rows.values(),key=lambda x:x.t)],["timestamp","open","high","low","close"])

def load_env():
    p=Path(".env")
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                k,v=line.split("=",1); os.environ.setdefault(k.strip(),v.strip().strip('"').strip("'"))

def main():
    load_env()
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("live")
    job=sub.add_parser("github-live"); job.add_argument("--session",choices=("first","second"),required=True)
    sub.add_parser("check")
    sub.add_parser("version")
    sub.add_parser("chat-id")
    sub.add_parser("test-telegram")
    d=sub.add_parser("download"); d.add_argument("--start",required=True); d.add_argument("--end",required=True); d.add_argument("--out",default="prices.csv")
    b=sub.add_parser("backtest"); b.add_argument("--prices",required=True); b.add_argument("--start",type=lambda x:datetime.fromisoformat(x).date()); b.add_argument("--end",type=lambda x:datetime.fromisoformat(x).date()); b.add_argument("--out",default="backtest.csv")
    s=sub.add_parser("export-signals"); s.add_argument("--out",default="signals.csv")
    a=p.parse_args()
    if a.cmd=="version": print(f"Gold Liquidity Structure V4 Bot | 19:30-22:00 / 22:00-01:30 Tehran | H1 HH/HL-LH/LL | 19:30 H1/M15; 22:00 H1/M15 | liquidity + opposite BOS/CHoCH veto | 15m signals | paper only | prices {price_source()}")
    elif a.cmd=="live": live()
    elif a.cmd=="github-live": live(run_window(a.session,now()))
    elif a.cmd=="check":
        source=price_source()
        bars=fetch_bars(required("TWELVE_DATA_API_KEY"),5) if source=="twelvedata" else fetch_biquote_bars("1m",5)
        print(f"Price API ({source}): {len(bars)} M1 candles")
        if source=="biquote":
            for interval, label in (("5m","M5"),("1h","H1")):
                candles=fetch_biquote_bars(interval,300 if interval=="5m" else 80)
                print(f"Price API ({source}): {len(candles)} {label} candles")
                if label=="M5":
                    m5=native_complete(candles,minute(now())-PRICE_DELAY,5,80)
                    if len(m5)<40:print("WARNING: insufficient complete M5 history")
                    m15=native_complete(fetch_biquote_bars("15m",80),minute(now())-PRICE_DELAY,15,80)
                    print(f"Direct M15 candles: {len(m15)}")
                    if len(m15)<40:print("WARNING: insufficient M15 history")
                elif len(candles)<24:print("WARNING: insufficient H1 history")
    elif a.cmd=="chat-id":
        token=required("TELEGRAM_BOT_TOKEN")
        j=get_json("https://api.telegram.org/bot"+token+"/getUpdates",{"limit":100})
        if not j.get("ok"): raise RuntimeError("Telegram getUpdates failed")
        ids=set()
        for u in j.get("result",[]):
            for field in ("message","channel_post","my_chat_member"):
                chat=u.get(field,{}).get("chat",{})
                if "id" in chat: ids.add(chat["id"])
        print("Chat IDs:", ", ".join(map(str,sorted(ids))) or "None. Send /start to your bot, then retry. Existing webhooks may prevent polling.")
    elif a.cmd=="test-telegram":
        token=required("TELEGRAM_BOT_TOKEN"); chat=required("TELEGRAM_CHAT_ID")
        j=get_json("https://api.telegram.org/bot"+token+"/sendMessage",{"chat_id":chat,"text":"✅ Gold Liquidity Structure V4 Bot | اتصال تلگرام برقرار شد."},post=True)
        if not j.get("ok"): raise RuntimeError("Telegram rejected message")
        print("Telegram test sent.")
    elif a.cmd=="download": download(a.start,a.end,a.out)
    elif a.cmd=="backtest":
        rows=backtest(read_bars(a.prices),a.start,a.end)
        write_csv(a.out,rows,["time","settle","side","h1_structure","lower_tf","lower_structure","lower_event","lower_event_direction","entry","target","remaining","pressure_up","pressure_down","upper_pool","lower_pool","prior_covered","scale","projected_move","execution_time","execution_entry","settle_price","reference_result","reference_pnl","result","pnl"])
        print(json.dumps(stats(rows),ensure_ascii=False,indent=2))
    else:
        con=connect(db_path()); table="signals"
        cur=con.execute("SELECT * FROM "+table)
        write_csv(a.out,[dict(r) for r in cur], [x[0] for x in cur.description])

if __name__=="__main__":
    try: main()
    except KeyboardInterrupt: print("\nStopped.")

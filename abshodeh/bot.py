#!/usr/bin/env python3
"""Chartix Cash Melted Gold price-action research/signals (no order execution)."""
from __future__ import annotations

import argparse
import bisect
import csv
import io
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")
UTC = timezone.utc
M5 = timedelta(minutes=5)
H1 = timedelta(hours=1)
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

@dataclass(frozen=True)
class Bar:
    start: datetime
    o: float
    h: float
    l: float
    c: float

@dataclass(frozen=True)
class Signal:
    time: datetime
    side: str
    entry: float
    stop: float
    target: float
    bos_time: datetime
    level: float
    @property
    def id(self):
        return f"{self.side}:{self.bos_time.isoformat()}"
    @property
    def risk(self):
        return abs(self.entry-self.stop)

def hour_start(t, offset_minutes=0):
    shifted = t-timedelta(minutes=offset_minutes)
    return shifted.replace(minute=0, second=0, microsecond=0)+timedelta(minutes=offset_minutes)

def session(t):
    t = t.astimezone(TEHRAN)
    return 9 <= t.hour < 21

def parse_time(value, tz):
    raw = value.strip().translate(DIGITS)
    # Unix seconds or milliseconds; do not treat compact Gregorian dates as epoch.
    if re.fullmatch(r"\d{10}|\d{13}", raw):
        n = int(raw)
        return datetime.fromtimestamp(n / (1000 if len(raw)==13 else 1), UTC).astimezone(TEHRAN)
    raw = raw.replace("Z", "+00:00")
    out = None
    try:
        out = datetime.fromisoformat(raw)
    except ValueError:
        raw = raw.replace("/", "-").replace(".", "-")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d %H:%M:%S", "%Y%m%d %H:%M", "%Y%m%d %H%M", "%Y%m%d %H%M%S"):
            try:
                out = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if out is None or out.year < 1900:
        raise ValueError(f"زمان نامعتبر یا تاریخ غیرمیلادی: {value!r}؛ نمونه CSV را ببینید.")
    if out.tzinfo is None:
        out = out.replace(tzinfo=ZoneInfo(tz))
    return out.astimezone(TEHRAN)

def number(s):
    v = float(str(s).translate(DIGITS).replace("٬", "").replace(",", "").replace("٫", ".").strip())
    if not math.isfinite(v) or v <= 0:
        raise ValueError("قیمت باید مثبت و محدود باشد")
    return v

def normalize_header(s):
    return re.sub(r"[\s_<>-]+", "", s.strip().lower())

def read_csv(raw, tz="Asia/Tehran", timestamps="open", period=M5, offset_minutes=0):
    """Read a header-based OHLC CSV using Gregorian dates/Unix/ISO 8601."""
    try:
        dialect = csv.Sniffer().sniff(raw[:8192], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff")), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("CSV خالی یا بدون سرستون است")
    cols = {normalize_header(s):s for s in reader.fieldnames if s}
    def pick(*names):
        return next((cols[n] for n in names if n in cols), None)
    ts = pick("timestamp", "datetime", "dateandtime", "timeutc", "زمان")
    date = pick("date", "تاریخ")
    tm = pick("time", "hour", "ساعت")
    if not ts and not (date and tm):
        # TradingView exports ISO timestamps in a single 'time' column.
        ts = tm
    keys = [pick("open","o","باز"), pick("high","h","بیشترین"), pick("low","l","کمترین"), pick("close","c","بسته")]
    if not all(keys) or not (ts or (date and tm)):
        raise ValueError("ستون‌های لازم: timestamp,open,high,low,close یا Date,Time,Open,High,Low,Close")
    bars = {}
    for i, row in enumerate(reader, 2):
        if not any(row.values()):
            continue
        try:
            if ts:
                timestamp=row[ts]
            else:
                time_field=row[tm].strip().translate(DIGITS)
                # Financial CSV exports may use compact HHMM or HHMMSS fields.
                if re.fullmatch(r"[0-9]{3,4}",time_field):
                    time_field=time_field.zfill(4)
                    time_field=f"{time_field[:2]}:{time_field[2:]}"
                elif re.fullmatch(r"[0-9]{5,6}",time_field):
                    time_field=time_field.zfill(6)
                    time_field=f"{time_field[:2]}:{time_field[2:4]}:{time_field[4:]}"
                timestamp=f"{row[date]} {time_field}"
            t = parse_time(timestamp, tz)
            if timestamps == "close":
                t -= period
            minutes=int(period.total_seconds()//60)
            if (t.minute-offset_minutes) % minutes or t.second or t.microsecond:
                raise ValueError("زمان با تایم‌فریم و مرزبندی داده سازگار نیست؛ timezone/timestamps/hour-offset را کنترل کنید.")
            o,h,l,c = [number(row[k]) for k in keys]
            if l > min(o,c) or h < max(o,c) or l > h:
                raise ValueError("ساختار OHLC نامعتبر")
            b = Bar(t,o,h,l,c)
            if t in bars and bars[t] != b:
                raise ValueError("دو کندل متفاوت با زمان یکسان")
            bars[t] = b
        except (ValueError,TypeError,KeyError,AttributeError) as e:
            raise ValueError(f"ردیف {i}: {e}") from None
    if not bars:
        raise ValueError("هیچ کندل معتبر در CSV نیست")
    return sorted(bars.values(), key=lambda b:b.start)

def fetch_source(args):
    if args.url:
        u = urlparse(args.url)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            raise ValueError("آدرس داده باید HTTPS و بدون نام کاربری/گذرواژه باشد")
        token = os.environ.get("DATA_TOKEN")
        req = Request(args.url, headers={"Accept":"text/csv", **({"Authorization":f"Bearer {token}"} if token else {})})
        try:
            # Do not forward authorization headers to a redirected destination.
            from urllib.request import build_opener, HTTPRedirectHandler
            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self,*a,**kw):
                    return None
            with build_opener(NoRedirect()).open(req, timeout=20) as res:
                raw = res.read(30_000_001)
            if len(raw)>30_000_000:
                raise ValueError("حجم داده از حد مجاز بیشتر است")
        except Exception as e:
            raise RuntimeError(f"دریافت منبع HTTPS ناموفق ({type(e).__name__})") from None
        raw = raw.decode("utf-8-sig")
    else:
        raw = Path(args.csv).read_text(encoding="utf-8-sig")
    return read_csv(raw,args.timezone,args.timestamps)

def aggregate_h1(m5, offset_minutes=0):
    """Only exactly twelve distinct, contiguous bars make a complete H1."""
    grouped = {}
    for b in m5:
        grouped.setdefault(hour_start(b.start,offset_minutes), []).append(b)
    result=[]
    for t, group in sorted(grouped.items()):
        if len(group) != 12 or any(b.start != t+i*M5 for i,b in enumerate(group)):
            continue
        result.append(Bar(t, group[0].o,max(b.h for b in group),min(b.l for b in group),group[-1].c))
    return result

def pivots(bars, wing=2):
    """Pivot is known only after wing candles on its right have closed."""
    highs,lows=[],[]
    for i in range(wing,len(bars)-wing):
        b=bars[i]
        neighbors=bars[i-wing:i]+bars[i+1:i+wing+1]
        if all(b.h>n.h for n in neighbors):
            highs.append((i,b.h))
        if all(b.l<n.l for n in neighbors):
            lows.append((i,b.l))
    return highs,lows

def trend(h1):
    highs,lows=pivots(h1)
    if len(highs)<2 or len(lows)<2:
        return "FLAT"
    if highs[-1][1]>highs[-2][1] and lows[-1][1]>lows[-2][1]:
        return "BUY"
    if highs[-1][1]<highs[-2][1] and lows[-1][1]<lows[-2][1]:
        return "SELL"
    return "FLAT"

def retest(b, side, level, tolerance):
    if side=="BUY":
        return level-tolerance <= b.l <= level+tolerance and b.c>level and b.c>b.o
    return level-tolerance <= b.h <= level+tolerance and b.c<level and b.c<b.o

def scan_entry(m5, side, rr=2.0, tick=1.0, retest_pct=0.0005, max_wait=6):
    """Breakout must precede retest/confirmation, within max_wait closed bars."""
    if side=="FLAT" or len(m5)<8:
        return None
    last=m5[-1]
    if not session(last.start+M5):
        return None
    # Prefer newest eligible BOS. No gap between the BOS and its retest.
    for j in range(len(m5)-2,max(5,len(m5)-2-max_wait),-1):
        segment=m5[j:]
        if any(b.start != segment[0].start+k*M5 for k,b in enumerate(segment)):
            continue
        prior=m5[:j]
        highs,lows=pivots(prior)
        if not highs or not lows:
            continue
        b=m5[j]
        prev=prior[-1]
        level=(highs if side=="BUY" else lows)[-1][1]
        tol=max(tick,level*retest_pct)
        if side=="BUY":
            if not (prev.c<=level<b.c and b.c>b.o):
                continue
            if any(x.c<level-tol for x in m5[j+1:]):
                continue
        else:
            if not (prev.c>=level>b.c and b.c<b.o):
                continue
            if any(x.c>level+tol for x in m5[j+1:]):
                continue
        if not retest(last,side,level,tol):
            continue
        # A BOS is actionable at the first qualifying retest only.
        if any(retest(x,side,level,tol) for x in m5[j+1:-1]):
            continue
        if side=="BUY":
            stop=math.floor((min(lows[-1][1], min(x.l for x in segment))-tick)/tick)*tick
            risk=last.c-stop
            target=math.ceil((last.c+rr*risk)/tick)*tick
        else:
            stop=math.ceil((max(highs[-1][1], max(x.h for x in segment))+tick)/tick)*tick
            risk=stop-last.c
            target=math.floor((last.c-rr*risk)/tick)*tick
        if risk>0 and stop>0 and target>0:
            return Signal(last.start+M5,side,last.c,stop,target,b.start+M5,level)
    return None

class Strategy:
    def __init__(self,m5,args,h1=None):
        self.m5=m5
        self.h1=aggregate_h1(m5,args.hour_offset) if h1 is None else h1
        self.h1ends=[b.start+H1 for b in self.h1]
        self.args=args
    def at(self,i):
        t=self.m5[i].start+M5
        n=bisect.bisect_right(self.h1ends,t)
        # No H1 bar from after this signal is visible.
        selected=self.h1[max(0,n-100):n]
        # An outdated hourly trend is not actionable.
        if not selected or t-(selected[-1].start+H1)>H1:
            return "FLAT",None
        direction=trend(selected)
        s=scan_entry(self.m5[max(0,i-149):i+1],direction,self.args.rr,self.args.tick,self.args.retest_pct,self.args.max_wait)
        return direction,s

def readable(p):
    return f"{p:,.8f}".rstrip("0").rstrip(".")

def message(s,unit):
    direction="خرید 🟢" if s.side=="BUY" else "فروش 🔴 (صرفاً جهت نزولی)"
    return (f"آب‌شده نقدی | پرایس اکشن\n"
            f"{direction}\n"
            f"زمان: {s.time.strftime('%Y-%m-%d %H:%M')} تهران\n"
            f"ورود مرجع: {readable(s.entry)} {unit}\n"
            f"حد ضرر: {readable(s.stop)} {unit}\n"
            f"حد سود: {readable(s.target)} {unit}\n"
            f"نسبت هدف به ریسک: {abs(s.target-s.entry)/s.risk:.2f}\n"
            f"سطح شکست: {readable(s.level)}\n"
            "H1: ساختار روند | M5: شکست و پولبک\n"
            "سیگنال آزمایشی است؛ معامله خودکار انجام نمی‌شود.")

def telegram(msg):
    token=os.environ.get("TELEGRAM_BOT_TOKEN")
    chat=os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise RuntimeError("متغیرهای TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID تنظیم نشده‌اند")
    # Never print the token or request URL.
    req=Request(f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps({"chat_id":chat,"text":msg}, ensure_ascii=False).encode(),
                headers={"Content-Type":"application/json"})
    try:
        with urlopen(req,timeout=20) as response:
            result=json.load(response)
        if not result.get("ok"):
            raise RuntimeError("Telegram API rejected message")
    except Exception as e:
        raise RuntimeError(f"ارسال تلگرام ناموفق ({type(e).__name__})") from None

def load_state(path):
    if not path.exists():
        return set()
    raw=json.loads(path.read_text())
    if not isinstance(raw,list) or not all(isinstance(s,str) for s in raw):
        raise ValueError("فایل وضعیت معتبر نیست")
    return set(raw)

def save_state(path,ids):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps(sorted(ids)),encoding="utf-8")
    tmp.replace(path)

def get_optional_h1(args):
    if not args.h1_csv:
        return None
    return read_csv(Path(args.h1_csv).read_text(encoding="utf-8-sig"), args.timezone,
                    args.h1_timestamps, H1, args.hour_offset)

def check(args):
    now=datetime.now(TEHRAN)
    if not session(now):
        return "خارج از ساعت فعالیت ۰۹ تا ۲۱ تهران."
    bars=[b for b in fetch_source(args) if b.start+M5<=now]
    if not bars:
        return "کندل بسته‌شده وجود ندارد."
    close=bars[-1].start+M5
    delay=now-close
    if delay>timedelta(minutes=args.fresh_minutes):
        return f"داده قدیمی است: آخرین بسته‌شدن {close.strftime('%Y-%m-%d %H:%M')} تهران؛ سیگنال صادر نشد."
    t,s=Strategy(bars,args,get_optional_h1(args)).at(len(bars)-1)
    if not s:
        trend_fa={"BUY":"صعودی","SELL":"نزولی","FLAT":"خنثی یا داده ناکافی"}[t]
        return f"{close.strftime('%H:%M')} | روند یک‌ساعته: {trend_fa} | بدون تأیید ورود."
    state=Path(args.state)
    ids=load_state(state)
    if s.id in ids:
        return f"{close.strftime('%H:%M')} | سیگنال تکراری، ارسال نشد."
    msg=message(s,args.unit)
    if args.telegram:
        telegram(msg)
    elif args.mode=="signal":
        # A console-only one-shot doesn't consume delivery state.
        return msg
    ids.add(s.id)
    save_state(state,ids)
    return msg

def outcome(trade,b):
    # For overnight gaps use the adverse open price on SL, conservative target fill.
    side,e,sl,tp=trade["side"],trade["entry"],trade["stop"],trade["target"]
    if side=="BUY":
        if b.o<=sl: return ("SL",b.o)
        if b.o>=tp: return ("TP",tp)
        if b.l<=sl: return ("SL",sl)
        if b.h>=tp: return ("TP",tp)
    else:
        if b.o>=sl: return ("SL",b.o)
        if b.o<=tp: return ("TP",tp)
        if b.h>=sl: return ("SL",sl)
        if b.l<=tp: return ("TP",tp)
    return None

def backtest(args):
    now=datetime.now(TEHRAN)
    all_bars=[b for b in fetch_source(args) if b.start+M5<=now]
    if len(all_bars)<120:
        raise ValueError("برای بک‌تست حداقل ۱۲۰ کندل بسته و ترجیحاً چند هفته داده لازم است")
    strategy=Strategy(all_bars,args,get_optional_h1(args))
    start=datetime.fromisoformat(args.start).date() if args.start else None
    end=datetime.fromisoformat(args.end).date() if args.end else None
    if start and end and start>end: raise ValueError("تاریخ شروع بعد از پایان است")
    seen=set()
    trades=[]
    active=[]
    pending=None
    for i,b in enumerate(all_bars):
        if pending:
            if b.start==pending.time and session(b.start) and (not end or b.start.date()<=end):
                s=pending
                e=b.o
                risk=e-s.stop if s.side=="BUY" else s.stop-e
                if risk>0:
                    tp=(math.ceil((e+args.rr*risk)/args.tick)*args.tick if s.side=="BUY"
                        else math.floor((e-args.rr*risk)/args.tick)*args.tick)
                    if tp>0:
                        t=dict(signal_time=s.time.isoformat(),entry_time=b.start.isoformat(),side=s.side,
                               entry=e,stop=s.stop,target=tp,risk=risk,exit_bar="",exit_price="",status="OPEN",net_r="")
                        trades.append(t); active.append(t)
            pending=None
        # OHLC does not reveal the sequence of touches: SL takes precedence.
        for t in active[:]:
            out=outcome(t,b)
            if out:
                status,price=out
                pnl=(price-t["entry"])*(1 if t["side"]=="BUY" else -1)-args.cost
                t.update(status=status,exit_price=price,exit_bar=b.start.isoformat(),net_r=round(pnl/t["risk"],6))
                active.remove(t)
        close=b.start+M5
        if (start and close.date()<start) or (end and close.date()>end):
            continue
        _,s=strategy.at(i)
        if s and s.id not in seen:
            seen.add(s.id)
            pending=s
    # Keep open trades visible, not counted as win/loss.
    fields=["signal_time","entry_time","side","entry","stop","target","risk","exit_bar","exit_price","status","net_r"]
    with Path(args.out).open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader(); writer.writerows(trades)
    done=[t for t in trades if t["status"]!="OPEN"]
    wins=sum(t["net_r"]>0 for t in done)
    losses=sum(t["net_r"]<0 for t in done)
    flat=len(done)-wins-losses
    # exit_bar is bar OPEN time; precise intrabar exit time is unknown.
    print(json.dumps({"total_entries":len(trades),"closed":len(done),"net_wins":wins,"net_losses":losses,
          "break_even":flat,"open":len(active),
          "win_rate_pct":round(100*wins/len(done),2) if done else None,
          "net_R":round(sum(t["net_r"] for t in done),4),
          "round_trip_cost_price_units":args.cost,"report":args.out},ensure_ascii=False,indent=2))

def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["signal","watch","backtest"])
    source=p.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv",help="local Chartix M5 CSV")
    source.add_argument("--url",help="authorized HTTPS endpoint returning the same CSV format (not a built-in Chartix API)")
    p.add_argument("--timezone",default="Asia/Tehran",help="timezone of timezone-less CSV timestamps")
    p.add_argument("--timestamps",choices=["open","close"],default="open")
    p.add_argument("--h1-csv",help="optional direct Chartix H1 CSV; otherwise aggregate M5")
    p.add_argument("--h1-timestamps",choices=["open","close"],default="open")
    p.add_argument("--hour-offset",type=int,choices=[0,5,10,15,20,25,30,35,40,45,50,55],default=30,
                   help="H1 start minute in Tehran; provisional Chartix visual observation: 30")
    p.add_argument("--rr",type=float,default=2)
    p.add_argument("--tick",type=float,default=10000,help="provisional price step from viewed candles; verify against actual CSV")
    p.add_argument("--retest-pct",type=float,default=.0005,help="fractional retest tolerance, default 0.05%%")
    p.add_argument("--max-wait",type=int,default=6)
    p.add_argument("--unit",default="واحد قیمت نمودار",help="price units; never assume rial/toman")
    p.add_argument("--fresh-minutes",type=float,default=7)
    p.add_argument("--telegram",action="store_true")
    p.add_argument("--state",default=".signal_state.json")
    p.add_argument("--interval",type=int,default=60,help="watch data refresh seconds")
    p.add_argument("--start",help="Gregorian YYYY-MM-DD (signal date Tehran)")
    p.add_argument("--end",help="Gregorian YYYY-MM-DD; open trades examined through last available data")
    p.add_argument("--cost",type=float,default=0,help="round-trip charge in price units; backtest")
    p.add_argument("--out",default="backtest.csv")
    return p

def main():
    p=parser(); args=p.parse_args()
    if not (math.isfinite(args.rr) and args.rr>0 and math.isfinite(args.tick) and args.tick>0
            and math.isfinite(args.retest_pct) and 0<=args.retest_pct<=.05 and 1<=args.max_wait<=30
            and args.interval>=30 and 0<args.fresh_minutes<=15 and math.isfinite(args.cost) and args.cost>=0):
        p.error("تنظیمات عددی نامعتبر")
    if args.mode=="backtest":
        backtest(args)
    elif args.mode=="signal":
        print(check(args))
    else:
        print("ربات تحلیل آب‌شده فعال شد؛ بدون ارسال سفارش.",flush=True)
        last=None
        while True:
            try: result=check(args)
            except Exception as e: result=f"خطای بررسی: {e}"
            if result!=last:
                print(result,flush=True); last=result
            time.sleep(args.interval)

if __name__=="__main__":
    try: main()
    except KeyboardInterrupt: print("\nمتوقف شد.")
    except Exception as e: print(f"خطا: {e}",file=sys.stderr); sys.exit(1)

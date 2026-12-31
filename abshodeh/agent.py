"""Isolated paper-only cash agent. Never print prices, endpoint URLs or exceptions in Actions."""
import os, time, sys, json
from datetime import datetime, timedelta
from urllib.request import Request,urlopen
from urllib.parse import urlencode
import bot

def now():
    return datetime.now(bot.TEHRAN)

def api(method, **fields):
    url='https://api.telegram.org/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/'+method
    with urlopen(Request(url,data=urlencode(fields).encode()),timeout=20) as res:
        obj=json.load(res)
    if not obj['ok']:
        raise RuntimeError("Telegram")
    return obj['result']

def options():
    return bot.parser().parse_args(['signal','--csv','telegram.csv'])

def report(bars, at, opts):
    closed=[b for b in bars if b.start+bot.M5<=at]
    if not closed:
        return 'کندل بسته‌شده نداریم.',None
    last=closed[-1]
    end=last.start+bot.M5
    if not 1_000_000 <= last.c <= 10_000_000_000:
        raise ValueError('unrecognized price scale')
    if not any(y.start-x.start==bot.M5 for x,y in zip(closed,closed[1:])):
        raise ValueError("not M5")
    head=f"آب‌شده نقدی | پایان کندل {end:%Y-%m-%d %H:%M} تهران | {bot.readable(last.c)}"
    if not bot.session(at) or not bot.session(last.start) or at-end>timedelta(minutes=7):
        return head+'\nخارج از ساعت یا داده قدیمی است. سیگنال صادر نشد.',None
    trend,s=bot.Strategy(closed,opts).at(len(closed)-1)
    if s and s.time==end:
        return bot.message(s,opts.unit),s.id
    direction={'BUY':'صعودی','SELL':'نزولی','FLAT':'خنثی یا داده ناکافی'}[trend]
    return head+'\nروند ساعتی '+direction+' | بدون تأیید ورود',None

import re

def allowed(message, owner):
    chat=message.get('chat',{})
    name=message.get('document',{}).get('file_name','')
    return (chat.get('type')=='private' and str(chat.get('id'))==owner
            and str(message.get('from',{}).get('id'))==owner
            and bool(re.fullmatch(r'AbshodeHazer_m5_CHARTIX(?: ?\(\d+\))?\.csv',name,re.I)))

def analyze(doc):
    if not 0<doc.get('file_size',0)<=19_000_000:
        raise ValueError('size')
    path=api('getFile',file_id=doc['file_id'])['file_path']
    url='https://api.telegram.org/file/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/'+path
    with urlopen(url,timeout=25) as data:
        raw=data.read(19_000_001)
    if len(raw)>19_000_000:
        raise ValueError('size')
    return report(bot.read_csv(raw.decode('utf-8-sig')),now(),options())

def poll(seen):
    owner=os.environ['TELEGRAM_CHAT_ID']
    for item in api('getUpdates',limit=100,timeout=0):
        msg=item.get('message',{})
        if not allowed(msg,owner) or item['update_id'] in seen:
            continue
        if not 0<=now().timestamp()-msg.get('date',0)<300:
            continue
        seen.add(item['update_id'])
        try:
            body,key=analyze(msg['document'])
        except Exception:
            body,key='آب‌شده نقدی | دریافت یا خواندن فایل ناموفق بود. فایل اصلی CSV پنج دقیقه را بررسی کن.',None
        if key and key in seen:
            continue
        bot.telegram(body)
        if key:
            seen.add(key)

def run():
    if api('getWebhookInfo')['url']:
        sys.exit('Webhook active. No polling.')
    seen=set()
    poll(seen)
    print('File check complete')

if __name__=='__main__':
    try:
        run()
    except Exception as exc:
        sys.exit('Agent stopped: '+type(exc).__name__)

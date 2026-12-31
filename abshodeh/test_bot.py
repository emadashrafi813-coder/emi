import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
import bot

def makebar(i,o,h,l,c,t=None):
    return bot.Bar((t or datetime(2026,12,20,10,tzinfo=bot.TEHRAN))+i*bot.M5,o,h,l,c)

def fixture():
    # Synthetic candles only. NOT real market data.
    values=[(100,103,98,101),(101,105,99,104),(104,110,103,106),
            (105,106,95,96),(96,100,90,94),(95,104,94,101),
            (101,108,100,105),(105,106,98,99),(99,102,94,96),
            (97,104,96,103),(103,107,101,104),(104,113,102,111),
            (109,112,108,110)]
    return [makebar(i,*v) for i,v in enumerate(values)]

class PriceActionTests(unittest.TestCase):
    def test_timezone_and_close(self):
        raw="timestamp,open,high,low,close\n2026-12-20T07:05:00Z,100,110,90,105\n"
        b=bot.read_csv(raw,timestamps="close")[0]
        self.assertEqual((b.start.hour,b.start.minute),(10,30))
    def test_date_and_time(self):
        raw="Date;Time;Open;High;Low;Close\n2026/12/20;10:00;100;110;90;105\n"
        self.assertEqual(bot.read_csv(raw)[0].c,105)
    def test_invalid_ohlc(self):
        with self.assertRaises(ValueError):
            bot.read_csv("time,open,high,low,close\n2026-12-20 10:00,10,9,8,11")
    def test_hour_complete(self):
        bars=[makebar(i,100,101+i,99,100+i) for i in range(12)]
        self.assertEqual(len(bot.aggregate_h1(bars)),1)
        self.assertEqual(bot.aggregate_h1(bars)[0].h,112)
        self.assertEqual(bot.aggregate_h1(bars[:-1]),[])
        self.assertEqual(bot.aggregate_h1(bars[:3]+bars[4:]),[])
    def test_chartix_hour_offset(self):
        t=datetime(2026,12,20,10,30,tzinfo=bot.TEHRAN)
        bars=[makebar(i,100,105,95,101,t=t) for i in range(12)]
        result=bot.aggregate_h1(bars,30)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].start,t)
        self.assertEqual(bot.aggregate_h1(bars,0),[])
    def test_h1_csv(self):
        raw="Date,Time,Open,High,Low,Close\n20261220,103000,100,110,90,105"
        b=bot.read_csv(raw,period=bot.H1,offset_minutes=30)[0]
        self.assertEqual((b.start.hour,b.start.minute),(10,30))
        with self.assertRaises(ValueError):
            bot.read_csv(raw,period=bot.H1,offset_minutes=0)
    def test_compact_m5_time(self):
        raw="Date,Time,Open,High,Low,Close\n20261220,90500,100,110,90,105"
        b=bot.read_csv(raw)[0]
        self.assertEqual((b.start.hour,b.start.minute),(9,5))
    def test_future_h1_not_visible(self):
        bars=fixture()
        h1=[bot.Bar(bars[-1].start+bot.H1,100,110,90,105)]
        args=SimpleNamespace(hour_offset=30)
        self.assertEqual(bot.Strategy(bars,args,h1).at(len(bars)-1),("FLAT",None))
    def test_pivot_no_lookahead(self):
        f=fixture()
        self.assertNotIn((2,110),bot.pivots(f[:4])[0])
        self.assertIn((2,110),bot.pivots(f[:5])[0])
    def test_session(self):
        t=datetime(2026,12,20,9,tzinfo=bot.TEHRAN)
        self.assertTrue(bot.session(t))
        self.assertFalse(bot.session(t-timedelta(minutes=1)))
        self.assertFalse(bot.session(t+timedelta(hours=12)))
    def test_buy(self):
        s=bot.scan_entry(fixture(),"BUY")
        self.assertIsNotNone(s)
        self.assertLess(s.stop,s.entry)
        self.assertGreaterEqual((s.target-s.entry)/s.risk,2)
        self.assertEqual(s.level,108)
    def test_sell(self):
        f=[bot.Bar(b.start,200-b.o,200-b.l,200-b.h,200-b.c) for b in fixture()]
        s=bot.scan_entry(f,"SELL")
        self.assertIsNotNone(s)
        self.assertGreater(s.stop,s.entry)
        self.assertLess(s.target,s.entry)
    def test_repeated_retest(self):
        f=fixture()+[makebar(13,109,112,108,110)]
        self.assertIsNone(bot.scan_entry(f,"BUY"))
    def test_no_bos_no_signal(self):
        self.assertIsNone(bot.scan_entry(fixture()[:-1],"BUY"))
        self.assertIsNone(bot.scan_entry(fixture(),"FLAT"))
    def test_gap(self):
        f=fixture()
        b=f[-1]
        f[-1]=bot.Bar(b.start+bot.M5,b.o,b.h,b.l,b.c)
        self.assertIsNone(bot.scan_entry(f,"BUY"))
    def test_both_hit(self):
        b=makebar(0,100,125,85,110)
        self.assertEqual(bot.outcome(dict(side="BUY",entry=100,stop=90,target=120),b),("SL",90))
    def test_gap_stop(self):
        b=makebar(0,85,125,80,110)
        self.assertEqual(bot.outcome(dict(side="BUY",entry=100,stop=90,target=120),b),("SL",85))

if __name__=="__main__":
    unittest.main()

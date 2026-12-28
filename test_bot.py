import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
import bot_liquidity_structure_v4 as bot

class Windows(unittest.TestCase):
    def t(self, date, time):
        return datetime.fromisoformat(date+'T'+time).replace(tzinfo=bot.TEHRAN)
    def test_first(self):
        w=bot.run_window("first",self.t("2026-12-28","19:13"))
        self.assertIsNone(bot.scoped_session(w[0]-timedelta(minutes=1),w))
        self.assertEqual(bot.scoped_session(w[0],w),w[1])
        self.assertIsNone(bot.scoped_session(w[1],w))
        self.assertEqual(bot.lower_width(w[1]),15)
    def test_second_midnight(self):
        w=bot.run_window("second",self.t("2026-12-28","21:43"))
        self.assertEqual(bot.scoped_session(self.t("2026-12-29","00:15"),w),w[1])
        self.assertIsNone(bot.scoped_session(self.t("2026-12-28","21:59"),w))
        self.assertEqual(bot.lower_width(w[1]),15)
        self.assertEqual(bot.run_window("second",self.t("2026-12-29","00:15")),w)
    def test_friday(self):
        w=bot.run_window("second",self.t("2026-12-25","21:43"))
        self.assertEqual(bot.scoped_session(self.t("2026-12-26","00:15"),w),w[1])
    def test_invalid_start(self):
        for d,t in [("2026-12-26","19:30"),("2026-12-28","15:00"),("2026-12-28","22:00")]:
            with self.assertRaises(ValueError):
                bot.run_window("first",self.t(d,t))
    def test_completed_candles(self):
        t=self.t("2026-12-28","20:30").astimezone(bot.UTC)
        b=bot.Bar(t,100,101,99,100)
        self.assertEqual(bot.native_complete({t:b},t+timedelta(minutes=59),60,48),[])
        self.assertEqual(bot.native_complete({t:b},t+timedelta(minutes=60),60,48),[b])
    def test_exit_after_settlement(self):
        w=bot.run_window("first",self.t("2026-12-28","19:13"))
        with tempfile.TemporaryDirectory() as d:
            with patch.dict(os.environ,{"PRICE_SOURCE":"biquote","TELEGRAM_BOT_TOKEN":"test","TELEGRAM_CHAT_ID":"1","STRUCTURE_V4_BOT_DB":os.path.join(d,"db.sqlite3")}):
                with patch.object(bot,"now",return_value=w[1]+timedelta(minutes=4)), patch.object(bot,"fetch_biquote_bars") as fetch:
                    bot.live(w)
                    fetch.assert_not_called()

if __name__=="__main__":
    unittest.main()

import unittest
from unittest.mock import patch
import agent
import bot

class Guard(unittest.TestCase):
    def test_private(self):
        m=dict(chat=dict(type='private',id=123),document=dict(file_name='AbshodeHazer_m5_CHARTIX.csv'))
        m['from']=dict(id=123)
        self.assertTrue(agent.allowed(m,'123'))
        self.assertFalse(agent.allowed(m,'124'))
        m['document']['file_name']='OANDA_m5_CHARTIX.csv'
        self.assertFalse(agent.allowed(m,'123'))
    def test_webhook(self):
        with patch('agent.api',return_value={'url':'active'}) as fake,self.assertRaises(SystemExit):
            agent.run()
        fake.assert_called_once_with('getWebhookInfo')
    def test_stale(self):
        t=bot.datetime(2026,12,30,12,0,tzinfo=bot.TEHRAN)
        bars=[bot.Bar(t+i*bot.M5,*([100000000]*4)) for i in range(2)]
        self.assertIn('قدیمی',agent.report(bars,t+bot.H1,agent.options())[0])

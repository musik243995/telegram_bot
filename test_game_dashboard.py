import unittest
import json
from game_dashboard import (
    validate_rewards, reward_settings, daily_xp, transfer_flags, safe_before,
    USER_WRITE, Dashboard, record_transfer, MAX_UID
)


class MemoryCursor:
    def __init__(self, results):
        self.results=iter(results)
        self.calls=[]
    def execute(self,sql,params=()):
        self.calls.append((sql,params))
    def fetchone(self):
        return next(self.results)


class DashboardTests(unittest.TestCase):
    def test_default_and_event_rewards(self):
        self.assertEqual(daily_xp(reward_settings(MemoryCursor([None]),100),False),100)
        self.assertEqual(daily_xp(reward_settings(MemoryCursor([None]),100),True),200)
        vals=validate_rewards(dict(daily_xp=120,premium_xp=250,event_name="Festival",event_bonus=90,duration_hours=2),100)
        self.assertEqual(vals["event_until"],7300)
        settings=reward_settings(MemoryCursor([(json.dumps(vals),)]),101)
        self.assertEqual(daily_xp(settings,False),210)
        self.assertEqual(daily_xp(settings,True),340)
        expired=reward_settings(MemoryCursor([(json.dumps(vals),)]),7300)
        self.assertFalse(expired["event_active"])
        self.assertEqual(daily_xp(expired,True),250)

    def test_invalid_settings_rejected(self):
        base=dict(daily_xp=100,premium_xp=200,event_name="Event",event_bonus=100,duration_hours=1)
        for key,value in [("daily_xp",-1),("premium_xp",False),("premium_xp",50),("duration_hours",169),("event_name",""),("event_bonus",0),("event_bonus",1001),("daily_xp",1.5)]:
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                validate_rewards(dict(base,**{key:value}),100)

    def test_transfer_detection_no_automatic_bans(self):
        self.assertEqual(transfer_flags(1,100,0,False),[])
        self.assertEqual(transfer_flags(1_000_000_000,1_000_000_000,4,True),["large","drain","rapid","reverse"])
        self.assertEqual(transfer_flags(100_000_000,1_000_000_000,0,False),[])
        self.assertEqual(transfer_flags(110,1000,4,False),["rapid"])
        c=MemoryCursor([(4,),(True,)])
        f=record_transfer(c,1,2,50,100)
        self.assertEqual(f,["rapid","reverse"])
        self.assertEqual(c.calls[-1][1],(1,2,50,f))
        self.assertIn("INSERT INTO game_transfer_log",c.calls[-1][0])

    def test_cursor_validation(self):
        self.assertEqual(safe_before(None),MAX_UID)
        self.assertEqual(safe_before("12"),12)
        for v in ["0","-1","not a number",str(MAX_UID+1)]:
            with self.assertRaises(ValueError):safe_before(v)
        self.assertTrue(USER_WRITE.search("UPDATE users SET balance=balance+1"))
        self.assertTrue(USER_WRITE.search("WITH x AS (SELECT 1) UPDATE users SET coins=0"))
        self.assertFalse(USER_WRITE.search("SELECT balance FROM users"))

if __name__=="__main__": unittest.main()

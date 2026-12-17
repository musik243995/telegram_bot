import unittest
from unittest.mock import MagicMock
from admin_operations import (Operations, FEATURES, FP_FEATURES, WEB_FEATURES,
                              HOME, NOTICE_ID, bot_feature, validate_action,
                              validate_home, normalize_settings)

class TestOperations(unittest.TestCase):
    def test_safe_feature_allowlist(self):
        self.assertEqual(bot_feature("action","fp:open:common"),"cases")
        self.assertEqual(bot_feature("market_callback","fp:market:all:0"),"market")
        self.assertEqual(bot_feature("list_price"),"market")
        self.assertEqual(bot_feature("gift_finish","gift:yes:token"),"gifts")
        self.assertEqual(bot_feature("transfer_money"),"transfers")
        self.assertIsNone(bot_feature("action","fp:unlist:1"))
        self.assertNotIn("/api/market/cancel_sim",WEB_FEATURES)
        self.assertNotIn("/api/battle/state",WEB_FEATURES)

    def test_strict_configuration(self):
        self.assertEqual(validate_action("feature",{"key":"cases","enabled":False}),{"key":"cases","enabled":False})
        for payload in ({"key":"unknown","enabled":True},{"key":"market","enabled":1},None):
            with self.assertRaises(ValueError):validate_action("feature",payload)
        with self.assertRaises(ValueError):validate_action("maintenance",{"enabled":"false"})
        with self.assertRaises(ValueError):validate_action("sql",{"text":"DELETE"})

    def test_schedule_payloads(self):
        self.assertEqual(validate_action("news",{"title":"  Новость ","body":"Текст"}),{"title":"Новость","body":"Текст"})
        self.assertEqual(validate_action("event",{"title":"Выходные","bonus":100,"hours":24})["hours"],24)
        for bonus,hours in ((0,24),(1001,24),(100,169),(True,1)):
            with self.assertRaises(ValueError):validate_action("event",{"title":"Событие","bonus":bonus,"hours":hours})

    def test_home_validation(self):
        self.assertEqual(validate_home(["cases","pass"]),["cases","pass"])
        self.assertEqual(validate_home([]),[])
        for bad in (None,["cases","cases"],["unknown"],[{}],"cases"):
            with self.assertRaises(ValueError):validate_home(bad)
        self.assertEqual(set(validate_home(list(HOME))),set(HOME))

    def test_settings_defaults(self):
        s=normalize_settings((True,{"market":False},True))
        self.assertTrue(s["maintenance"])
        self.assertTrue(s["alerts"])
        self.assertFalse(s["features"]["market"])
        self.assertTrue(s["features"]["cases"])
        self.assertEqual(set(s["features"]),set(FEATURES))

    def test_notice_ids(self):
        for value in ("market:2","daily:2026-12-17","transfer:12","support:30","news:15"):
            self.assertTrue(NOTICE_ID.fullmatch(value))
        for value in ("someone:2","news:<script>","transfer:1;DROP TABLE","market:"+("1"*40)):
            self.assertFalse(NOTICE_ID.fullmatch(value))

    def test_schedule_executes_once_and_locks(self):
        cursor=MagicMock()
        # Due row for first iteration, then no pending row.
        cursor.fetchone.side_effect=[(True,),(3,7,"news",{"title":"Hi","body":"Test"}),(True,),None]
        db=MagicMock()
        db.__enter__.return_value=db
        db.cursor.return_value=cursor
        ops=Operations(lambda:db);ops.ready=True
        ops.refresh=MagicMock(return_value={})
        ops.run_due()
        sqls=[x.args[0] for x in cursor.execute.call_args_list]
        self.assertTrue(any("pg_try_advisory_xact_lock" in s for s in sqls))
        self.assertTrue(any("FOR UPDATE SKIP LOCKED" in s for s in sqls))
        self.assertEqual(sum("INSERT INTO hub_news" in s for s in sqls),1)
        self.assertEqual(sum("status='done'" in s for s in sqls),1)
        db.commit.assert_called_once()

    def test_bad_job_rolls_back_savepoint(self):
        cursor=MagicMock()
        cursor.fetchone.side_effect=[(True,),(4,7,"invalid",{}),(True,),None]
        db=MagicMock();db.__enter__.return_value=db;db.cursor.return_value=cursor
        ops=Operations(lambda:db);ops.ready=True;ops.refresh=MagicMock()
        ops.run_due()
        sqls=[x.args[0] for x in cursor.execute.call_args_list]
        self.assertIn("ROLLBACK TO SAVEPOINT job",sqls)
        self.assertTrue(any("status='failed'" in s for s in sqls))

    def test_private_chart_and_search_query_parameters(self):
        c=MagicMock();db=MagicMock();db.__enter__.return_value=db;db.cursor.return_value=c
        ops=Operations(lambda:db);ops.ready=True
        c.fetchone.return_value=(9223372036854775807,)
        c.fetchall.return_value=[("2026-12-16",9223372036854775807)]
        result=ops.balance_chart(71,7)
        self.assertEqual(result["current"],"9223372036854775807")
        self.assertEqual(result["points"][0]["balance"],result["current"])
        self.assertEqual(c.execute.call_args.args[1],(71,7))
        c.fetchall.return_value=[]
        ops.search_nfts(71,"Звезда #12")
        sql,args=c.execute.call_args.args
        self.assertIn("i.uid=%s OR i.market_price IS NOT NULL",sql)
        self.assertEqual(args[0],71);self.assertEqual(args[4],12)

if __name__=="__main__":unittest.main()

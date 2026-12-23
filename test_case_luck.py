import sqlite3
import unittest
from test_case_catalog import Cursor
import case_catalog as cc


class LuckTests(unittest.TestCase):
    def test_event(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript(cc.SCHEMA.replace('::jsonb','')+'CREATE TABLE game_admin_audit(actor INTEGER,action TEXT,detail TEXT);')
            c=Cursor(db)
            for invalid in ({'x':3,'minutes':10},{'x':4,'minutes':0},{'x':True},{'x':2,'minutes':10081}):
                with self.assertRaises(ValueError):
                    cc.set_luck(c,1,invalid,100)
            self.assertEqual(cc.set_luck(c,1,{'x':2,'minutes':1},100)['end'],160)
            self.assertEqual(cc.luck_state(c,159)['x'],2)
            self.assertEqual(cc.luck_state(c,160)['x'],1)
            cc.set_luck(c,1,{'x':4,'minutes':30},200)
            self.assertEqual(cc.luck_state(c,201)['x'],4)
            self.assertEqual(cc.set_luck(c,1,{'x':1},202)['x'],1)
            self.assertEqual(db.execute('SELECT count(*) FROM game_admin_audit').fetchone()[0],3)

    def test_odds(self):
        for pool in cc.BASE_CATALOG.values():
            pool=sorted(pool,key=lambda i:i['price'])
            total=sum(i['weight'] for i in pool)
            for x in (1,2,4):
                result=cc.boosted(pool,x)
                self.assertAlmostEqual(sum(i['weight'] for i in result),total)
                for i,r in zip(pool[-3:],result[-3:]):
                    self.assertAlmostEqual(r['weight'],i['weight']*x)
                self.assertLessEqual(sum(i['weight'] for i in result[-3:])/total,.28000001)

    def test_cap(self):
        pool=[{'price':i,'weight':1} for i in range(20)]
        self.assertAlmostEqual(sum(i['weight'] for i in cc.boosted(pool,4)[-3:])/20,.28)

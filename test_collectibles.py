"""Offline regression tests for collectible transactions.

SQLite executes the same mutations with PostgreSQL's row-lock syntax removed.
Production transaction isolation / concurrent locking still requires PostgreSQL.
"""
import json
import re
import sqlite3
import unittest
from pathlib import Path
from collectibles import (ALBUM_XP, MAX_PRICE, album_state, collectible_mutate,
                          parse_price, profile_title, seller_proceeds)

CAT = json.loads(Path(__file__).with_name("flippy_catalog.json").read_text())


class CursorAdapter:
    def __init__(self, conn):
        self.c = conn.cursor()
    def execute(self, sql, parameters=()):
        sql = re.sub(r" FOR UPDATE\b", "", sql)
        self.c.execute(sql.replace("%s", "?"), parameters)
    def fetchone(self):
        return self.c.fetchone()
    def fetchall(self):
        return self.c.fetchall()


class CollectiblesTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.create_function("NOW", 0, lambda: "2026-12-16")
        self.db.executescript("""
        CREATE TABLE users(user_id INTEGER PRIMARY KEY,balance INTEGER,banned INTEGER DEFAULT 0);
        CREATE TABLE fp_chat_items(id INTEGER PRIMARY KEY,uid INTEGER,slug TEXT,name TEXT,serial INTEGER,tier TEXT,sold BOOLEAN DEFAULT 0,market_price INTEGER,listed_at TEXT,locked BOOLEAN DEFAULT FALSE);
        CREATE TABLE fp_profiles(uid INTEGER PRIMARY KEY,favorite_id INTEGER);
        CREATE TABLE fp_chat_players(uid INTEGER PRIMARY KEY,xp INTEGER DEFAULT 0);
        CREATE TABLE fp_album_claims(uid INTEGER,tier TEXT,PRIMARY KEY(uid,tier));
        CREATE TABLE fp_market_sales(item_id INTEGER,seller_id INTEGER,buyer_id INTEGER,price INTEGER,fee INTEGER);
        INSERT INTO users VALUES(1,1000,0),(2,2000000000,0),(3,0,0);
        INSERT INTO fp_chat_players(uid) VALUES(1),(2),(3);
        INSERT INTO fp_chat_items(id,uid,slug,name,serial,tier) VALUES(11,1,'instantramen','Instant Ramen',42,'common');
        """)
        self.c = CursorAdapter(self.db)

    def tearDown(self):
        self.db.close()

    def action(self,u,op,*args):
        with self.db:
            return collectible_mutate(self.c,u,op,["fp",op,*map(str,args)],CAT)

    def read(self,sql):
        return self.db.execute(sql).fetchall()

    def test_price_and_fee(self):
        for raw,n in [("1ккккк",10**15),("1квд",10**15),("1ккк",10**9),("1,25ккк",1250000000),("1 000",1000),(str(MAX_PRICE),MAX_PRICE)]:
            self.assertEqual(parse_price(raw),n)
        for raw in ["0","-1","1.1","NaN","Infinity","1e9","1кккккк",str(MAX_PRICE+1)]:
            self.assertIsNone(parse_price(raw))
        self.assertEqual(seller_proceeds(1000000000),950000000)
        self.assertEqual(seller_proceeds(101),96)

    def test_market_atomic_happy_path_and_repeat(self):
        self.assertIn("не принадлежит",self.action(2,"favorite",11))
        self.assertIn("обновлён",self.action(1,"favorite",11))
        self.assertIn("недоступен",self.action(2,"list",11,"1ккк"))
        self.assertIn("выставлен",self.action(1,"list",11,"1ккк"))
        self.assertIn("собственный",self.action(1,"buy",11,1000000000))
        self.assertIn("Цена изменилась",self.action(2,"buy",11,900000000))
        self.assertIn("Недостаточно",self.action(3,"buy",11,1000000000))
        self.assertIn("Куплен",self.action(2,"buy",11,1000000000))
        self.assertEqual(self.read("SELECT uid,market_price FROM fp_chat_items"),[(2,None)])
        self.assertEqual(self.read("SELECT balance FROM users ORDER BY user_id"),[(950001000,),(1000000000,),(0,)])
        self.assertEqual(self.read("SELECT seller_id,buyer_id,price,fee FROM fp_market_sales"),[(1,2,1000000000,50000000)])
        self.assertEqual(self.read("SELECT * FROM fp_profiles"),[])
        self.assertIn("уже продан",self.action(3,"buy",11,1000000000))
        self.assertEqual(len(self.read("SELECT * FROM fp_market_sales")),1)

    def test_unlist_and_ban(self):
        self.action(1,"list",11,1000000)
        self.assertIn("недоступен",self.action(2,"unlist",11))
        self.db.execute("UPDATE users SET banned=1 WHERE user_id=1")
        self.assertIn("недоступна",self.action(2,"buy",11,1000000))
        self.assertIn("снят",self.action(1,"unlist",11))
        self.assertIn("уже продан",self.action(2,"buy",11,1000000))
        self.assertEqual(self.read("SELECT uid,market_price FROM fp_chat_items"),[(1,None)])

    def test_retired_items_keep_album_credit_without_renaming(self):
        for tier, old, replacement in [("secret","diamondcrown","durovsglasses"),
                                       ("winter","plushpepe","hangingstar")]:
            for item in CAT[tier]:
                slug = old if item["slug"] == replacement else item["slug"]
                self.db.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,tier) VALUES(1,?,?,1,?)",(slug,slug,tier))
            items=[{"tier":t,"slug":s} for t,s in self.read("SELECT tier,slug FROM fp_chat_items")]
            album=next(a for a in album_state(CAT,items,set()) if a["tier"]==tier)
            stamp=next(i for i in album["items"] if i["slug"]==replacement)
            self.assertTrue(stamp["owned"])
            self.assertTrue(stamp["legacy_credit"])
            self.assertEqual(album["owned"],10)
            self.assertIn("собрана",self.action(1,"album_claim",tier))
            self.assertIn((old,),self.read("SELECT slug FROM fp_chat_items"))
        album=album_state(CAT,[{"tier":"secret","slug":"plushpepe"}],set())
        self.assertEqual(next(a for a in album if a["tier"]=="winter")["owned"],0)

    def test_album_reward_once_and_duplicates(self):
        self.assertIn("Соберите",self.action(1,"album_claim","common"))
        for i,item in enumerate(CAT["common"][1:],100):
            self.db.execute("INSERT INTO fp_chat_items(id,uid,slug,name,serial,tier) VALUES(?,1,?,?,1,'common')",(i,item["slug"],item["name"]))
        self.assertIn("собрана",self.action(1,"album_claim","common"))
        self.assertIn("уже получена",self.action(1,"album_claim","common"))
        self.assertEqual(self.read("SELECT xp FROM fp_chat_players WHERE uid=1"),[(ALBUM_XP["common"],)])
        self.assertEqual(len(self.read("SELECT * FROM fp_chat_items")),10)
        items=[{"tier":"common","slug":"instantramen"}]*15
        album=album_state(CAT,items,{"common"})
        self.assertEqual(album[0]["owned"],1)
        self.assertTrue(album[0]["claimed"])
        self.assertEqual(profile_title(album),"Коллекционер")

    def test_transaction_rollback(self):
        self.action(1,"list",11,1000000000)
        self.db.execute("DROP TABLE fp_market_sales")
        self.db.commit()
        with self.assertRaises(sqlite3.OperationalError):
            self.action(2,"buy",11,1000000000)
        self.assertEqual(self.read("SELECT uid,market_price FROM fp_chat_items"),[(1,1000000000)])
        self.assertEqual(self.read("SELECT balance FROM users ORDER BY user_id"),[(1000,),(2000000000,),(0,)])


if __name__=="__main__":
    unittest.main()

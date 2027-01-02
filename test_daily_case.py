"""Daily free case, pricing, SQL reset and stale admin permissions."""
import ast
import contextlib
import concurrent.futures
import json
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
import daily_case as dc
import case_catalog as cc
from cosmetic_style import BACKGROUNDS

class Cursor:
    def __init__(self,db,day):
        self.db=db;self.day=day;self.c=db.cursor()
    def execute(self,sql,params=()):
        sql=sql.replace("(NOW() AT TIME ZONE 'UTC')::date","'"+self.day+"'").replace(" FOR UPDATE","").replace("%s","?")
        return self.c.execute(sql,params)
    def fetchone(self):
        row=self.c.fetchone()
        if row and self.c.description[0][0]=="revision":return row[0],json.loads(row[1])
        return row
    def fetchall(self):return self.c.fetchall()

class FreeCaseTests(unittest.TestCase):
    def test_exact_catalog_chances_and_unique_slugs(self):
        catalog=cc.BASE_CATALOG
        pool=catalog[dc.TIER]
        self.assertEqual(len(pool),10)
        self.assertEqual([i["name"] for i in pool], [
            "Hoarse Horse • Gzhel", "Hoarse Horse • Chromium",
            "Hoarse Horse • Amethyst", "Hoarse Horse • Emerald",
            "Hoarse Horse • Crystal", "Hoarse Horse • Gold Rush",
            "Hoarse Horse • Prismatic", "Hoarse Horse • Borealis",
            "Hoarse Horse • Dark Steed", "Hoarse Horse • Nightbreaker",
        ])
        self.assertEqual([i["weight"] for i in pool],[33.3,26.6,20,6,5,3.5,2.5,1.9,1,.2])
        self.assertEqual([i["price"] for i in pool], [n*10_000 for n in (100,106,110,116,122,130,140,153,178,500)])
        self.assertTrue(all(i["reference"].endswith("-hoarse-horse") for i in pool))
        self.assertEqual(sum(Decimal(str(i["weight"])) for i in pool),Decimal(100))
        self.assertEqual(pool[-1]["slug"],dc.JACKPOT_SLUG)
        self.assertEqual(pool[-1]["price"],dc.JACKPOT_PRICE)
        self.assertEqual(Decimal(str(pool[-1]["weight"])),Decimal(".2"))
        self.assertEqual(dc.NORMAL_MAX, 1_920_000)
        import season
        for item,nxt in zip(pool,pool[1:]):
            self.assertLess(item["price"],item["max_price"])
            self.assertLess(item["max_price"],nxt["price"])
        for cat in season.PAID_CASES["cats"]:
            self.assertFalse(any(i["price"]<=cat["price"]<=i.get("max_price",i["price"]) for i in pool))
        slugs=[i["slug"] for group in catalog.values() for i in group]
        self.assertEqual(len(set(slugs)),len(slugs))

    def test_retired_daily_items_keep_art_and_album_credit(self):
        from nft_art import LEGACY_DAILY_REPLACEMENTS, preview_for
        from collectibles import album_state
        for old,new in LEGACY_DAILY_REPLACEMENTS.items():
            self.assertIsNotNone(preview_for(old))
            owned=[{"tier":dc.TIER,"slug":old}]
            album=next(a for a in album_state(cc.BASE_CATALOG,owned,set()) if a["tier"]==dc.TIER)
            stamp=next(i for i in album["items"] if i["slug"]==new)
            self.assertTrue(stamp["owned"] and stamp["legacy_credit"])
    def test_limit_rollover_and_rollback(self):
        with sqlite3.connect(":memory:") as db:
            db.executescript(dc.SCHEMA)
            c=Cursor(db,"2026-12-19")
            for expected in range(9,-1,-1):
                self.assertEqual(dc.consume(c,1),expected)
            self.assertIsNone(dc.consume(c,1))
            self.assertEqual(dc.consume(c,2),9)
            db.commit()
            c.day="2026-12-20"
            self.assertEqual(dc.consume(c,1),9)
            db.rollback()
            self.assertEqual(dc.consume(c,1),9)
            self.assertEqual(dc.consume(c,1),8)
            c.day="2026-12-19"
            self.assertIsNone(dc.consume(c,1))  # old-day request cannot reset tomorrow

    def test_atomic_concurrent_reservations(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"quota.db"
            with sqlite3.connect(path) as db:db.executescript(dc.SCHEMA)
            def open_one(_):
                with sqlite3.connect(path,timeout=10) as db:
                    return dc.consume(Cursor(db,"2026-12-19"),77)
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                results=list(ex.map(open_one,range(35)))
            self.assertEqual(sorted(x for x in results if x is not None),list(range(10)))
            self.assertEqual(results.count(None),25)

    def test_actual_mint_path_uses_no_keys_and_rolls_back_reservation(self):
        with sqlite3.connect(":memory:") as db:
            db.executescript(dc.SCHEMA+"""
                CREATE TABLE fp_case_luck(id INTEGER PRIMARY KEY,multiplier INTEGER,expires INTEGER); CREATE TABLE fp_case_settings(id INTEGER PRIMARY KEY,revision INTEGER,definitions TEXT);
                INSERT INTO fp_case_settings VALUES(1,0,'{}');
                CREATE TABLE users(user_id BIGINT PRIMARY KEY,banned INTEGER);
                INSERT INTO users VALUES(1,0),(2,1);
                CREATE TABLE fp_chat_keys(uid BIGINT,tier TEXT,n INTEGER,PRIMARY KEY(uid,tier));
                CREATE TABLE fp_chat_serial(slug TEXT PRIMARY KEY,n INTEGER);
                CREATE TABLE fp_chat_items(id INTEGER PRIMARY KEY,uid BIGINT,slug TEXT,name TEXT,serial INTEGER,price BIGINT,tier TEXT,background TEXT,UNIQUE(slug,serial));
            """)
            c=Cursor(db,"2026-12-19")
            @contextlib.contextmanager
            def tx():
                with db:yield c
            module=ast.parse(Path("flippy_chat.py").read_text())
            node=next(n for n in ast.walk(module) if isinstance(n,ast.FunctionDef) and n.name=="mutate")
            import random
            scope=dict(cc=cc,dc=dc,tx=tx,player=lambda *a:(0,False,None),kb=lambda x:x,event=lambda *a:None,money=str,random=random)
            exec(compile(ast.Module(body=[node],type_ignores=[]),"flippy_chat.py","exec"),scope)
            action=scope["mutate"]
            with patch.object(random,"choices",return_value=[cc.BASE_CATALOG[dc.TIER][-1]]),patch.object(dc,"choose_background",return_value="Чёрный"):
                for k in range(10):
                    result=action(1,["fp","open",dc.TIER])
                    self.assertEqual(result[2][0],dc.TIER)
                    self.assertIn(f"Осталось сегодня: {9-k}/10",result[0])
                self.assertIn("Все 10",action(1,["fp","open",dc.TIER])[0])
                self.assertIsNone(action(2,["fp","open",dc.TIER])[2])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM fp_chat_items").fetchone()[0],10)
                self.assertEqual(db.execute("SELECT MIN(price) FROM fp_chat_items").fetchone()[0],dc.JACKPOT_PRICE)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM fp_chat_keys").fetchone()[0],0)
                c.day="2026-12-20"
                db.execute("DROP TABLE fp_chat_items");db.commit()
                with self.assertRaises(sqlite3.OperationalError):
                    action(1,["fp","open",dc.TIER])
                self.assertEqual(db.execute("SELECT day,used FROM fp_free_case_quota WHERE uid=1").fetchone(),("2026-12-19",10))

    def test_prices_depend_on_background_serial_and_index_without_jackpot_inflation(self):
        self.assertIn("Чёрный",BACKGROUNDS)
        item=cc.BASE_CATALOG[dc.TIER][0]
        with patch.object(dc,"collectible_traits",return_value={"rarity":{"score":20}}):
            p=dc.mint_price(item,dc.TIER,999,"Ледяной синий")
            self.assertGreater(dc.mint_price(item,dc.TIER,999,"Чёрный"),p)
            self.assertGreater(dc.mint_price(item,dc.TIER,1,"Ледяной синий"),p)
        with patch.object(dc,"collectible_traits",return_value={"rarity":{"score":80}}):
            self.assertGreater(dc.mint_price(item,dc.TIER,999,"Ледяной синий"),p)
            self.assertEqual(dc.mint_price(cc.BASE_CATALOG[dc.TIER][-2],dc.TIER,1,"Чёрный"),dc.NORMAL_MAX)
        self.assertEqual(dc.mint_price(cc.BASE_CATALOG[dc.TIER][-1],dc.TIER,1,"Чёрный"),dc.JACKPOT_PRICE)

if __name__=="__main__":unittest.main()

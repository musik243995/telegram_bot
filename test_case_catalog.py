"""Offline tests of the persisted case editor, opening logic and health metrics.
SQLite substitutes PostgreSQL's JSONB/row-lock syntax for transaction tests.
Actual PostgreSQL migrations and concurrent transactions must also be checked on deploy.
"""
import ast
import base64
import contextlib
import io
import json
import random
import re
import sqlite3
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from PIL import Image,ImageDraw
import case_catalog as cc
import daily_case as dc
from collectibles import album_state, collectible_mutate
from ops_monitor import OpsMonitor


class Cursor:
    def __init__(self,db):self.c=db.cursor()
    def execute(self,sql,params=()):
        sql=re.sub(r"::jsonb| FOR UPDATE","",sql).replace("%s","?")
        return self.c.execute(sql,params)
    def fetchone(self):
        row=self.c.fetchone()
        if row and self.c.description[0][0]=="revision":
            return row[0],json.loads(row[1])
        return row
    def fetchall(self):return self.c.fetchall()
    @property
    def rowcount(self):return self.c.rowcount


def art(color):
    im=Image.new("RGBA",(100,100));ImageDraw.Draw(im).ellipse((12,14,88,86),fill=color)
    out=io.BytesIO();im.save(out,"PNG")
    return base64.b64encode(out.getvalue()).decode()


class CasesTest(unittest.TestCase):
    def setUp(self):
        self.now=int(time.time())
        self.db=sqlite3.connect(":memory:")
        self.db.executescript("""
        CREATE TABLE fp_case_luck(id INTEGER PRIMARY KEY,multiplier INTEGER,expires INTEGER); CREATE TABLE fp_case_settings(id INTEGER PRIMARY KEY,revision INTEGER,definitions TEXT);
        INSERT INTO fp_case_settings VALUES(1,0,'{}');
        CREATE TABLE fp_case_art(slug TEXT PRIMARY KEY,tier TEXT,name TEXT,digest TEXT UNIQUE,preview BLOB);
        CREATE TABLE game_admin_audit(actor INTEGER,action TEXT,detail TEXT);
        CREATE TABLE fp_chat_keys(uid INTEGER,tier TEXT,n INTEGER,PRIMARY KEY(uid,tier));
        CREATE TABLE fp_chat_serial(slug TEXT PRIMARY KEY,n INTEGER);
        CREATE TABLE fp_chat_items(id INTEGER PRIMARY KEY,uid INTEGER,slug TEXT,name TEXT,serial INTEGER,price INTEGER,tier TEXT,background TEXT,sold BOOLEAN DEFAULT 0);
        CREATE TABLE fp_album_claims(uid INTEGER,tier TEXT,PRIMARY KEY(uid,tier));
        CREATE TABLE fp_chat_players(uid INTEGER PRIMARY KEY,xp INTEGER);
        INSERT INTO fp_chat_players VALUES(1,0);
        """)
        self.c=Cursor(self.db)
    def tearDown(self):self.db.close()
    def save(self,**payload):
        with self.db:return cc.admin_save(self.c,999,payload,self.now)
    def snapshot(self):return cc.snapshot(self.c)
    def create_event(self,**kwargs):
        body=dict(revision=self.snapshot()[0],tier="new",label="Тестовый выпуск",start=self.now+600,end=self.now+1800,xp=321,items=[dict(name="Уникальный предмет",price="123456789",weight="1",image=art("#71ff59"))])
        body.update(kwargs)
        return self.save(**body)

    def test_event_price_ceiling(self):
        item = dict(name="Новый предмет", price=1_000_000_001, weight=1, image=art("#71ff59"))
        with self.assertRaisesRegex(ValueError, "Цена"):
            self.create_event(items=[item])
        self.assertEqual(self.snapshot()[0], 0)
        with self.assertRaises(ValueError):
            self.create_event(items=[dict(item,price=999_999)])
        tier = self.create_event(items=[dict(item, price=1_000_000_000)])
        self.assertEqual(self.snapshot()[1][tier]["items"][0]["price"], 1_000_000_000)

    def test_base_case_edit_replaces_future_definition_only(self):
        rev,cases=self.snapshot()
        self.assertEqual(sum(len(d["items"]) for d in cases.values()),70)
        original=cases["common"]["items"][0]
        self.db.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(1,?,?,1,?,'common','Ледяной синий')",(original["slug"],original["name"],original["price"]))
        self.db.commit()
        edited=dict(original,price="987654321",weight="0.25")
        self.save(revision=rev,tier="common",items=[edited])
        newrev,newcases=self.snapshot()
        self.assertEqual(newrev,1)
        self.assertEqual(newcases["common"]["items"][0]["price"],987654321)
        self.assertEqual(self.db.execute("SELECT price FROM fp_chat_items").fetchone()[0],original["price"])
        with self.assertRaisesRegex(ValueError,"изменились"):
            self.save(revision=rev,tier="common",items=[original])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM game_admin_audit").fetchone()[0],1)

    def test_event_dates_unique_art_expiration_and_album(self):
        tier=self.create_event()
        rev,cases=self.snapshot()
        item=cases[tier]["items"][0]
        self.assertNotIn(tier,cc.active_catalog(cases,self.now))
        self.assertIn(tier,cc.active_catalog(cases,self.now+600))
        self.assertNotIn(tier,cc.active_catalog(cases,self.now+1800))
        self.assertNotIn(tier,cc.album_catalog(cases,now=self.now+1800))
        album=album_state(cc.album_catalog(cases,[tier],now=self.now+1800),[dict(tier=tier,slug=item["slug"])],set(),cc.xp_for(cases))
        a=next(a for a in album if a["tier"]==tier)
        self.assertEqual((a["owned"],a["xp"]),(1,321))
        self.assertTrue(cc.custom_preview(self.c,item["slug"]).startswith(b"RIFF"))
        with self.assertRaisesRegex(ValueError,"картинка"):
            self.create_event(label="Другое",items=[dict(name="Другой NFT",price=1000000,weight=2,image=art("#71ff59"))])
        self.assertEqual(self.snapshot()[0],rev)
        with self.assertRaisesRegex(ValueError,"названием"):
            self.create_event(label="Другое",items=[dict(name=cc.BASE_CATALOG["common"][0]["name"],price=1000000,weight=2,image=art("#999999"))])
        with self.assertRaises(ValueError):
            self.create_event(start=self.now+600,end=self.now+605)
        with self.assertRaisesRegex(ValueError,"Начавшуюся"):
            with self.db:
                cc.admin_save(self.c,999,dict(tier=tier,revision=rev,items=[item]),self.now+601)
        # Award exactly once, even after a collection expires.
        self.db.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(1,?,?,1,?,?,'Ледяной синий')",(item["slug"],item["name"],item["price"],tier))
        self.assertIn("собрана",collectible_mutate(self.c,1,"album_claim",["fp","album_claim",tier],{tier:[item]},cc.xp_for(cases)))
        self.assertIn("уже получена",collectible_mutate(self.c,1,"album_claim",["fp","album_claim",tier],{tier:[item]},cc.xp_for(cases)))
        self.assertEqual(self.db.execute("SELECT xp FROM fp_chat_players WHERE uid=1").fetchone()[0],321)

    def test_removed_custom_art_remains_available(self):
        rev,cases=self.snapshot()
        base=cases["rare"]["items"][0]
        custom=dict(name="Дополнительный NFT",price=1_100_000,weight=5,image=art("#f00"))
        self.save(revision=rev,tier="rare",items=[base,custom])
        rev,cases=self.snapshot();slug=cases["rare"]["items"][1]["slug"]
        self.save(revision=rev,tier="rare",items=[base])
        self.assertIsNotNone(cc.custom_preview(self.c,slug))
        rev,cases=self.snapshot()
        retired=cases["rare"]["retired"]
        self.assertIn(slug,{i["slug"] for i in retired})
        self.save(revision=rev,tier="rare",items=[base,next(i for i in retired if i["slug"]==slug)])
        self.assertIn(slug,{i["slug"] for i in self.snapshot()[1]["rare"]["items"]})
        for bad in ("nan","inf","-1","0","1000001"):
            with self.assertRaises(ValueError):cc.weight_value(bad)
        with self.assertRaises(ValueError):cc.decode_art("not-an-image")

    def test_discontinued_key_cases_stay_closed_during_events(self):
        tier=self.create_event(start=self.now+600,end=self.now+1200)
        self.db.execute("INSERT INTO fp_chat_keys VALUES(1,?,2)",(tier,))
        self.db.commit()
        module=ast.parse(Path("flippy_chat.py").read_text())
        mutate=next(n for n in ast.walk(module) if isinstance(n,ast.FunctionDef) and n.name=="mutate")
        @contextlib.contextmanager
        def tx():
            with self.db:yield self.c
        fake_time=SimpleNamespace(time=lambda:self.now)
        # Override the clock inside is_open to test exact start/end boundaries.
        original=cc.is_open
        original_price=dc.mint_price
        try:
            dc.mint_price=lambda item,*args:item["price"]
            cc.is_open=lambda case,now=None:original(case,fake_time.time() if now is None else now)
            scope={"cc":cc,"dc":dc,"tx":tx,"player":lambda *a:(0,False,None),"kb":lambda a:a,"random":random,"BACKGROUNDS":{"Ледяной синий":None},"event":lambda *a:None,"money":str,"time":fake_time}
            exec(compile(ast.Module(body=[mutate],type_ignores=[]),"flippy_chat.py","exec"),scope)
            action=scope["mutate"]
            self.assertIn("недоступен",action(1,["fp","open",tier])[0])
            self.assertEqual(self.db.execute("SELECT n FROM fp_chat_keys").fetchone()[0],2)
            fake_time.time=lambda:self.now+600
            self.assertFalse(action(1,["fp","open",tier])[2])
            self.assertEqual(self.db.execute("SELECT n FROM fp_chat_keys").fetchone()[0],2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM fp_chat_items").fetchone()[0],0)
            fake_time.time=lambda:self.now+1200
            self.assertIn("недоступен",action(1,["fp","open",tier])[0])
            self.assertEqual(self.db.execute("SELECT n FROM fp_chat_keys").fetchone()[0],2)
        finally:
            cc.is_open=original
            dc.mint_price=original_price


class PerformanceTests(unittest.TestCase):
    def test_bounded_recent_duration_and_db_probe(self):
        clock=[100000.]
        m=OpsMonitor(lambda:clock[0])
        m.duration("bot",.1);m.duration("bot",.5,False);m.duration("web",.03)
        b=m.performance()["latency"]["bot"]
        self.assertEqual(b,dict(count=2,avg=300.,p95=500.,max=500.,errors=1))
        clock[0]+=301
        self.assertEqual(m.performance()["latency"]["bot"]["count"],0)
        class DB:
            def __enter__(self):return self
            def __exit__(self,*exc):pass
            def cursor(self):return self
            def execute(self,sql):pass
            def fetchone(self):return (1,)
        m.probe_database(DB)
        self.assertEqual(m.performance()["database"]["status"],"ok")
        def failure():raise RuntimeError("SECRET")
        m.probe_database(failure)
        self.assertEqual(m.performance()["database"]["status"],"unavailable")
        self.assertNotIn("SECRET",str(m.performance()))


if __name__=="__main__":unittest.main()

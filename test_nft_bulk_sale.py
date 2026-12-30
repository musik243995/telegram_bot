"""Tests for the shared, explicitly confirmed bulk NFT sale."""
import ast
import asyncio
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import unittest
from types import SimpleNamespace
from contextvars import ContextVar
from aiohttp import web
from collectibles import bulk_sale_quote, sell_bulk
from unittest.mock import patch


class Cursor:
    def __init__(self, db):
        self.c = db.cursor()
    def execute(self, query, args=()):
        query = query.replace(" FOR UPDATE", "")
        if "=ANY(%s)" in query:
            ids=args[-1]
            query=query.replace("=ANY(%s)", " IN ("+",".join(["%s"]*len(ids))+")")
            args=(*args[:-1],*ids)
        query=query.replace("%s","?")
        query=query.replace("(NOW() AT TIME ZONE 'UTC')::date","'2026-12-19'")
        return self.c.execute(query,args)
    def fetchall(self):return self.c.fetchall()
    def fetchone(self):return self.c.fetchone()
    @property
    def rowcount(self):return self.c.rowcount


class BulkSaleTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.executescript("""
            CREATE TABLE users(user_id BIGINT PRIMARY KEY,balance BIGINT,banned INT);
            CREATE TABLE fp_chat_items(id INTEGER PRIMARY KEY,uid BIGINT,price BIGINT,sold BOOLEAN DEFAULT FALSE,market_price BIGINT,locked BOOLEAN DEFAULT FALSE);
            CREATE TABLE fp_profiles(uid BIGINT PRIMARY KEY,favorite_id BIGINT);
            CREATE TABLE fp_chat_events(uid BIGINT,day DATE,kind TEXT,n BIGINT,PRIMARY KEY(uid,day,kind));
            INSERT INTO users VALUES(1,1000,0),(2,7000,0),(3,1000,1);
            INSERT INTO fp_chat_items(id,uid,price,sold,market_price) VALUES(1,1,10,0,NULL),(2,1,20,0,NULL),
                (3,1,100,0,9000),(4,2,1000,0,NULL),(5,1,888,1,NULL),(6,3,100,0,NULL);
            INSERT INTO fp_profiles VALUES(1,1),(2,4);
        """)
        self.c=Cursor(self.db)

    def tearDown(self):self.db.close()
    def quote(self,u=1):
        self.c.execute("SELECT id,price,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold",(u,))
        return bulk_sale_quote(u,self.c.fetchall())
    def sale(self,u,token):
        with self.db:return sell_bulk(self.c,u,token)
    def read(self,sql):return self.db.execute(sql).fetchall()
    def test_quote_and_payout_exact_once(self):
        q=self.quote()
        self.assertEqual((q["count"],q["total"],q["listed"]),(2,"30",1))
        self.assertEqual(self.read("SELECT balance FROM users WHERE user_id=1"),[(1000,)])
        self.assertEqual(self.sale(2,q["token"])[1],0)
        msg,n=self.sale(1,q["token"])
        self.assertEqual(n,2);self.assertIn("30",msg)
        self.assertEqual(self.sale(1,q["token"])[1],0)
        self.assertEqual(self.read("SELECT id FROM fp_chat_items WHERE NOT sold ORDER BY id"),[(3,),(4,),(6,)])
        self.assertEqual(self.read("SELECT balance FROM users ORDER BY user_id"),[(1030,),(7000,),(1000,)])
        self.assertEqual(self.read("SELECT * FROM fp_profiles"),[(2,4)])
        self.assertEqual(self.read("SELECT market_price FROM fp_chat_items WHERE id=3"),[(9000,)])
    def test_stale_quote_id_price_and_listing_changes(self):
        for change in ("UPDATE fp_chat_items SET price=15 WHERE id IN (1,2)",
                       "UPDATE fp_chat_items SET market_price=300 WHERE id=1",
                       "INSERT INTO fp_chat_items(id,uid,price,sold,market_price) VALUES(7,1,10,0,NULL)"):
            with self.subTest(change=change):
                q=self.quote()
                self.db.execute(change);self.db.commit()
                result,n=self.sale(1,q["token"])
                self.assertIn("изменился",result);self.assertEqual(n,0)
                self.assertEqual(self.read("SELECT balance FROM users WHERE user_id=1"),[(1000,)])
    def test_only_market_items_and_overflow_and_ban(self):
        self.assertEqual(self.sale(1,"invalid")[1],0)
        self.assertEqual(self.sale(3,self.quote(3)["token"])[1],0)
        # SQLite's INTEGER range is narrower than the production NUMERIC wallet.
        with patch("collectibles.MAX_BALANCE",2**63-1):
            self.db.execute("UPDATE users SET balance=? WHERE user_id=1",(2**63-30,))
            self.db.commit()
            self.assertIn("лимит",self.sale(1,self.quote()["token"])[0])
        self.assertEqual(self.read("SELECT sold FROM fp_chat_items WHERE id IN (1,2)"),[(0,),(0,)])
        self.db.execute("UPDATE fp_chat_items SET market_price=price WHERE uid=1");self.db.commit()
        self.assertEqual(self.quote()["count"],0)
        self.assertEqual(self.sale(1,self.quote()["token"])[1],0)
    def test_rollback_when_later_write_fails(self):
        q=self.quote()
        self.db.execute("DROP TABLE fp_profiles");self.db.commit()
        with self.assertRaises(sqlite3.OperationalError):self.sale(1,q["token"])
        self.assertEqual(self.read("SELECT sold FROM fp_chat_items WHERE id IN (1,2)"),[(0,),(0,)])
        self.assertEqual(self.read("SELECT balance FROM users WHERE user_id=1"),[(1000,)])
    def test_real_mutate_updates_sell_quest_for_each_item(self):
        @contextmanager
        def tx():
            with self.db:yield self.c
        module=ast.parse(Path("flippy_chat.py").read_text())
        nodes=[n for n in ast.walk(module) if isinstance(n,ast.FunctionDef) and n.name in ("mutate","record_progress")]
        env=dict(sell_bulk=sell_bulk,tx=tx,player=lambda *args:(0,False,None),kb=lambda rows:rows)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),"flippy_chat.py","exec"),env)
        token=self.quote()["token"]
        result=env["mutate"](1,["fp","sell_all",token])
        self.assertIn("Продано NFT: 2",result[0])
        env["mutate"](1,["fp","sell_all",token])
        self.assertEqual(self.read("SELECT uid,kind,n FROM fp_chat_events"),[(1,"sell",2)])
    def test_telegram_preview_cancel_and_confirm(self):
        module=ast.parse(Path("flippy_chat.py").read_text())
        nodes=[n for n in ast.walk(module) if isinstance(n,ast.AsyncFunctionDef) and n.name in ("bulk_sale_view","action")]
        for n in nodes:n.decorator_list=[]
        views=[]; mutations=[]
        async def replace(m,text,rows,edit=False):views.append((text,rows,edit))
        async def run_db(fn,*args):return fn(*args)
        def mutate(uid,args):
            mutations.append((uid,args));return "Продано",None,None,None
        async def answer():pass
        env=dict(run_db=run_db,inventory_sale_quote=self.quote,market_replace=replace,money=str,mutate=mutate)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),"flippy_chat.py","exec"),env)
        async def click(data):
            await env["action"](SimpleNamespace(data=data,from_user=SimpleNamespace(id=1),message=object(),answer=answer))
        asyncio.run(click("fp:sell_all"))
        self.assertIn("Вы точно хотите продать все NFT?",views[-1][0])
        self.assertIn("На маркете останется NFT: 1",views[-1][0])
        callback=views[-1][1][0][0][1]
        self.assertLessEqual(len(callback.encode()),64)
        self.assertEqual(mutations,[])
        asyncio.run(click("fp:sell_all_cancel"))
        self.assertIn("отменена",views[-1][0])
        self.assertEqual(mutations,[])
        asyncio.run(click(callback))
        self.assertEqual(mutations,[(1,["fp","sell_all",self.quote()["token"]])])
    def test_api_rejects_missing_token_and_only_passes_auth_uid(self):
        module=ast.parse(Path("bot.py").read_text())
        node=next(n for n in module.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="winter_api")
        calls=[]
        def mutate(uid,args):
            calls.append((uid,args));return "OK",None,None,None
        async def run_db(fn,*args):return fn(*args)
        router=SimpleNamespace(winter_run_db=run_db,winter_mutate=mutate,winter_state=lambda uid:{})
        env=dict(web=web,api_uid=lambda req:1,winter_router=router,winter_allowed=lambda uid:True,FP_FEATURES={},ADMIN_IDS=[],re=re,operation_context=ContextVar("op"))
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        async def req(d):
            async def body():return d
            return await env["winter_api"](SimpleNamespace(method="POST",json=body))
        self.assertEqual(asyncio.run(req({"op":"sell_all"})).status,400)
        self.assertEqual(asyncio.run(req({"op":"sell_all","token":"x"*32})).status,400)
        self.assertEqual(calls,[])
        token=self.quote()["token"]
        self.assertEqual(asyncio.run(req({"op":"sell_all","token":token,"uid":2,"total":9})).status,200)
        self.assertEqual(calls,[(1,["fp","sell_all",token])])

if __name__=="__main__":unittest.main()

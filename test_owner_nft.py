"""Regression tests for owner-only NFT self-grants, confirmation and persistence."""
import asyncio
import json
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import case_catalog as cc
import daily_case as dc
import owner_nft as owner
from test_admin_help import load_handlers

class Cursor:
    def __init__(self,db):self.c=db.cursor()
    def execute(self,sql,args=()):
        return self.c.execute(sql.replace(" FOR UPDATE","").replace("%s","?"),args)
    def fetchone(self):
        row=self.c.fetchone()
        if row and self.c.description[0][0]=="revision":return row[0],json.loads(row[1])
        return row

class OwnerStorageTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.executescript("""
          CREATE TABLE users(user_id BIGINT PRIMARY KEY,balance BIGINT,banned INTEGER);
          INSERT INTO users VALUES(7,12345,0),(8,500,0);
          CREATE TABLE fp_case_settings(id INTEGER PRIMARY KEY,revision INTEGER,definitions TEXT);
          INSERT INTO fp_case_settings VALUES(1,0,'{}');
          CREATE TABLE fp_chat_serial(slug TEXT PRIMARY KEY,n INTEGER);
          CREATE TABLE fp_chat_items(id INTEGER PRIMARY KEY,uid BIGINT,slug TEXT,name TEXT,serial INTEGER,price BIGINT,tier TEXT,background TEXT,UNIQUE(slug,serial));
          CREATE TABLE game_admin_audit(actor BIGINT,action TEXT,detail TEXT);
        """)
        self.c=Cursor(self.db)
        self.check=lambda uid:uid==7
        self.choice=owner.find_choice(cc.default_cases(),"Nightbreaker")

    def tearDown(self):self.db.close()
    def grant(self,actor=7,choice=None,nonce="a"*24):
        with self.db:
            return owner.mint_self(self.c,actor,self.check,choice or self.choice,nonce)

    def test_grant_real_item_serial_price_and_audit(self):
        with patch.object(dc,"choose_background",return_value="Чёрный"):
            first=self.grant()
            second=self.grant(nonce="b"*24)
        self.assertEqual(first["serial"],1)
        self.assertEqual(second["serial"],2)
        self.assertEqual(first["price"],dc.JACKPOT_PRICE)
        self.assertEqual(self.db.execute("SELECT uid,slug,serial FROM fp_chat_items ORDER BY id").fetchall(),
                         [(7,"dailyblackhorse",1),(7,"dailyblackhorse",2)])
        self.assertEqual(self.db.execute("SELECT balance FROM users WHERE user_id=7").fetchone()[0],12345)
        self.assertEqual(self.db.execute("SELECT actor,action FROM game_admin_audit").fetchall(),[(7,"owner_nft_grant")]*2)
        with self.assertRaisesRegex(ValueError,"уже выполнена"):self.grant()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fp_chat_items").fetchone()[0],2)

    def test_nonowner_denied_before_queries(self):
        c=MagicMock()
        with self.assertRaises(PermissionError):
            owner.mint_self(c,8,self.check,self.choice,"a"*24)
        c.execute.assert_not_called()
        db=MagicMock();svc=owner.OwnerNFTService(db,MagicMock(),MagicMock(),self.check)
        for fn,args in [(svc.catalog,(8,)),(svc.grant,(8,self.choice,"a"*24))]:
            with self.assertRaises(PermissionError):fn(*args)
        db.assert_not_called()

    def test_catalog_changed_or_missing_and_banned_cannot_mint(self):
        with self.assertRaisesRegex(ValueError,"Каталог изменился"):
            self.grant(choice=owner.Selection(self.choice.tier,self.choice.slug,self.choice.name,1))
        with self.assertRaises(ValueError):self.grant(nonce="bad")
        self.db.execute("UPDATE users SET banned=1 WHERE user_id=7");self.db.commit()
        with self.assertRaisesRegex(ValueError,"Аккаунт недоступен"):self.grant()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fp_chat_items").fetchone()[0],0)

    def test_failure_rolls_back_serial_and_item(self):
        self.db.executescript("CREATE TRIGGER denied_audit BEFORE INSERT ON game_admin_audit BEGIN SELECT RAISE(ABORT,'audit failed'); END;")
        with self.assertRaises(sqlite3.IntegrityError):self.grant()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fp_chat_serial").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fp_chat_items").fetchone()[0],0)

    def test_all_models_and_stale_counter(self):
        cases=owner.season.gift_catalog(cc.default_cases())
        choices=owner.selections(cases)
        self.assertEqual(len({i.slug for i in choices}),106)
        for n,i in enumerate(choices):
            self.assertEqual(owner.find_choice(cases,i.slug),i)
            self.assertEqual(self.grant(choice=i,nonce=f"{n:024x}")["slug"],i.slug)
        self.db.execute("UPDATE fp_chat_serial SET n=0")
        self.assertEqual(self.grant()["serial"],2)
        self.db.execute("DELETE FROM fp_chat_serial")
        self.assertEqual(self.grant(nonce="c"*24)["serial"],3)

    def test_current_and_event_catalog(self):
        cases=cc.default_cases()
        self.assertEqual(len(owner.selections(cases)),70)
        cases["e1234567890"]={"label":"Событие","items":[{"slug":"n"+"a"*20,"name":"Тест","price":1000}]}
        choice=owner.find_choice(cases,"Тест")
        self.assertEqual(choice.tier,"e1234567890")
        self.db.execute("UPDATE fp_case_settings SET definitions=? WHERE id=1",(json.dumps({"e1234567890":cases[choice.tier]}),))
        self.db.commit()
        self.assertEqual(self.grant(choice=choice)["tier"],choice.tier)
        self.assertIsNone(owner.find_choice(cases,"неизвестное"))

class OwnerUI(unittest.TestCase):
    def test_confirmation_single_use_and_expiry(self):
        now=[100]
        c=owner.Confirmation(lambda:now[0])
        first=c.open(7,"item1")
        second=c.open(7,"item2")
        self.assertIsNone(c.take(8,second))
        self.assertIsNone(c.take(7,first))
        self.assertEqual(c.take(7,second),"item2")
        self.assertIsNone(c.take(7,second))
        third=c.open(7,"item3")
        now[0]+=301
        self.assertIsNone(c.take(7,third))
        fourth=c.open(7,"item4")
        c.clear(7)
        self.assertIsNone(c.take(7,fourth))

    def test_private_owner_menu_and_commands(self):
        env=load_handlers()
        for allowed in [False,True]:
            self.assertEqual("/nftme" in env["admin_help_text"](allowed),allowed)
            markup=env["get_admin_keyboard"](True,allowed)
            self.assertEqual(any(b.get("callback_data")=="onft:menu" for row in markup["inline_keyboard"] for b in row),allowed)
        self.assertFalse(any(b.get("callback_data")=="onft:menu" for row in env["get_admin_keyboard"](False,True)["inline_keyboard"] for b in row))

    def test_real_handlers_block_admin_and_confirm_only_once(self):
        handlers={}
        class DP:
            def message(self,*args):
                return lambda f:(handlers.update(message=f) or f)
            def callback_query(self,*args):
                return lambda f:(handlers.update(callback=f) or f)
        aiogram=SimpleNamespace(F=MagicMock())
        modules={"aiogram":aiogram,"aiogram.filters":SimpleNamespace(Command=lambda *a:a),
                 "aiogram.types":SimpleNamespace(InlineKeyboardMarkup=lambda **kw:kw,InlineKeyboardButton=lambda **kw:kw),
                 "aiogram.exceptions":SimpleNamespace(TelegramAPIError=type("TelegramAPIError",(Exception,),{}))}
        calls=[]
        def grant(uid,choice,nonce):
            calls.append((uid,choice,nonce));return dict(id=12,name=choice.name,serial=1,background="Чёрный",price=dc.JACKPOT_PRICE)
        svc=SimpleNamespace(is_owner=lambda uid:uid==7,catalog=MagicMock(return_value=cc.default_cases()),grant=grant)
        async def run_db(fn,*args):return fn(*args)
        with patch.dict(sys.modules,modules):owner.install_owner_nft(DP(),svc,run_db)
        class Msg:
            def __init__(self,uid,text="",typ="private"):
                self.from_user=SimpleNamespace(id=uid);self.text=text;self.chat=SimpleNamespace(type=typ);self.out=[]
            async def answer(self,text,**kw):self.out.append((text,kw))
            async def edit_text(self,text,**kw):self.out.append((text,kw))
        async def cb(uid,data,m):
            async def answer(*args,**kwargs):pass
            await handlers["callback"](SimpleNamespace(from_user=SimpleNamespace(id=uid),message=m,data=data,answer=answer))
        async def run():
            denied=Msg(8,"/nftme")
            await handlers["message"](denied)
            await cb(8,"onft:menu",denied)
            await cb(7,"onft:menu",Msg(7,typ="group"))
            svc.catalog.assert_not_called()
            m=Msg(7,"/nftme")
            await handlers["message"](m)
            self.assertIn("Выберите кейс",m.out[-1][0])
            await cb(7,"onft:t:dailyfree",m)
            self.assertIn("Выберите NFT",m.out[-1][0])
            await cb(7,"onft:i:dailyfree:dailyblackhorse",m)
            self.assertIn("точно хотите",m.out[-1][0])
            markup=m.out[-1][1]["reply_markup"]
            token=markup["inline_keyboard"][0][0]["callback_data"]
            self.assertLessEqual(len(token.encode()),64)
            self.assertEqual(calls,[])
            await cb(8,token,denied)
            self.assertEqual(calls,[])
            await cb(7,"onft:menu",m)
            await cb(7,token,m)
            self.assertEqual(calls,[])
            m.text="/nftme Nightbreaker"
            await handlers["message"](m)
            token=m.out[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            await cb(7,token,m)
            self.assertIn("NFT выдан",m.out[-1][0])
            await cb(7,token,m)
            self.assertEqual(len(calls),1)
            self.assertEqual(calls[0][0],7)
            self.assertEqual(calls[0][1].slug,"dailyblackhorse")
        asyncio.run(run())

if __name__=="__main__":unittest.main()

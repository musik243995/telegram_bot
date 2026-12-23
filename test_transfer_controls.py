"""Regression coverage for temporary money-transfer restrictions and admin-only feature previews."""
import asyncio
import json
import time
import unittest
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import MagicMock
from aiohttp import web

from admin_operations import (Operations, FEATURES, WEB_FEATURES, bot_feature,
                              normalize_settings, restricted_transfer, transfer_block_minutes,
                              validate_action)
from test_support_transfer_ui import extract, Message


class TestControlStorage(unittest.TestCase):
    def setUp(self):
        self.cursor=MagicMock()
        self.db=MagicMock()
        self.db.__enter__.return_value=self.db
        self.db.cursor.return_value=self.cursor
        self.ops=Operations(lambda:self.db)
        self.ops.ready=True

    def test_feature_transitions_are_durable(self):
        state=[False,{"market":False},False]
        def execute(sql,args=()):
            if "UPDATE game_ops_settings" in sql:
                state[:]=[args[0],json.loads(args[1]),args[2]]
        self.cursor.execute.side_effect=execute
        self.cursor.fetchone.side_effect=lambda:tuple(state)
        self.ops.set(7,"test",{"key":"cases","enabled":True})
        self.assertFalse(state[1]["cases"])
        self.assertTrue(state[1]["test:cases"])
        self.assertFalse(self.ops.allowed("cases"))
        self.assertFalse(self.ops.allowed("market"))
        self.assertTrue(self.ops.allowed("calendar"))
        self.assertIn("тестировании",self.ops.feature_notice("cases"))
        self.ops.set(7,"alerts",{"enabled":True})
        self.assertTrue(self.ops.cached["testing"]["cases"])
        self.ops.set(7,"test",{"key":"cases","enabled":False})
        self.assertTrue(self.ops.allowed("cases"))
        self.assertFalse(self.ops.cached["testing"]["cases"])
        self.assertNotIn("test:cases",state[1])
        self.ops.set(7,"test",{"key":"market","enabled":True})
        self.ops.set(7,"feature",{"key":"market","enabled":False})
        self.assertFalse(self.ops.allowed("market"))
        self.assertFalse(self.ops.cached["testing"]["market"])
        self.assertEqual(bot_feature("text_top_coins"),"coin_top")
        self.assertFalse(normalize_settings((False,{"test:coin_top":True},False))["features"]["coin_top"])

    def test_validation_and_expiration_query(self):
        for value in [None,True,False,"60",-1,43201,60.5]:
            with self.assertRaises(ValueError):transfer_block_minutes(value)
        self.assertEqual(transfer_block_minutes(0),0)
        self.assertEqual(transfer_block_minutes(43200),43200)
        with self.assertRaises(ValueError):validate_action("test",{"key":"unknown","enabled":True})
        self.cursor.fetchall.return_value=[(8,61)]
        self.assertIn("2 мин.",restricted_transfer(self.cursor,8,12))
        sql,args=self.cursor.execute.call_args.args
        self.assertIn("until_at>clock_timestamp()",sql)
        self.assertEqual(args,(8,12))
        self.assertIn("Получатель",restricted_transfer(self.cursor,12,8))
        self.cursor.fetchall.return_value=[]
        self.assertIsNone(restricted_transfer(self.cursor,12,8))

    def test_setting_locks_wallet_and_audits(self):
        self.cursor.fetchall.return_value=[(123,"player")]
        self.cursor.fetchone.return_value=(2000000000,)
        result=self.ops.set_transfer_block(7,"@Player",60)
        calls=self.cursor.execute.call_args_list
        self.assertIn("FOR UPDATE",calls[0].args[0])
        self.assertEqual(calls[0].args[1],("player",))
        self.assertIn("ON CONFLICT(uid) DO UPDATE",calls[1].args[0])
        self.assertIn("clock_timestamp()",calls[1].args[0])
        self.assertEqual(calls[1].args[1],(123,60,7))
        self.assertEqual(calls[2].args[1][:2],(7,"ops:transfer_block"))
        self.db.commit.assert_called_once()
        self.assertEqual(result["uid"],"123")
        self.assertEqual(result["until"],2000000000)
        self.cursor.reset_mock()
        result=self.ops.set_transfer_block(7,"123",0)
        self.assertIsNone(result["until"])
        self.assertIn("DELETE FROM game_ops_transfer_blocks",self.cursor.execute.call_args_list[1].args[0])
        self.cursor.fetchall.return_value=[(123,"player"),(124,"player")]
        with self.assertRaises(ValueError):self.ops.set_transfer_block(7,"@player",15)

    def test_list_excludes_expired_and_preserves_large_ids(self):
        self.cursor.fetchall.return_value=[(9007199254740993,"player","Name",2000000000,7)]
        self.assertEqual(self.ops.transfer_blocks()[0]["uid"],"9007199254740993")
        self.assertIn("WHERE b.until_at>clock_timestamp()",self.cursor.execute.call_args.args[0])


class TestControlHandlers(unittest.TestCase):
    def test_blocked_transfers_do_not_write_or_commit(self):
        statements=[]
        for blocked_id,command,reply in [(1,"пер @player 100",None),(2,"пер 100",SimpleNamespace(from_user=SimpleNamespace(id=2,full_name="Target",username="player")))]:
            class Cursor:
                def execute(self,sql,params):
                    self.sql=sql;statements.append(sql)
                def fetchone(self):return (2,"Target","player")
                def fetchall(self):
                    if "game_ops_transfer_blocks" in self.sql:return [(blocked_id,60)]
                    if "LOWER(username)" in self.sql:return [(2,"player")]
                    return [(1,10000,"sender",None,0),(2,0,"player",None,0)]
            class DB:
                def __enter__(self):return self
                def __exit__(self,*args):pass
                def cursor(self):return Cursor()
                def rollback(self):pass
                def commit(self):raise AssertionError("Blocked transfer committed")
            async def allowed(*args):return True
            ops=Operations(DB);ops.ready=True
            env=extract("bot.py",{"transfer_money"},dict(ADMIN_IDS=[1],get_db=DB,operations=ops,asyncio=asyncio,tg=__import__("tg_core"),
                check_ban_and_register=allowed,restricted_transfer=restricted_transfer,parse_sum=int))
            m=Message(1,"sender","Sender",command);m.reply_to_message=reply
            asyncio.run(env["transfer_money"](m))
            self.assertIn("🔒",m.answers[-1][0])
            self.assertFalse(any(c.startswith("UPDATE") for c in statements))
            self.assertTrue(any("FOR UPDATE" in c for c in statements))

    def test_admin_commands_check_role_and_correct_arguments(self):
        ops=MagicMock()
        ops.set_transfer_block.return_value={"uid":"123","username":"player","until":2000000000,"minutes":60}
        ops.refresh.return_value=normalize_settings((False,{"test:cases":True},False))
        env=extract("bot.py",{"admin_transfer_control","admin_test_mode"},
                    dict(ADMIN_IDS=[7],operations=ops,dashboard=MagicMock(),FEATURES=FEATURES,time=time,asyncio=asyncio))
        async def run():
            await env["admin_transfer_control"](Message(8,text="/transfer_block @player 60"))
            await env["admin_test_mode"](Message(8,text="/test_on cases"))
            ops.set_transfer_block.assert_not_called();ops.set.assert_not_called()
            m=Message(7,text="/transfer_block @player 60")
            await env["admin_transfer_control"](m)
            ops.set_transfer_block.assert_called_once_with(7,"@player",60)
            self.assertIn("60 мин.",m.answers[-1][0])
            await env["admin_transfer_control"](Message(7,text="/transfer_unblock 123"))
            ops.set_transfer_block.assert_called_with(7,"123",0)
            m=Message(7,text="/test_on cases")
            await env["admin_test_mode"](m)
            ops.set.assert_called_with(7,"test",{"key":"cases","enabled":True})
            self.assertIn("только админам",m.answers[-1][0])
            await env["admin_test_mode"](Message(7,text="/test_off cases"))
            ops.set.assert_called_with(7,"test",{"key":"cases","enabled":False})
            m=Message(7,text="/test_status");await env["admin_test_mode"](m)
            self.assertIn("cases): 🧪",m.answers[-1][0])
        asyncio.run(run())

    def test_web_middleware_blocks_user_but_not_admin(self):
        ops=Operations(None)
        ops.cached=normalize_settings((False,{"test:cases":True,"cases":False},False))
        async def handler(req):return web.json_response({"ok":True})
        env=extract("bot.py",{"telegram_auth_middleware"},dict(
            web=web,operations=ops,verify_init_data=lambda x:int(x),maintenance_active=lambda:False,
            ADMIN_IDS=[7],WEB_FEATURES=WEB_FEATURES,ops_monitor=MagicMock(),
            operation_context=ContextVar("op",default=None),ADMIN_AUDITED_WEB=set()))
        def req(uid,path):
            return SimpleNamespace(path=path,headers={"X-Init-Data":str(uid)},method="POST")
        async def run():
            f=env["telegram_auth_middleware"]
            denied=await f(req(8,"/api/open_case"),handler)
            self.assertEqual(denied.status,503)
            self.assertIn("тестировании",json.loads(denied.body)["error"])
            self.assertEqual((await f(req(7,"/api/open_case"),handler)).status,200)
            self.assertEqual((await f(req(8,"/api/battle_pass"),handler)).status,200)
        asyncio.run(run())

    def test_admin_api_checks_role_before_any_db_calls(self):
        ops=MagicMock()
        async def run_db(fn,*args):return fn(*args)
        env=extract("bot.py",{"api_admin_operations"},dict(
            web=web,api_uid=lambda req:req.uid,ADMIN_IDS=[7],operations=ops,
            winter_router=SimpleNamespace(winter_run_db=run_db),dashboard=MagicMock(),hub=MagicMock(),FEATURES=FEATURES))
        async def data():return {"target":"123","minutes":60}
        f=env["api_admin_operations"]
        result=asyncio.run(f(SimpleNamespace(uid=8,query={"mode":"transfer_blocks"},method="POST",json=data)))
        self.assertEqual(result.status,403);ops.set_transfer_block.assert_not_called()
        ops.set_transfer_block.return_value={"uid":"123","minutes":60};ops.transfer_blocks.return_value=[]
        result=asyncio.run(f(SimpleNamespace(uid=7,query={"mode":"transfer_blocks"},method="POST",json=data)))
        self.assertEqual(result.status,200);ops.set_transfer_block.assert_called_once_with(7,"123",60)


if __name__=="__main__":unittest.main()

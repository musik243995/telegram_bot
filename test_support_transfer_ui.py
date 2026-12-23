"""Offline checks of the actual Telegram handlers and their notification texts."""
import ast
import asyncio
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from community_hub import TicketBusy


def extract(path,names,env,container=None):
    tree=ast.parse(Path(path).read_text())
    body=tree.body if container is None else next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==container).body
    nodes=[n for n in body if isinstance(n,(ast.AsyncFunctionDef,ast.FunctionDef)) and n.name in names]
    for n in nodes:
        n.decorator_list=[]
        for arg in n.args.args:arg.annotation=None
    exec(compile(ast.Module(body=nodes,type_ignores=[]),path,"exec"),env)
    return env


class FakeBot:
    def __init__(self):self.sent=[]
    async def send_message(self,uid,text,**kwargs):self.sent.append((uid,text))


class Message:
    def __init__(self,uid=10,username="admin_one",name="Админ",text=""):
        self.from_user=SimpleNamespace(id=uid,username=username,full_name=name)
        self.bot=FakeBot();self.answers=[];self.text=text;self.reply_to_message=None
        self.chat=SimpleNamespace(id=uid,type="private");self.message_id=1
    async def answer(self,text,**kwargs):self.answers.append((text,kwargs))


class SupportUITests(unittest.TestCase):
    def test_reply_notifies_only_other_admins_and_player(self):
        async def run_db(fn,*args):return fn(*args)
        async def audit(*args):pass
        class TelegramAPIError(Exception):pass
        hub=SimpleNamespace(admin_reply=lambda actor,tid,text:dict(uid=77,body=text,first_answer=True))
        env=extract("hub_telegram.py",{"notify_team","admin_label","send_reply","send_ticket"},
                    dict(asyncio=asyncio,hub=hub,admin_ids=[10,20,30],run_db=run_db,audit=audit,
                         TelegramAPIError=TelegramAPIError,kb=lambda rows:rows),container="install_hub")
        async def run():
            m=Message()
            await env["send_reply"](m,12,"Ответ")
            self.assertEqual({uid for uid,_ in m.bot.sent},{77,20,30})
            for uid,text in m.bot.sent:
                if uid!=77:
                    self.assertIn("уже ответил другой администратор",text)
                    self.assertIn("@admin_one",text)
                    self.assertNotIn("Ответ поддержки",text)
            self.assertIn("сохранён",m.answers[0][0])
            m=Message(uid=20)
            hub.admin_reply=lambda *args: (_ for _ in ()).throw(TicketBusy(10,True))
            with self.assertRaises(TicketBusy):await env["send_reply"](m,12,"Дубль")
            self.assertEqual(m.bot.sent,[])
        asyncio.run(run())

    def test_ticket_other_admin_gets_read_only_controls(self):
        ticket=dict(id="12",uid="77",closed=False,assignee="10",answered=False,page=0,older=False,messages=[])
        async def run_db(fn,*args):return fn(*args)
        async def show(m,text,rows,edit):m.answers.append((text,rows))
        env=extract("hub_telegram.py",{"ticket_view"},
            dict(hub=SimpleNamespace(ticket=lambda *args:ticket),run_db=run_db,show=show),container="install_hub")
        async def run():
            m=Message(uid=20)
            await env["ticket_view"](m,20,12,True)
            text,rows=m.answers[0]
            self.assertIn("В работе у администратора",text)
            self.assertNotIn("hub:reply:12",str(rows))
            self.assertNotIn("hub:close:12",str(rows))
            m=Message(uid=10)
            await env["ticket_view"](m,10,12,True)
            self.assertIn("hub:reply:12",str(m.answers))
            self.assertIn("hub:release:12",str(m.answers))
        asyncio.run(run())


class TransferTests(unittest.TestCase):
    def test_display_name_and_username_fallback(self):
        env=extract("bot.py",{"transfer_recipient_label"},{})
        label=env["transfer_recipient_label"]
        self.assertEqual(label(7,"Игрок","nickname"),"Игрок (@nickname)")
        self.assertEqual(label(7,"nickname","nickname"),"@nickname")
        self.assertEqual(label(7,"Игрок",None),"Игрок (ID 7)")

    def test_real_transfer_handler_formats_direct_and_reply_success_and_admin_alert(self):
        import datetime
        import tg_core as tg
        messages=[];logs=[]
        class Cursor:
            def execute(self,sql,args=()):
                self.sql=sql
                if "INSERT INTO tg_mail" in sql:messages.append(args)
                if "INSERT INTO user_logs" in sql:logs.append(args)
            def fetchone(self):
                if "SELECT id FROM game_transfer_log" in self.sql:return None
                if "SELECT id,at" in self.sql:return (1,datetime.datetime.now(datetime.timezone.utc))
                return (9900,)
            def fetchall(self):
                if "game_ops_transfer_blocks" in self.sql:return []
                if "LOWER(username)" in self.sql:return [(2,"target_user")]
                return [(1,10000,"sender",None,0),(2,0,"target_user","Получатель",0)]
        class DB:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def cursor(self):return Cursor()
            def commit(self):pass
            def rollback(self):pass
        async def allowed(*args):return True
        env=extract("bot.py",{"transfer_money"},dict(tg=tg,asyncio=asyncio,get_db=DB,parse_sum=int,check_ban_and_register=allowed))
        async def run():
            direct=Message(1,"sender","Sender","пер @target_user 100")
            await env["transfer_money"](direct)
            self.assertIn("Получатель (@target_user)",direct.answers[0][0])
            self.assertIn("Получатель (@target_user)",messages[-1][1])
            self.assertEqual(messages[-1][0],99)
            self.assertIn("9 900",direct.answers[0][0])
            reply=Message(1,"sender","Sender","пер 100")
            reply.reply_to_message=SimpleNamespace(from_user=SimpleNamespace(id=2,username="reply_target",full_name="Получатель"))
            await env["transfer_money"](reply)
            self.assertIn("@reply_target",reply.answers[0][0])
            self.assertIn("@reply_target",messages[-1][1])
            self.assertEqual(logs[-1][4],"reply_target")
            reply.reply_to_message.from_user.username=None
            await env["transfer_money"](reply)
            self.assertIn("ID 2",reply.answers[-1][0])
        with patch.object(tg,"ALERT_LIMIT",1),patch.object(tg,"ALERT_ADMINS",[99]),patch.object(tg,"record_transfer"):
            asyncio.run(run())


if __name__=="__main__":unittest.main()

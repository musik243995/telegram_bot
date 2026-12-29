"""Offline regression checks for the admin-only help guide."""
import ast
import asyncio
import os
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def load_handlers():
    tree=ast.parse(Path("bot.py").read_text())
    names={"admin_help_text","admin_help_keyboard","admin_help_command","admin_help_callback","get_admin_keyboard","admin_reset_all_players","admin_ban_menu_callback"}
    functions=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    # Execute the actual function bodies without connecting to Telegram or PostgreSQL.
    for node in functions:
        node.decorator_list=[]
        if isinstance(node,ast.AsyncFunctionDef):
            for arg in node.args.args:arg.annotation=None
    env={"os":os,"WEB_ORIGIN":"https://test.up.railway.app","ADMIN_IDS":[10,20],"InlineKeyboardMarkup":lambda **kw:kw,
         "InlineKeyboardButton":lambda **kw:kw,"WebAppInfo":lambda **kw:kw}
    exec(compile(ast.Module(body=functions,type_ignores=[]),"bot.py","exec"),env)
    return env


class Message:
    def __init__(self,uid,chat_type="private"):
        self.from_user=SimpleNamespace(id=uid)
        self.chat=SimpleNamespace(type=chat_type)
        self.answers=[]
    async def answer(self,text,**kwargs):self.answers.append((text,kwargs))
    async def edit_text(self,text,**kwargs):self.answers.append((text,kwargs))


class Callback:
    def __init__(self,uid,chat_type="private"):
        self.from_user=SimpleNamespace(id=uid)
        self.message=Message(uid,chat_type)
        self.answers=[]
    async def answer(self,*args,**kwargs):self.answers.append((args,kwargs))


class AdminHelpTests(unittest.TestCase):
    def setUp(self):self.env=load_handlers()

    def test_guide_covers_actual_admin_commands_and_fits_telegram(self):
        text=self.env["admin_help_text"]()
        for command in ("/admin","/tech_on","/tech_off","/monitor","/daily_admin",
                        "история @username","бан @username","разбан @username",
                        "выдавать креатора @username","забрать креатора @username",
                        "промокод BONUS","промо BONUS","промокод для кр BONUS",
                        "/support_admin","/support_reply","/publish_news","/poll ","/poll_close",
                        "обнулить @username","/myid","/cancel","/admin_help"):
            self.assertIn(command,text)
        self.assertNotIn("/fpkeys",text)
        self.assertNotIn("/keydrop",text)
        self.assertIn("аукцион",self.env["admin_help_text"](True))
        self.assertNotIn("/flippypass_grant",text)
        self.assertIn("/flippypass_grant",self.env["admin_help_text"](True))
        self.assertNotIn("обнулить всех",text)
        self.assertNotIn("обнулить всех",self.env["admin_help_text"](True))
        self.assertLess(len(self.env["admin_help_text"](True).encode("utf-16-le"))//2,4096)
        self.assertIn("без подтверждения",text)

    def test_private_role_check_owner_and_group(self):
        async def run():
            with patch.dict(os.environ,{"FLIPPY_OWNER_ID":"10"}):
                for uid,chat_type in [(10,"private"),(20,"private"),(10,"group"),(30,"private")]:
                    m=Message(uid,chat_type)
                    await self.env["admin_help_command"](m)
                    if uid==30:self.assertEqual(m.answers,[]);continue
                    text,kwargs=m.answers[0]
                    if chat_type=="group":
                        self.assertIn("личный чат",text)
                        self.assertNotIn("/tech_on",text)
                    else:
                        self.assertEqual(kwargs["parse_mode"],"HTML")
                        self.assertEqual("/flippypass_grant" in text,uid==10)
        asyncio.run(run())

    def test_help_button_is_private_and_callback_enforces_admin(self):
        markup=self.env["get_admin_keyboard"](True)
        self.assertTrue(any(b.get("callback_data")=="admin_help" for row in markup["inline_keyboard"] for b in row))
        markup=self.env["get_admin_keyboard"](False)
        self.assertFalse(any(b.get("callback_data")=="admin_help" for row in markup["inline_keyboard"] for b in row))
        async def run():
            for uid,ct,allowed in [(20,"private",True),(30,"private",False),(20,"group",False)]:
                q=Callback(uid,ct)
                await self.env["admin_help_callback"](q)
                self.assertEqual(bool(q.message.answers),allowed)
                self.assertTrue(q.answers)
        asyncio.run(run())

    def test_ban_menu_never_lists_global_reset(self):
        async def run():
            for uid in (10,20):
                q=Callback(uid)
                await self.env["admin_ban_menu_callback"](q)
                text=q.message.answers[0][0]
                self.assertNotIn("обнулить всех",text)
                self.assertIn("обнулить @юз",text)
        asyncio.run(run())

    def test_global_reset_is_owner_only_private_and_fail_closed(self):
        accesses=[]
        import progress_reset
        def fake_reset(actor):
            accesses.append("db")
            return 7, "test_backup"
        self.env.update(progress_reset=progress_reset,asyncio=asyncio,run_owner_reset=fake_reset)
        async def run():
            action=self.env["admin_reset_all_players"]
            with patch.dict(os.environ,{"FLIPPY_OWNER_ID":"10"}):
                for uid,ct in [(20,"private"),(30,"private"),(10,"group")]:
                    for command in ("обнулить всех","обнулить всех ОБНУЛИТЬ ВСЕХ"):
                        m=Message(uid,ct);m.text=command
                        await action(m)
                        self.assertEqual(m.answers,[])
                self.assertEqual(accesses,[])
                owner=Message(10);owner.text="обнулить всех"
                await action(owner)
                self.assertIn("Если точно уверен",owner.answers[0][0])
                self.assertEqual(accesses,[])
                owner.text="обнулить всех ОБНУЛИТЬ ВСЕХ"
                await action(owner)
                self.assertEqual(accesses,[])
                owner.text="обнулить всех"
                await action(owner)
                for _ in range(2):
                    owner.text=re.search(r"<code>([^<]+)</code>",owner.answers[-1][0]).group(1)
                    self.assertEqual(accesses,[])
                    await action(owner)
                self.assertIn("7 → 7",owner.answers[-1][0])
                await action(owner)
                self.assertEqual(accesses,["db"])
            with patch.dict(os.environ,{"FLIPPY_OWNER_ID":""}):
                owner=Message(10);owner.text="обнулить всех ОБНУЛИТЬ ВСЕХ"
                await action(owner)
                self.assertEqual(owner.answers,[])
                self.assertEqual(accesses,["db"])
        asyncio.run(run())

    def test_phrase_and_slash_command_registered_at_dispatcher_level(self):
        src=Path("bot.py").read_text()
        tree=ast.parse(src)
        n=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="admin_help_command")
        dec=[ast.unparse(d) for d in n.decorator_list]
        self.assertTrue(all(x.startswith("dp.message(") for x in dec))
        self.assertTrue(any("admin_help" in x and "adminhelp" in x for x in dec))
        for phrase in ("помочь админу","ПОМОЧЬ АДМИНУ","  помощь   админу  "):
            match=next(x for x in ast.walk(n.decorator_list[0]) if isinstance(x,ast.Constant) and isinstance(x.value,str))
            self.assertIsNotNone(re.match(match.value,phrase))


if __name__=="__main__":unittest.main()

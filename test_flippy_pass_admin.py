"""Tests of the real Flippy-pass activation path and historical grant diagnosis."""
import asyncio
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import flippy_pass_admin as pass_admin
from test_support_transfer_ui import extract, Message
from test_admin_help import load_handlers


class PassStorageTests(unittest.TestCase):
    def test_grant_updates_current_pass_without_touching_legacy_or_progress(self):
        c=MagicMock()
        c.fetchall.return_value=[(123,"Player")]
        c.fetchone.side_effect=[(False,),(True,)]
        r=pass_admin.grant_premium(c,7,"@Player")
        self.assertEqual(r,dict(uid="123",username="Player",premium=True,already=False))
        calls=c.execute.call_args_list
        self.assertEqual(calls[0].args[1],("player",))
        self.assertIn("FOR UPDATE",calls[2].args[0])
        self.assertEqual(calls[3].args[0],"UPDATE fp_chat_players SET premium=TRUE WHERE uid=%s RETURNING premium")
        self.assertEqual(calls[4].args[1],(7,"flippy_pass_grant","ID 123; Флипи-пасс выдан"))
        self.assertFalse(any("battle_pass" in call.args[0] for call in calls))

    def test_missing_player_no_grant_and_repeat_is_idempotent(self):
        c=MagicMock()
        c.fetchall.return_value=[]
        with self.assertRaisesRegex(ValueError,"Игрок не найден"):
            pass_admin.grant_premium(c,7,"123")
        self.assertEqual(c.execute.call_count,1)
        c.reset_mock()
        c.fetchall.return_value=[(123,"player")]
        c.fetchone.return_value=(True,)
        result=pass_admin.grant_premium(c,7,"123")
        self.assertTrue(result["already"])
        self.assertFalse(any("UPDATE fp_chat_players SET" in call.args[0] for call in c.execute.call_args_list))
        self.assertEqual(c.execute.call_args.args[1][1],"flippy_pass_check")

    def test_status_detects_legacy_only(self):
        c=MagicMock()
        c.fetchall.return_value=[(123,"player")]
        c.fetchone.return_value=(False,True,False)
        row=pass_admin.premium_status(c,"123")
        self.assertFalse(row["premium"])
        self.assertTrue(row["legacy"])
        self.assertFalse(row["banned"])

    def test_history_preserves_actual_source_and_does_not_claim_old_attempt_is_grant(self):
        c=MagicMock()
        c.fetchall.side_effect=[
            [(7,"admin_donate_pass_process","ID 123; донат-пасс выдан",1700000010),
             (7,"flippy_pass_grant","ID 456; Флипи-пасс выдан",1700000009),
             (7,"grant","Команда обработана (см. операции для подтверждения) · 789",1700000008)],
            [(123,"old",False,True),(456,"new",True,False),(789,"unknown",False,False)],
        ]
        rows=pass_admin.grant_history(c)
        self.assertEqual([r["kind"] for r in rows],["legacy","flippy","attempt"])
        self.assertEqual([r["premium"] for r in rows],[False,True,False])
        self.assertEqual([r["uid"] for r in rows],["123","456","789"])
        self.assertEqual(c.execute.call_args.args[1],([123,456,789],))


class PassCommandTests(unittest.TestCase):
    def test_menu_only_owner_has_current_grant_and_legacy_is_clear(self):
        env=load_handlers()
        for owner in (False,True):
            markup=env["get_admin_keyboard"](True,owner)
            buttons=[b for row in markup["inline_keyboard"] for b in row]
            self.assertEqual(any(b.get("callback_data")=="admin_flippy_pass" for b in buttons),owner)
            self.assertTrue(any(b.get("callback_data")=="admin_legacy_pass" and "Старый" in b["text"] for b in buttons))

    def test_actual_command_role_status_and_commit_confirmation(self):
        state=SimpleNamespace(clear=MagicMock())
        async def clear():pass
        state.clear=clear
        sent=[]
        class Bot:
            async def send_message(self,uid,text,**kwargs):sent.append((uid,text))
        calls=[]
        def run_pass(fn,*args):
            calls.append((fn,args))
            if fn==pass_admin.grant_premium:return dict(uid="123",username="player",premium=True,already=False)
            if fn==pass_admin.premium_status:return dict(uid="123",username="player",premium=False,legacy=True,banned=False)
            return [dict(uid="123",username="player",premium=False,legacy=True,kind="legacy",actor="7",at=1700000010)]
        env=extract("bot.py",{"is_flippy_owner","pass_player_label","deliver_flippy_grant","flippy_pass_command"},
                    dict(os=os,ADMIN_IDS=[7,8],asyncio=asyncio,run_pass_admin=run_pass,
                         pass_admin=pass_admin,bot=Bot(),datetime=datetime,logging=MagicMock()))
        async def run():
            m=Message(8,text="/flippypass_grant 123")
            await env["flippy_pass_command"](m,state)
            self.assertEqual(calls,[])
            self.assertIn("только владельцу",m.answers[-1][0])
            m=Message(7,text="/flippypass_status @player")
            await env["flippy_pass_command"](m,state)
            self.assertIn("Флипи-пасс: ❌",m.answers[-1][0])
            self.assertIn("Старый батл-пасс: активен",m.answers[-1][0])
            m=Message(7,text="/flippypass_history")
            await env["flippy_pass_command"](m,state)
            self.assertIn("старый батл-пасс",m.answers[-1][0])
            self.assertIn("ID 123",m.answers[-1][0])
            m=Message(7,text="/flippypass_grant @player")
            await env["flippy_pass_command"](m,state)
            self.assertEqual(calls[-1],(pass_admin.grant_premium,(7,"@player")))
            self.assertIn("Премиум подтверждён",m.answers[-1][0])
            self.assertEqual(sent[-1][0],123)
        with patch.dict(os.environ,{"FLIPPY_OWNER_ID":"7"}):
            asyncio.run(run())


if __name__=="__main__":unittest.main()

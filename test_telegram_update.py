import asyncio
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.types import CallbackQuery, Message
from psycopg2 import OperationalError

from collectibles import parse_price, parse_amount
from tg_core import InputGate, compact, kb, startup
from tg_profile import artwork


def event(uid=1, chat=1, age=0, key="fp:open:rare", wanted=None, edited=None):
    m = Message(
        message_id=7,
        chat=dict(id=chat, type="private" if chat > 0 else "group"),
        date=int(time.time()) - age,
        edit_date=edited,
        text="Кейсы",
        reply_markup=kb([[("Кнопка", key)]]),
    )
    return CallbackQuery(
        id="123",
        from_user=dict(id=uid, is_bot=False, first_name="A"),
        message=m,
        data=wanted or key,
        chat_instance="demo",
    )


class Taps(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        patcher = patch.object(CallbackQuery, "answer", new=AsyncMock())
        self.ack = patcher.start()
        self.addCleanup(patcher.stop)
        self.gate = InputGate()

    async def test_edited_telegram_keyboard_timestamps(self):
        # Telegram sends edit_date as Unix seconds even when date is a datetime.
        for uid,key in enumerate(("fp:quest:all","fp:sell_all","fp:sell_all_confirm:"+"a"*32,"admin_back"),10):
            q=event(uid=uid,chat=uid,age=90000,key=key,edited=int(time.time()))
            apply=AsyncMock()
            await self.gate(apply,q,{})
            apply.assert_awaited_once()
        stale=event(uid=20,chat=20,age=100000,edited=int(time.time())-90000)
        apply=AsyncMock()
        await self.gate(apply,stale,{})
        apply.assert_not_awaited()

    async def test_conflicting_taps(self):
        calls = []

        async def apply(e, data):
            calls.append(e.data)
            await asyncio.sleep(0.02)

        await asyncio.gather(
            *(
                self.gate(apply, event(key="fp:daily" if i % 2 else "fp:open:rare"), {})
                for i in range(40)
            )
        )
        self.assertEqual(calls, ["fp:open:rare"])
        self.assertFalse(self.gate.busy)

    async def test_different_players(self):
        calls = []

        async def apply(e, data):
            calls.append(e.from_user.id)
            await asyncio.sleep(0.02)

        await asyncio.gather(*(self.gate(apply, event(uid=i, chat=i), {}) for i in range(1, 11)))
        self.assertEqual(len(set(calls)), 10)

    async def test_foreign_or_expired_buttons(self):
        apply = AsyncMock()
        for q in (event(uid=2), event(chat=-2), event(age=90000), event(wanted="fp:sell:123")):
            await self.gate(apply, q, {})
        apply.assert_not_awaited()
        await self.gate(apply, event(chat=-2, key="keydrop:2"), {})
        apply.assert_awaited_once()

    async def test_gate_releases_after_handler_exception(self):
        with self.assertRaises(RuntimeError):
            await self.gate(AsyncMock(side_effect=RuntimeError), event(), {})
        self.assertFalse(self.gate.busy)

    async def test_retry_schema(self):
        n = 0

        def init():
            nonlocal n
            n += 1
            if n == 1:
                raise OperationalError()

        with patch("asyncio.sleep", new=AsyncMock()), self.assertLogs(level="ERROR"):
            await startup(init)
        self.assertEqual(n, 2)

    def test_large_wallet_amounts(self):
        for value in ("1ккккк", "1 квд", "1КВД", "1квадриллион"):
            self.assertEqual(parse_amount(value),10**15)
        for value in ("1кккккк","1квн","1 квин","1квинтиллион","1квинтилион"):
            self.assertEqual(parse_amount(value),10**18)
        self.assertEqual(parse_amount("1,25кккккк"),1250000000000000000)
        self.assertEqual(parse_amount(str(2**63-1)),2**63-1)
        for value in ("1ккккккк","1секст","1 секстиллион","1секстилион"):
            self.assertEqual(parse_amount(value),10**21)
        self.assertEqual(parse_amount("3,141592секст"),3141592*10**15)
        self.assertEqual(parse_amount(str(10**30-1)),10**30-1)
        self.assertEqual(compact(325*10**19),"3,25 секст")
        for value in ("1кккккккк",str(10**30),"-1квд","0квин"):
            self.assertIsNone(parse_amount(value))
        self.assertEqual(compact(10**15),"1 квд")
        self.assertEqual(compact(1250000000000000000),"1,25 квин")

    def test_amounts(self):
        for text, value in zip(
            ("1к", "1кк", "1ккк", "1кккк", "1т", "1,25т"),
            (10**3, 10**6, 10**9, 10**12, 10**12, 1250000000000),
        ):
            self.assertEqual(parse_price(text), value)
        for bad in ("-1т", "0", "1.1", "NaN", "1к1", "1тт"):
            self.assertIsNone(parse_price(bad))
        self.assertEqual(compact(125430000000000), "125,43 трлн")

    def test_profile(self):
        a = artwork("Муслим", 123, "ice", "gold", None)
        b = artwork("Муслим", 123, "night", "ice", None)
        self.assertTrue(a.startswith(b"\xff\xd8"))
        self.assertNotEqual(a, b)

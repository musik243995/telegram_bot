"""Offline regression tests for the coin leaderboard."""
import ast
import asyncio
import re
import sqlite3
import unittest
from pathlib import Path

from test_support_transfer_ui import extract, Message


class CoinLeaderboardTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE users (user_id INTEGER, custom_name TEXT, username TEXT, coins INTEGER, banned INTEGER)")
        db = self.db

        class Cursor:
            def execute(self, query, params):
                self.result = db.execute(query.replace("%s", "?"), params)
            def fetchall(self):
                return self.result.fetchall()

        class Connection:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def cursor(self): return Cursor()

        async def allowed(message): return True
        self.env = extract("bot.py", {"coin_leaderboard", "text_top_coins"},
                           dict(get_db=Connection, ADMIN_IDS=[99], asyncio=asyncio,
                                check_ban_and_register=allowed))

    def insert(self, *rows):
        self.db.executemany("INSERT INTO users VALUES (?,?,?,?,?)", rows)

    def test_sorting_and_exclusions(self):
        self.insert((1, "First", "first", 10**12, None),
                    (2, "Second", "second", 100, 0),
                    (3, "Tie", "tie", 100, 0),
                    (4, "Zero", "zero", 0, 0),
                    (5, "Null", "null", None, 0),
                    (6, "Banned", "banned", 10**13, 1),
                    (99, "Admin", "admin", 10**14, 0))
        rows = self.env["coin_leaderboard"]()
        self.assertEqual([r[0] for r in rows], ["First", "Second", "Tie"])

    def test_limit_and_empty_admin_list(self):
        self.env["ADMIN_IDS"] = []
        self.insert(*[(i, str(i), None, i, 0) for i in range(1, 14)])
        self.assertEqual([r[2] for r in self.env["coin_leaderboard"]()], list(range(13, 3, -1)))

    def test_rendering_and_empty(self):
        m = Message()
        async def run():
            await self.env["text_top_coins"](m)
            self.assertIn("Пока ни у кого", m.answers[-1][0])
            self.insert((1, "<_Nick*>", "first", 10000, 0),
                        (2, None, "second", 2000, 0),
                        (3, None, None, 100, 0),
                        (4, "Fourth", None, 10, 0))
            await self.env["text_top_coins"](m)
            text, opts = m.answers[-1]
            self.assertIn("🥇 <_Nick*> — 10 000 🪙", text)
            self.assertIn("🥈 second — 2 000 🪙", text)
            self.assertIn("🥉 Игрок — 100 🪙", text)
            self.assertIn("4. Fourth — 10 🪙", text)
            self.assertIsNone(opts["parse_mode"])
        asyncio.run(run())

    def test_access_control(self):
        async def denied(message): return False
        self.env["check_ban_and_register"] = denied
        def fail(): raise AssertionError("Ranking must not be queried without access")
        self.env["coin_leaderboard"] = fail
        m = Message()
        asyncio.run(self.env["text_top_coins"](m))
        self.assertEqual(m.answers, [])

    def test_command(self):
        tree = ast.parse(Path("bot.py").read_text())
        handler = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "text_top_coins")
        pattern = handler.decorator_list[0].args[0].args[0].value
        for command in ("топ койн", "ТОП КОЙН", "топ коинов", "топ койны", "  топ  койнов "):
            self.assertIsNotNone(re.fullmatch(pattern, command))
        self.assertIsNone(re.fullmatch(pattern, "топ игроков"))


if __name__ == "__main__":
    unittest.main()

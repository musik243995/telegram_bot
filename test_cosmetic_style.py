import logging
import sqlite3
import unittest
from io import BytesIO

from cosmetic_style import collectible_traits, decorate, change_style, style_state, render_card
from ops_monitor import OpsMonitor, ErrorMonitorHandler


class Cursor:
    def __init__(self, db):
        self.cursor = db.cursor()

    def execute(self, sql, params=()):
        return self.cursor.execute(sql.replace("%s", "?"), params)

    def fetchone(self):
        return self.cursor.fetchone()


class CosmeticTests(unittest.TestCase):
    def test_stable_through_transfers(self):
        base = dict(slug="test-nft", serial=42, background="Золотой")
        a = decorate(dict(base, uid=1, price=1))
        b = decorate(dict(base, uid=55, price=99999))
        self.assertEqual(a["traits"], b["traits"])
        self.assertNotEqual(a["traits"]["code"], collectible_traits("test-nft", 43, "Золотой")["code"])
        self.assertEqual(a["traits"]["background"], "Золотой")

    def test_profile_style_storage_and_unlocks(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""
        CREATE TABLE fp_profile_style(uid INTEGER PRIMARY KEY,theme TEXT DEFAULT 'ice',frame TEXT DEFAULT 'classic',title TEXT DEFAULT 'auto');
        CREATE TABLE fp_album_claims(uid INTEGER, tier TEXT);
        CREATE TABLE fp_profiles(uid INTEGER PRIMARY KEY, favorite_id INTEGER);
        INSERT INTO fp_profiles VALUES(1, 10);
        """)
        c = Cursor(db)
        self.assertIn("Сохранено", change_style(c, 1, "theme", "royal"))
        self.assertIn("Сохранено", change_style(c, 1, "frame", "gold"))
        self.assertIn("недоступно", change_style(c, 1, "title", "legend"))
        self.assertIn("Неизвестная", change_style(c, 1, "bad column", "a"))
        db.execute("INSERT INTO fp_album_claims VALUES(1,'common')")
        self.assertIn("Сохранено", change_style(c, 1, "title", "collector"))
        db.execute("DELETE FROM fp_profiles WHERE uid=1")
        state=style_state(db.execute("SELECT theme,frame,title FROM fp_profile_style").fetchone(),1,"Авто")
        self.assertEqual((state["theme"],state["frame"],state["display_title"]),("royal","gold","Коллекционер"))
        self.assertEqual(style_state(("ice","classic","legend"),0,"Авто")["display_title"],"Авто")

    def test_render_card(self):
        from PIL import Image
        src = BytesIO()
        Image.new("RGBA", (30,30), (255,0,0,128)).save(src,format="PNG")
        a=render_card(src.getvalue(),collectible_traits("x",1,"Огненный закат"))
        b=render_card(src.getvalue(),collectible_traits("x",2,"Золотой"))
        self.assertNotEqual(a,b)
        with Image.open(BytesIO(a)) as im:
            self.assertEqual(im.size,(640,640))
            self.assertEqual(im.format,"JPEG")


class MonitorTests(unittest.TestCase):
    def test_unique_online_and_expiration(self):
        clock=[100000.]
        m=OpsMonitor(lambda:clock[0])
        m.touch(1,"bot")
        m.touch(1,"web")
        m.touch(2,"web")
        self.assertEqual((m.snapshot()["active_5m"],m.snapshot()["bot_5m"],m.snapshot()["web_5m"]),(2,1,2))
        clock[0]+=301
        self.assertEqual(m.snapshot()["active_5m"],0)
        self.assertEqual(m.snapshot()["active_24h"],2)
        clock[0]+=86400
        self.assertEqual(m.snapshot()["active_24h"],0)

    def test_log_messages_not_exposed(self):
        m=OpsMonitor()
        h=ErrorMonitorHandler(m)
        log=logging.getLogger("test.ops")
        log.addHandler(h)
        log.propagate=False
        try:
            try:
                raise RuntimeError("private-token")
            except RuntimeError:
                log.exception("secret user message")
            s=m.snapshot()
            self.assertEqual(s["errors"],1)
            self.assertEqual(s["recent_errors"][0]["kind"],"RuntimeError")
            self.assertNotIn("secret",str(s))
            self.assertNotIn("private-token",str(s))
        finally:
            log.removeHandler(h)


if __name__=="__main__":
    unittest.main()

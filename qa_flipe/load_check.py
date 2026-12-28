"""Mixed concurrent handlers. Uses the in-memory PGlite adapter from telegram_check."""
import asyncio
import datetime as dt
import json
import os
import subprocess
import secrets
import sys
import threading
import time
from types import SimpleNamespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Always use a disposable, locally generated placeholder for the mocked session.
os.environ.update(BOT_TOKEN=f"0:{secrets.token_hex(8)}", DATABASE_URL="invalid", FLIPE_ADMIN_IDS="1")
import bot
import flippy_chat
import tg_admin
import tg_core as tg
import tg_market
import tg_profile as profile

p = subprocess.Popen(
    ["node", str(Path(__file__).with_name("db.mjs"))],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    text=True,
)
lock = threading.Lock()
queries=0
delay = float(os.getenv("QA_SQL_DELAY_MS", "0")) / 1000


class DB:
    def __init__(self):
        lock.acquire()
        self.execute("BEGIN")

    def cursor(self):
        return self

    def execute(self, sql, args=()):
        global queries
        queries+=1
        if delay:
            time.sleep(delay)
        for i in range(len(args)):
            sql = sql.replace("%s", "$" + str(i + 1), 1)
        p.stdin.write(json.dumps([sql, args], default=str) + "\n")
        p.stdin.flush()
        result = json.loads(p.stdout.readline())
        if isinstance(result, dict):
            raise Exception(result, sql)
        self.rows, self.rowcount = result
        self.rowcount = self.rowcount or len(self.rows)

    def fetchone(self):
        return self.fetchall(1)[0] if self.rows else None

    def fetchall(self, n=100000):
        rows, self.rows = self.rows[:n], self.rows[n:]

        def val(x):
            if isinstance(x, str) and len(x) == 24 and x[10] == "T" and x[-1] == "Z":
                return dt.datetime.fromisoformat(x)
            return x

        return [tuple(map(val, r)) for r in rows]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def rollback(self):
        self.execute("ROLLBACK")

    def commit(self):
        self.execute("COMMIT")

    def close(self):
        self.rollback()
        lock.release()


simulated_delay, delay = delay, 0
bot.get_db = DB
bot.init_db()
bot.init_db()
r = flippy_chat.install(DB, [1])
r.winter_initialize()
bot.dashboard.get_db = DB
bot.dashboard.initialize()
bot.operations.get_db = DB
bot.operations.refresh()
bot.control.init(DB)
print("schema OK")





async def exercise(bot):
    run = bot.winter_router.winter_run_db
    bot.api_uid = lambda request: request.uid

    async def read(uid):
        start = time.monotonic()
        request = SimpleNamespace(uid=uid, method="GET", query={})
        if uid % 4 == 0:
            answer = await bot.winter_api(request)
            assert json.loads(answer.body)["state"]["profile"]["telegram_id"] == uid
        elif uid % 4 == 1:
            answer = await bot.api_get_data(request)
            assert json.loads(answer.body)["balance"] == 1000000000 + uid
        elif uid % 4 == 2:
            assert await bot.get_card(uid, "test")
        else:
            assert (await bot.api_music_state(request)).status == 200
        return (time.monotonic()-start)*1000

    for n in (10, 25, 50, 100):
        before=queries
        start = time.monotonic()
        results = await asyncio.gather(*(read(i+1) for i in range(n)),return_exceptions=True)
        ok = sorted(t for t in results if isinstance(t,float))
        print("users",n,"completed",len(ok),"db_calls",queries-before,"elapsed_ms",round((time.monotonic()-start)*1000),
              "p95_ms",round(ok[(95*len(ok)-1)//100]) if ok else None,flush=True)
        for outcome in results:
            if isinstance(outcome,Exception):
                raise outcome

    await asyncio.gather(*(run(bot.tg.transfer,bot.get_db,1,"same-request",2,1000) for _ in range(25)))
    with bot.get_db() as conn:
        c=conn.cursor()
        c.execute("SELECT balance FROM users WHERE user_id IN (1,2) ORDER BY user_id")
        assert c.fetchall()==[(1000000001-1000,),(1000000002+1000,)]
    print("25 identical transfers, one debit and one credit")



try:
    bot.hub.get_db=DB
    bot.hub.initialize()
    bot.winter_router=r
    with tg.transaction(DB) as c:
        c.execute("""INSERT INTO users(user_id,username,balance)
                     SELECT x,'player'||x,1000000000+x FROM generate_series(1,100) x""")
        c.execute("""INSERT INTO fp_chat_keys(uid,tier,n)
                     SELECT x,'common',10 FROM generate_series(1,100) x""")
    delay = simulated_delay
    asyncio.run(exercise(bot))
finally:
    p.stdin.close()
    p.wait(timeout=30)

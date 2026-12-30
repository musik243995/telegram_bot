"""Persistent, bounded operations history, admin tools and calendar event configuration."""
import contextvars
import json
import re
import threading
import time

# Only trusted handler names, route names and authenticated user IDs are installed here.
operation_context = contextvars.ContextVar("game_operation", default=None)
USER_WRITE = re.compile(r"\b(?:UPDATE\s+|INSERT\s+INTO\s+)users\b", re.I)
DEFAULT_REWARDS = dict(daily_xp=100,premium_xp=200,event_name="",event_bonus=0,event_until=0)
MAX_UID = 2**63-1

SCHEMA = """
CREATE TABLE IF NOT EXISTS game_balance_ledger(
 id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, actor BIGINT, source TEXT NOT NULL,
 balance_delta NUMERIC(21,0) NOT NULL, coins_delta NUMERIC(21,0) NOT NULL,
 balance_after BIGINT NOT NULL, coins_after BIGINT NOT NULL,
 at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS game_balance_ledger_uid ON game_balance_ledger(uid,id DESC);
CREATE TABLE IF NOT EXISTS game_transfer_log(
 id BIGSERIAL PRIMARY KEY, sender BIGINT NOT NULL, recipient BIGINT NOT NULL, amount BIGINT NOT NULL,
 flags TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[], at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS game_transfer_sender ON game_transfer_log(sender,at DESC);
CREATE INDEX IF NOT EXISTS game_transfer_recipient ON game_transfer_log(recipient,at DESC);
CREATE INDEX IF NOT EXISTS game_transfer_flags ON game_transfer_log(id DESC) WHERE cardinality(flags)>0;
CREATE TABLE IF NOT EXISTS game_admin_audit(
 id BIGSERIAL PRIMARY KEY, actor BIGINT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
 at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS game_metric_samples(
 bucket BIGINT PRIMARY KEY, active INTEGER NOT NULL, bot INTEGER NOT NULL, web INTEGER NOT NULL,
 players INTEGER NOT NULL, economy NUMERIC(30,0) NOT NULL, coins NUMERIC(30,0) NOT NULL
);
-- Keep the ledger trigger and its columns in sync in one transaction.
-- The lock in Dashboard.initialize serializes overlapping Railway starts.
DO $wide$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM tg_boot WHERE version=32) THEN
  DROP TRIGGER IF EXISTS game_balance_audit ON users;
  ALTER TABLE users ALTER COLUMN balance TYPE numeric(38,0),
                    ALTER COLUMN bank_balance TYPE numeric(38,0);
  ALTER TABLE game_balance_ledger ALTER COLUMN balance_delta TYPE numeric(38,0),
                                  ALTER COLUMN balance_after TYPE numeric(38,0);
  ALTER TABLE game_transfer_log ALTER COLUMN amount TYPE numeric(38,0);
  ALTER TABLE game_metric_samples ALTER COLUMN economy TYPE numeric(60,0);
  ALTER TABLE tg_holds ALTER COLUMN amount TYPE numeric(38,0);
  ALTER TABLE IF EXISTS fp_mines ALTER COLUMN stake TYPE numeric(38,0);
  INSERT INTO tg_boot VALUES(32);
 END IF;
END $wide$;
CREATE OR REPLACE FUNCTION game_track_balance() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
 old_balance NUMERIC :=  COALESCE(OLD.balance,0);
 old_coins BIGINT := COALESCE(OLD.coins,0);
 new_balance NUMERIC :=  COALESCE(NEW.balance,0);
 new_coins BIGINT := COALESCE(NEW.coins,0);
BEGIN
 IF old_balance IS DISTINCT FROM new_balance OR old_coins IS DISTINCT FROM new_coins THEN
  INSERT INTO game_balance_ledger(uid,actor,source,balance_delta,coins_delta,balance_after,coins_after)
  VALUES(NEW.user_id,NULLIF(current_setting('flippy.actor',true),'')::bigint,
         COALESCE(NULLIF(current_setting('flippy.source',true),''),'system'),
         new_balance::numeric-old_balance::numeric,new_coins::numeric-old_coins::numeric,new_balance,new_coins);
 END IF;
 RETURN NEW;
END $$;
DO $$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid='users'::regclass AND tgname='game_balance_audit' AND NOT tgisinternal) THEN
  CREATE TRIGGER game_balance_audit AFTER UPDATE OF balance,coins ON users FOR EACH ROW EXECUTE FUNCTION game_track_balance();
 END IF;
END $$;
"""


def reward_settings(c, now=None):
    if now is None:now=time.time()
    c.execute("SELECT value FROM app_settings WHERE key='game_calendar_settings'")
    row=c.fetchone()
    result=DEFAULT_REWARDS.copy()
    if row:
        try:
            raw=json.loads(row[0])
            for key in result:
                if key in raw:result[key]=raw[key]
        except (ValueError,TypeError):pass
    result["event_active"]=bool(result["event_name"] and result["event_bonus"] and result["event_until"]>now)
    return result


def validate_rewards(data, now=None):
    if not isinstance(data,dict):raise ValueError("Некорректные настройки")
    if now is None:now=time.time()
    vals={}
    for name,limit in (("daily_xp",1000),("premium_xp",2000),("event_bonus",1000),("duration_hours",168)):
        v=data.get(name)
        if type(v) is not int or not 0<=v<=limit:raise ValueError(f"Допустимо от 0 до {limit}: {name}")
        vals[name]=v
    title=data.get("event_name","")
    if not isinstance(title,str) or len(title.strip())>60:raise ValueError("Название события до 60 символов")
    if vals["premium_xp"]<vals["daily_xp"]:raise ValueError("Премиум XP не меньше обычного")
    if vals["duration_hours"] and (not title.strip() or not vals["event_bonus"]):
        raise ValueError("Для события нужно название и бонус XP")
    vals["event_name"]=title.strip()
    vals["event_until"]=int(now)+vals.pop("duration_hours")*3600
    return vals


def daily_xp(settings,premium):
    return settings["premium_xp" if premium else "daily_xp"]+(settings["event_bonus"] if settings["event_active"] else 0)


def transfer_flags(amount, sender_balance, recent_count, reverse):
    flags=[]
    if amount>=1_000_000_000:flags.append("large")
    if amount>=100_000_000 and amount*10>=sender_balance*9:flags.append("drain")
    if recent_count>=4:flags.append("rapid")
    if reverse:flags.append("reverse")
    return flags


def record_transfer(c,sender,recipient,amount,sender_balance):
    # The caller holds both player rows FOR UPDATE in ID order. Queries see
    # committed prior transfers, and this row commits with the debit/credit.
    c.execute("SELECT COUNT(*) FROM game_transfer_log WHERE sender=%s AND at>=NOW()-INTERVAL '10 minutes'",(sender,))
    count=c.fetchone()[0]
    c.execute("SELECT EXISTS(SELECT 1 FROM game_transfer_log WHERE sender=%s AND recipient=%s AND at>=NOW()-INTERVAL '30 minutes' AND amount::numeric*2 >= %s)",(recipient,sender,amount))
    reverse=c.fetchone()[0]
    flags=transfer_flags(amount,sender_balance,count,reverse)
    c.execute("INSERT INTO game_transfer_log(sender,recipient,amount,flags) VALUES(%s,%s,%s,%s)",(sender,recipient,amount,flags))
    return flags


def safe_before(value):
    if value is None or value=="":return MAX_UID
    v=int(value)
    if not 1<=v<=MAX_UID:raise ValueError("Некорректная страница")
    return v


class Dashboard:
    def __init__(self,get_db):
        self.get_db=get_db
        self.ready=False
        self.lock=threading.Lock()
        self.rank_lock=threading.Lock()
        self.rank_cache=None

    def initialize(self):
        if self.ready:return
        with self.lock:
            if self.ready:return
            with self.get_db() as db:
                c=db.cursor()
                c.execute("SET LOCAL lock_timeout='3s'")
                c.execute("SELECT pg_advisory_xact_lock(648207113)")
                c.execute(SCHEMA)
                db.commit()
            self.ready=True

    def audit(self,actor,action,detail=""):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",(actor,action[:90],detail[:240]))
            db.commit()

    def history(self,uid,before=None):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT id,source,balance_delta,coins_delta,balance_after,coins_after,EXTRACT(EPOCH FROM at)::bigint
                FROM game_balance_ledger WHERE uid=%s AND id<%s ORDER BY id DESC LIMIT 41""",(uid,safe_before(before)))
            rows=c.fetchall()
        return dict(rows=[dict(id=str(r[0]),source=r[1],balance_delta=str(r[2]),coins_delta=str(r[3]),
                               balance_after=str(r[4]),coins_after=str(r[5]),at=r[6]) for r in rows[:40]],
                    next=str(rows[39][0]) if len(rows)>40 else None)

    def search(self,query,admin=False):
        q=query.strip().lstrip("@").strip()
        if not 1<=len(q)<=64:return []
        with self.get_db() as db:
            c=db.cursor()
            allowed="" if admin else " AND COALESCE(banned,0)=0"
            if q.isdigit() and int(q)<=MAX_UID:
                c.execute("SELECT user_id,custom_name,username,COALESCE(banned,0) FROM users WHERE user_id=%s"+allowed,(int(q),))
            else:
                c.execute("""SELECT user_id,custom_name,username,COALESCE(banned,0) FROM users
                    WHERE (LOWER(username)=LOWER(%s) OR LOWER(custom_name)=LOWER(%s)
                    OR (length(%s)>=2 AND (strpos(lower(username),lower(%s))=1 OR strpos(lower(custom_name),lower(%s))=1)))"""
                    +allowed+" ORDER BY (LOWER(username)=LOWER(%s)) DESC NULLS LAST,user_id LIMIT 12",(q,q,q,q,q,q))
            rows=c.fetchall()
        return [dict(id=str(r[0]),name=r[1] or r[2] or "Игрок",username=r[2] or "",**({"banned":bool(r[3])} if admin else {})) for r in rows]

    def ranking(self):
        with self.rank_lock:
            if self.rank_cache and time.monotonic()-self.rank_cache[0]<20:return self.rank_cache[1]
            with self.get_db() as db:
                c=db.cursor()
                c.execute("""SELECT u.user_id,u.custom_name,u.username,COUNT(DISTINCT i.slug),COUNT(*),COALESCE(SUM(i.price),0)
                    FROM fp_chat_items i JOIN users u ON u.user_id=i.uid WHERE NOT i.sold AND COALESCE(u.banned,0)=0
                    GROUP BY u.user_id,u.custom_name,u.username ORDER BY 4 DESC,5 DESC,6 DESC,u.user_id LIMIT 50""")
                rows=[dict(id=str(r[0]),name=r[1] or r[2] or "Игрок",username=r[2] or "",unique=r[3],count=r[4],value=str(r[5])) for r in c.fetchall()]
            self.rank_cache=(time.monotonic(),rows)
            return rows

    def admin_player(self,uid,before=None):
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT user_id,custom_name,username,COALESCE(banned,0),COALESCE(balance,0),COALESCE(coins,0) FROM users WHERE user_id=%s",(uid,))
            row=c.fetchone()
            if not row:return None
            c.execute("SELECT action_type,action_details,EXTRACT(EPOCH FROM timestamp)::bigint FROM user_logs WHERE user_id=%s ORDER BY id DESC LIMIT 30",(uid,))
            logs=[dict(kind=r[0],detail=r[1],at=r[2]) for r in c.fetchall()]
        return dict(player=dict(id=str(row[0]),name=row[1] or row[2] or "Игрок",username=row[2] or "",banned=bool(row[3]),balance=str(row[4]),coins=str(row[5])),history=self.history(uid,before),legacy=logs)

    def flags(self,before=None):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT id,sender,recipient,amount,flags,EXTRACT(EPOCH FROM at)::bigint
                FROM game_transfer_log WHERE cardinality(flags)>0 AND id<%s ORDER BY id DESC LIMIT 41""",(safe_before(before),))
            rows=c.fetchall()
        return dict(rows=[dict(id=str(r[0]),sender=str(r[1]),recipient=str(r[2]),amount=str(r[3]),flags=r[4],at=r[5]) for r in rows[:40]],next=str(rows[39][0]) if len(rows)>40 else None)

    def audit_log(self,before=None):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT id,actor,action,detail,EXTRACT(EPOCH FROM at)::bigint FROM game_admin_audit WHERE id<%s ORDER BY id DESC LIMIT 41",(safe_before(before),))
            rows=c.fetchall()
        return dict(rows=[dict(id=str(r[0]),actor=str(r[1]),action=r[2],detail=r[3],at=r[4]) for r in rows[:40]],next=str(rows[39][0]) if len(rows)>40 else None)

    def rewards(self):
        with self.get_db() as db:return reward_settings(db.cursor())

    def save_rewards(self,actor,data):
        self.initialize()
        vals=validate_rewards(data)
        with self.get_db() as db:
            c=db.cursor()
            c.execute("INSERT INTO app_settings(key,value) VALUES('game_calendar_settings',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(json.dumps(vals,ensure_ascii=False),))
            c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,'calendar_settings',%s)",(actor,json.dumps(vals,ensure_ascii=False)[:240]))
            db.commit()
            return reward_settings(c)

    def sample(self,activity,economy,now=None):
        self.initialize()
        now=time.time() if now is None else now
        bucket=int(now//900)*900
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""INSERT INTO game_metric_samples(bucket,active,bot,web,players,economy,coins)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(bucket) DO UPDATE SET
                active=EXCLUDED.active,bot=EXCLUDED.bot,web=EXCLUDED.web,players=EXCLUDED.players,economy=EXCLUDED.economy,coins=EXCLUDED.coins""",
                (bucket,activity["active_5m"],activity["bot_5m"],activity["web_5m"],economy["players"],economy["total"],economy["coins"]))
            c.execute("DELETE FROM game_metric_samples WHERE bucket<%s",(bucket-7*86400,))
            db.commit()

    def chart(self):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT bucket,active,bot,web,players,economy,coins FROM game_metric_samples WHERE bucket>=%s ORDER BY bucket",(int(time.time())-86400,))
            return [dict(at=r[0],active=r[1],bot=r[2],web=r[3],players=r[4],economy=str(r[5]),coins=str(r[6])) for r in c.fetchall()]

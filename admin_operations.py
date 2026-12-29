"""Durable operational controls, scheduled actions and read-only player tools."""
import json
import re
import threading
import time
import tempfile
import os
import zipfile
import shutil
import subprocess
from pathlib import Path

from game_dashboard import validate_rewards, reward_settings
from community_hub import cleaned_text, valid_id

FEATURES = {
    "cases": "NFT и обычные кейсы",
    "market": "NFT-маркет",
    "pass": "Флипи-пасс",
    "calendar": "Календарь",
    "sim": "Сим-карты и их рынок",
    "battles": "Битвы кейсов",
    "casino": "Казино",
    "transfers": "Переводы денег",
    "gifts": "Подарки NFT",
    "coin_top": "Топ по койнам",
}
BOT_FEATURES = {
    "market_input":"market","pay_action":"transfers","pay_history":"transfers",
    "cases": "cases", "case_menu": "cases", "free_case_command":"cases", "market_menu": "market",
    "market_callback": "market", "lot_callback": "market", "list_start": "market", "list_price": "market",
    "pass_menu": "pass", "text_quests":"pass", "calendar": "calendar",
    "gift_start": "gifts", "gift_recipient": "gifts", "gift_number": "gifts", "gift_finish": "gifts",
    "mines_start":"casino", "mines_move":"casino",
    "text_casino": "casino", "casino_roulette": "casino", "casino_poker": "casino",
    "game_darts": "casino", "game_basketball": "casino", "transfer_money": "transfers",
    "text_top_coins": "coin_top",
}
FP_FEATURES = {
    "tickets":"pass","redeem":"cases",
    "current":"pass","takeall":"pass","milestone":"pass","find":"market","purchase":"market","change":"market",
    "cases":"cases", "free_case":"cases","offer":"cases","paid":"cases", "open":"cases", "market":"market", "lot":"market",
    "buy":"market", "list":"market", "list_start":"market",
    "page":"pass", "premium":"pass", "quests":"pass", "quest":"pass", "claim":"pass",
    "daily":"calendar", "calendar":"calendar",
    "gift":"gifts", "gift_start":"gifts", "gift_confirm":"gifts",
}
WEB_FEATURES = {
    "/api/open_case":"cases", "/api/nft-market":"market",
    "/api/battle_pass":"pass", "/api/battle_pass/claim":"pass", "/api/battle_pass/claim_quest":"pass",
    "/api/buy_phone":"sim", "/api/roll_sim":"sim", "/api/get_sims":"sim",
    "/api/market/get_listings":"sim", "/api/market/list_sim":"sim", "/api/market/buy_sim":"sim",
    "/api/battles":"battles", "/api/battles/create":"battles", "/api/battles/join":"battles",
    # Allow cash-out, collecting saved rewards, unlisting and other settlement operations.
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS game_ops_settings(id INTEGER PRIMARY KEY CHECK(id=1),
 maintenance BOOLEAN NOT NULL DEFAULT FALSE, features JSONB NOT NULL DEFAULT '{}'::jsonb,
 alerts BOOLEAN NOT NULL DEFAULT FALSE, changed TIMESTAMPTZ NOT NULL DEFAULT NOW());
INSERT INTO game_ops_settings(id) VALUES(1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS game_ops_schedule(
 id BIGSERIAL PRIMARY KEY, actor BIGINT NOT NULL, run_at TIMESTAMPTZ NOT NULL,
 kind TEXT NOT NULL, payload JSONB NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 finished TIMESTAMPTZ, created TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE INDEX IF NOT EXISTS game_ops_schedule_due ON game_ops_schedule(run_at,id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS game_notice_reads(
 uid BIGINT NOT NULL, notice TEXT NOT NULL, read_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 PRIMARY KEY(uid,notice));
CREATE TABLE IF NOT EXISTS game_home_prefs(uid BIGINT PRIMARY KEY, layout JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS game_ops_transfer_blocks(
 uid BIGINT PRIMARY KEY, until_at TIMESTAMPTZ NOT NULL, actor BIGINT NOT NULL,
 changed TIMESTAMPTZ NOT NULL DEFAULT NOW());
"""
HOME = ("pass", "cases", "calendar", "market", "collections", "search", "history", "records")
NOTICE_ID = re.compile(r"^(?:market|news|daily|support|transfer|gift):[0-9\-]{1,30}$")


def bot_feature(handler, callback=None):
    if handler in ("auction_home","auction_action","auction_amount") or callback and callback.startswith("auc:"):return "market"
    if callback and callback.startswith("fp:"):
        return FP_FEATURES.get(callback.split(":")[1]) or BOT_FEATURES.get(handler)
    return BOT_FEATURES.get(handler)


def validate_action(kind, data, now=None):
    if not isinstance(data, dict):
        raise ValueError("Некорректные параметры")
    if kind in ("maintenance", "alerts"):
        if type(data.get("enabled")) is not bool: raise ValueError("Укажите состояние")
        return {"enabled": data["enabled"]}
    if kind in ("feature", "test"):
        if data.get("key") not in FEATURES or type(data.get("enabled")) is not bool:
            raise ValueError("Неизвестная функция")
        return {"key": data["key"], "enabled": data["enabled"]}
    if kind == "news":
        return {"title":cleaned_text(data.get("title"),100,"Заголовок"),
                "body":cleaned_text(data.get("body"),1200,"Новость")}
    if kind == "event":
        if type(data.get("bonus")) is not int or not 1<=data["bonus"]<=1000:
            raise ValueError("Бонус XP: 1–1000")
        if type(data.get("hours")) is not int or not 1<=data["hours"]<=168:
            raise ValueError("Длительность: 1–168 часов")
        return {"title":cleaned_text(data.get("title"),60,"Событие"),"bonus":data["bonus"],"hours":data["hours"]}
    raise ValueError("Неизвестное действие")


def validate_home(data):
    if not isinstance(data,list) or len(data)>len(HOME) or any(not isinstance(x,str) or x not in HOME for x in data) or len(set(data))!=len(data):
        raise ValueError("Некорректный порядок")
    return data


def normalize_settings(row):
    raw=row[1] or {}
    testing={k:raw.get("test:"+k) is True for k in FEATURES}
    return {"maintenance":bool(row[0]),"features":{k:bool(raw.get(k,True)) and not testing[k] for k in FEATURES},
            "testing":testing,"alerts":bool(row[2])}


def transfer_block_minutes(value):
    if type(value) is not int or not 0<=value<=30*24*60:
        raise ValueError("Укажите срок от 1 до 43 200 минут (30 дней); 0 — снять блокировку")
    return value


def restricted_transfer(c,sender,recipient):
    """Call after locking both wallet rows, in the same transfer transaction."""
    c.execute("SELECT uid, CEIL(EXTRACT(EPOCH FROM (until_at-clock_timestamp())))::bigint "
              "FROM game_ops_transfer_blocks WHERE uid IN (%s,%s) AND until_at>clock_timestamp()",
              (sender,recipient))
    blocked=dict(c.fetchall())
    if sender in blocked:
        return f"🔒 Ваши переводы временно заблокированы. Осталось {max(1,(blocked[sender]+59)//60)} мин."
    if recipient in blocked:
        return "🔒 Получатель временно не может принимать переводы."
    return None


class Operations:
    def __init__(self,get_db):
        self.get_db=get_db
        self.ready=False
        self.lock=threading.Lock()
        self.cache_lock=threading.Lock()
        self.backup_lock=threading.Lock()
        self.cached=normalize_settings((False,{},False))

    def initialize(self):
        if self.ready:return
        with self.lock:
            if self.ready:return
            with self.get_db() as db:
                c=db.cursor()
                c.execute("SET LOCAL lock_timeout='3s'")
                c.execute("SELECT pg_advisory_xact_lock(648207119)")
                c.execute(SCHEMA);db.commit()
            self.ready=True

    def _settings(self,c,lock=False):
        c.execute("SELECT maintenance,features,alerts FROM game_ops_settings WHERE id=1"+(" FOR UPDATE" if lock else ""))
        return normalize_settings(c.fetchone())

    def refresh(self):
        self.initialize()
        with self.cache_lock, self.get_db() as db:
            self.cached=self._settings(db.cursor())
            return self.cached

    def allowed(self,key):
        return self.cached["features"].get(key,True)

    def feature_notice(self,key):
        if self.cached.get("testing",{}).get(key):
            return FEATURES[key]+": функция на тестировании у администраторов."
        return FEATURES[key]+": функция временно отключена."

    @staticmethod
    def audit(c,actor,kind,detail):
        c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",(actor,kind,detail[:240]))

    def _apply(self,c,actor,kind,data,source="direct"):
        if kind in ("maintenance","alerts","feature","test"):
            state=self._settings(c,True)
            if kind in ("feature","test"):
                key=data["key"]
                state["testing"][key]=kind=="test" and data["enabled"]
                state["features"][key]=not data["enabled"] if kind=="test" else data["enabled"]
            else:state[kind]=data["enabled"]
            stored={**state["features"],**{"test:"+k:v for k,v in state["testing"].items() if v}}
            c.execute("UPDATE game_ops_settings SET maintenance=%s,features=%s::jsonb,alerts=%s,changed=NOW() WHERE id=1",
                      (state["maintenance"],json.dumps(stored),state["alerts"]))
        elif kind=="news":
            c.execute("INSERT INTO hub_news(author,title,body) VALUES(%s,%s,%s)",(actor,data["title"],data["body"]))
        elif kind=="event":
            # Preserve regular calendar rewards; start the bonus when the job executes.
            c.execute("SELECT pg_advisory_xact_lock(648207120)")
            base=reward_settings(c)
            vals=validate_rewards(dict(daily_xp=base["daily_xp"],premium_xp=base["premium_xp"],event_name=data["title"],event_bonus=data["bonus"],duration_hours=data["hours"]))
            c.execute("INSERT INTO app_settings(key,value) VALUES('game_calendar_settings',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(json.dumps(vals,ensure_ascii=False),))
        self.audit(c,actor,"ops:"+kind,source+" · "+json.dumps({k:v for k,v in data.items() if k!="body"},ensure_ascii=False))

    def set(self,actor,kind,data):
        self.initialize()
        payload=validate_action(kind,data)
        if kind not in ("maintenance","alerts","feature","test"):raise ValueError("Используйте планировщик")
        with self.get_db() as db:
            c=db.cursor();self._apply(c,actor,kind,payload);db.commit()
        return self.refresh()

    def set_transfer_block(self,actor,target,minutes):
        self.initialize()
        minutes=transfer_block_minutes(minutes)
        if type(target) is not int and not isinstance(target,str):raise ValueError("Укажите @username или ID игрока")
        target=str(target or "").strip()
        if not target or len(target)>64:raise ValueError("Укажите @username или ID игрока")
        with self.get_db() as db:
            c=db.cursor()
            # The same users row lock is acquired by all direct money transfers.
            if target.isascii() and target.isdigit():
                c.execute("SELECT user_id,username FROM users WHERE user_id=%s FOR UPDATE",(valid_id(target),))
            else:
                name=target.lstrip("@")
                if not re.fullmatch(r"[A-Za-z0-9_]{1,64}",name):raise ValueError("Укажите @username или ID игрока")
                c.execute("SELECT user_id,username FROM users WHERE LOWER(username)=%s ORDER BY user_id LIMIT 2 FOR UPDATE",(name.lower(),))
            rows=c.fetchall()
            if not rows:raise ValueError("Игрок не найден")
            if len(rows)!=1:raise ValueError("Найдено несколько игроков. Укажите точный ID")
            uid,username=rows[0]
            if minutes:
                c.execute("""INSERT INTO game_ops_transfer_blocks(uid,until_at,actor)
                    VALUES(%s,clock_timestamp()+%s*INTERVAL '1 minute',%s)
                    ON CONFLICT(uid) DO UPDATE SET until_at=EXCLUDED.until_at,actor=EXCLUDED.actor,changed=NOW()
                    RETURNING EXTRACT(EPOCH FROM until_at)::bigint""",(uid,minutes,actor))
                until=c.fetchone()[0]
            else:
                c.execute("DELETE FROM game_ops_transfer_blocks WHERE uid=%s",(uid,))
                until=None
            self.audit(c,actor,"ops:transfer_block" if minutes else "ops:transfer_unblock",f"ID {uid} · {minutes} мин.")
            db.commit()
        return {"uid":str(uid),"username":username,"until":until,"minutes":minutes}

    def transfer_blocks(self):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT b.uid,u.username,u.custom_name,EXTRACT(EPOCH FROM b.until_at)::bigint,b.actor
                FROM game_ops_transfer_blocks b JOIN users u ON u.user_id=b.uid
                WHERE b.until_at>clock_timestamp() ORDER BY b.until_at,b.uid LIMIT 100""")
            return [dict(uid=str(uid),username=username,name=custom or username or "Игрок",until=until,actor=str(actor))
                    for uid,username,custom,until,actor in c.fetchall()]

    def schedule(self,actor,kind,data,when):
        self.initialize()
        if kind not in ("maintenance","feature","news","event"):raise ValueError("Неизвестное действие")
        payload=validate_action(kind,data)
        now=time.time()
        if type(when) is not int or not now+10<=when<=now+366*86400:raise ValueError("Выберите время от 10 секунд до года вперёд")
        with self.get_db() as db:
            c=db.cursor()
            c.execute("INSERT INTO game_ops_schedule(actor,run_at,kind,payload) VALUES(%s,to_timestamp(%s),%s,%s::jsonb) RETURNING id",(actor,when,kind,json.dumps(payload,ensure_ascii=False)))
            key=c.fetchone()[0];self.audit(c,actor,"ops:schedule",f"#{key} {kind}");db.commit()
        return str(key)

    def jobs(self):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT id,kind,payload,status,EXTRACT(EPOCH FROM run_at)::bigint,actor
                         FROM game_ops_schedule ORDER BY (status='pending') DESC,
                         CASE WHEN status='pending' THEN run_at END ASC, id DESC LIMIT 80""")
            return [dict(id=str(i),kind=k,payload=p,status=s,at=t,actor=str(a)) for i,k,p,s,t,a in c.fetchall()]

    def cancel(self,actor,id_):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor();c.execute("UPDATE game_ops_schedule SET status='cancelled',finished=NOW() WHERE id=%s AND status='pending'",(valid_id(id_),))
            if not c.rowcount:raise ValueError("Задача уже завершена или не найдена")
            self.audit(c,actor,"ops:cancel",str(id_));db.commit()

    def run_due(self):
        self.initialize()
        # One transaction per job, so a restart cannot repeat a successful action.
        for _ in range(20):
            with self.get_db() as db:
                c=db.cursor()
                c.execute("SELECT pg_try_advisory_xact_lock(648207121)")
                if not c.fetchone()[0]:break
                c.execute("""SELECT id,actor,kind,payload FROM game_ops_schedule
                    WHERE status='pending' AND run_at<=NOW() ORDER BY run_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""")
                row=c.fetchone()
                if not row:break
                i,actor,kind,data=row
                c.execute("SAVEPOINT job")
                try:
                    self._apply(c,actor,kind,validate_action(kind,data),"scheduled")
                except Exception:
                    c.execute("ROLLBACK TO SAVEPOINT job")
                    c.execute("UPDATE game_ops_schedule SET status='failed',finished=NOW() WHERE id=%s",(i,))
                    self.audit(c,actor,"ops:failed",f"#{i} {kind}")
                else:
                    c.execute("UPDATE game_ops_schedule SET status='done',finished=NOW() WHERE id=%s",(i,))
                db.commit()
        return self.refresh()

    def duplicates(self):
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT slug,serial,COUNT(*),ARRAY_AGG(id ORDER BY id)
                 FROM fp_chat_items GROUP BY slug,serial HAVING COUNT(*)>1 OR serial IS NULL OR slug IS NULL OR serial<=0
                 ORDER BY COUNT(*) DESC,slug,serial LIMIT 100""")
            rows=[dict(slug=s,serial=str(n) if n is not None else None,count=count,ids=[str(i) for i in ids[:30]]) for s,n,count,ids in c.fetchall()]
            c.execute("""SELECT i.slug,MAX(i.serial),COALESCE(s.n,0) FROM fp_chat_items i
                 LEFT JOIN fp_chat_serial s ON s.slug=i.slug GROUP BY i.slug,s.n
                 HAVING MAX(i.serial)>COALESCE(s.n,0) LIMIT 100""")
            counters=[dict(slug=s,max_serial=str(n),counter=str(k)) for s,n,k in c.fetchall()]
        return {"duplicates":rows,"counters":counters}

    def search_nfts(self,uid,query):
        q=cleaned_text(query,64,"Поиск")
        m=re.fullmatch(r"(.*?)\s*#(\d{1,19})",q)
        name=m[1].strip() if m else q
        serial=valid_id(m[2]) if m else None
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT i.id,i.slug,i.name,i.serial,i.tier,i.market_price,i.uid
                FROM fp_chat_items i JOIN users u ON u.user_id=i.uid
                WHERE NOT i.sold AND COALESCE(u.banned,0)=0 AND (i.uid=%s OR i.market_price IS NOT NULL)
                AND (%s='' OR strpos(lower(i.name),lower(%s))>0 OR strpos(lower(i.slug),lower(%s))>0)
                AND (%s::bigint IS NULL OR i.serial=%s::bigint)
                ORDER BY (i.uid=%s) DESC,i.id DESC LIMIT 24""",(uid,name,name,name,serial,serial,uid))
            return [dict(id=str(i),slug=s,name=n,serial=str(num),tier=t,price=str(p) if p is not None else None,mine=owner==uid) for i,s,n,num,t,p,owner in c.fetchall()]

    def balance_chart(self,uid,days):
        if days not in (7,30,90):raise ValueError("Допустимо 7, 30 или 90 дней")
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT COALESCE(balance,0) FROM users WHERE user_id=%s",(uid,))
            row=c.fetchone()
            if not row:raise ValueError("Сначала откройте бота")
            c.execute("""SELECT DISTINCT ON ((at AT TIME ZONE 'UTC')::date)
                (at AT TIME ZONE 'UTC')::date::text,balance_after FROM game_balance_ledger
                WHERE uid=%s AND at>=CURRENT_TIMESTAMP-(%s * INTERVAL '1 day')
                ORDER BY (at AT TIME ZONE 'UTC')::date,id DESC""",(uid,days))
            points=[{"day":day,"balance":str(b)} for day,b in c.fetchall()]
            return {"points":points,"current":str(row[0]),"days":days}

    def home(self,uid,layout=None):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            if layout is not None:
                layout=validate_home(layout)
                c.execute("INSERT INTO game_home_prefs(uid,layout) VALUES(%s,%s::jsonb) ON CONFLICT(uid) DO UPDATE SET layout=EXCLUDED.layout",(uid,json.dumps(layout)))
                db.commit()
            else:
                c.execute("SELECT layout FROM game_home_prefs WHERE uid=%s",(uid,));r=c.fetchone()
                layout=r[0] if r else list(HOME)
            return layout

    def read_notices(self,uid,ids=None):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            if ids is not None:
                if not isinstance(ids,list) or len(ids)>100 or any(not isinstance(i,str) or not NOTICE_ID.fullmatch(i) for i in ids):
                    raise ValueError("Некорректные уведомления")
                if ids:c.execute("INSERT INTO game_notice_reads(uid,notice) SELECT %s,unnest(%s::text[]) ON CONFLICT DO NOTHING",(uid,ids))
                c.execute("DELETE FROM game_notice_reads WHERE uid=%s AND read_at<NOW()-INTERVAL '90 days'",(uid,));db.commit()
            c.execute("SELECT notice FROM game_notice_reads WHERE uid=%s ORDER BY read_at DESC LIMIT 500",(uid,))
            return [x[0] for x in c.fetchall()]

    def extra_notices(self,uid):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT id,sender,amount,EXTRACT(EPOCH FROM at)::bigint FROM game_transfer_log
                         WHERE recipient=%s ORDER BY id DESC LIMIT 20""",(uid,))
            out=[dict(id="transfer:"+str(i),kind="transfer",title="Получен перевод",body=f"+{amount:,} ¢ · ID {sender}".replace(","," "),at=at) for i,sender,amount,at in c.fetchall()]
            c.execute("""SELECT m.id,m.body,EXTRACT(EPOCH FROM m.at)::bigint FROM hub_ticket_messages m
                         JOIN hub_tickets t ON t.id=m.ticket_id WHERE t.uid=%s AND m.is_admin
                         ORDER BY m.id DESC LIMIT 15""",(uid,))
            out.extend(dict(id="support:"+str(i),kind="support",title="Ответ поддержки",body=b[:160],at=at) for i,b,at in c.fetchall())
            return out

    def backup(self,database_url=None):
        """Return a private temporary file; caller must delete it after download.
        Native PostgreSQL dump preferred. Fallback is a consistent CSV data archive
        with table/column metadata and owned sequence values, not a full schema dump."""
        if not self.backup_lock.acquire(blocking=False):raise ValueError("Резервная копия уже создаётся")
        folder=tempfile.mkdtemp(prefix="flippy-backup-")
        os.chmod(folder,0o700)
        try:
            dump=shutil.which("pg_dump")
            if dump and database_url:
                from psycopg2.extensions import parse_dsn
                dsn=parse_dsn(database_url)
                env=os.environ.copy()
                for key,var in (("host","PGHOST"),("port","PGPORT"),("dbname","PGDATABASE"),("user","PGUSER"),("password","PGPASSWORD"),("sslmode","PGSSLMODE")):
                    if key in dsn:env[var]=dsn[key]
                env["PGCONNECT_TIMEOUT"]="10"
                path=Path(folder)/"flippy-public.dump"
                try:
                    subprocess.run([dump,"--format=custom","--schema=public","--no-owner","--no-acl","--no-password","--file",str(path)],env=env,check=True,timeout=240,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    return str(path),"pg_dump"
                except (OSError,subprocess.SubprocessError):
                    path.unlink(missing_ok=True)
            from psycopg2 import sql
            path=Path(folder)/"flippy-public-data.zip"
            manifest={"format":"flippy-postgresql-data-v1","schema":"public","created_utc":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"tables":[],"sequences":[]}
            with self.get_db() as db,zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=5) as archive:
                db.rollback()  # reset any pool health-check transaction
                c=db.cursor()
                c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                c.execute("SET LOCAL statement_timeout='120s'")
                c.execute("""SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name""")
                deadline=time.monotonic()+240
                for idx,(table,) in enumerate(c.fetchall()):
                    if time.monotonic()>deadline:raise TimeoutError("Backup deadline exceeded")
                    c.execute("""SELECT column_name,data_type,udt_name FROM information_schema.columns
                        WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position""",(table,))
                    columns=c.fetchall(); entry=f"tables/{idx:04d}.csv"
                    with archive.open(entry,"w",force_zip64=True) as f:
                        c.copy_expert(sql.SQL("COPY {}.{} TO STDOUT WITH (FORMAT CSV, HEADER TRUE, ENCODING 'UTF8')").format(sql.Identifier("public"),sql.Identifier(table)).as_string(c),f)
                    manifest["tables"].append({"name":table,"file":entry,"columns":[dict(name=n,type=t,udt=u) for n,t,u in columns]})
                c.execute("SELECT sequencename,last_value FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename")
                manifest["sequences"]=[dict(name=n,last_value=v) for n,v in c.fetchall()]
                archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2))
                archive.writestr("README.txt","Consistent read-only data snapshot of public schema. Restore into a matching app schema via COPY FROM CSV, in dependency order; restore sequence values after loading. Not a schema/roles/auth backup. Keep private.")
            return str(path),"data_zip"
        except Exception:
            shutil.rmtree(folder,ignore_errors=True)
            raise
        finally:self.backup_lock.release()

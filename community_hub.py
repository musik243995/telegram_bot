"""Community features: durable support inbox, polls, releases, records and opt-in digests."""
import logging
import os
import re
import threading
import time

MAX_ID=2**63-1
HUB_READY=False
RELEASE_ID="community-v1"
RELEASE_TITLE="Новое обновление: сообщество и NFT"
RELEASE_TEXT=("Добавлены поддержка игроков, голосования, новости, ежедневные сводки и рекорды. "
              "В Web App появились новые темы, эффекты получения NFT и индекс редкости коллекционных предметов.")
SCHEMA="""
CREATE TABLE IF NOT EXISTS hub_news(
 id BIGSERIAL PRIMARY KEY, author BIGINT, release_key TEXT UNIQUE,
 title TEXT NOT NULL, body TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS hub_polls(
 id BIGSERIAL PRIMARY KEY, author BIGINT NOT NULL, question TEXT NOT NULL,
 choices TEXT[] NOT NULL, closed BOOLEAN NOT NULL DEFAULT FALSE,
 at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS hub_votes(
 poll_id BIGINT NOT NULL REFERENCES hub_polls(id), uid BIGINT NOT NULL,
 choice INTEGER NOT NULL CHECK(choice>=0), at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 PRIMARY KEY(poll_id,uid)
);
CREATE TABLE IF NOT EXISTS hub_tickets(
 id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, closed BOOLEAN NOT NULL DEFAULT FALSE,
 updated TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 assigned_admin BIGINT, assigned_at TIMESTAMPTZ, answered BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE UNIQUE INDEX IF NOT EXISTS hub_one_open_ticket ON hub_tickets(uid) WHERE NOT closed;
CREATE INDEX IF NOT EXISTS hub_ticket_queue ON hub_tickets(updated DESC) WHERE NOT closed;
CREATE TABLE IF NOT EXISTS hub_ticket_messages(
 id BIGSERIAL PRIMARY KEY, ticket_id BIGINT NOT NULL REFERENCES hub_tickets(id),
 sender BIGINT NOT NULL, is_admin BOOLEAN NOT NULL, body TEXT NOT NULL,
 at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS hub_ticket_thread ON hub_ticket_messages(ticket_id,id DESC);
CREATE TABLE IF NOT EXISTS hub_subscriptions(
 uid BIGINT PRIMARY KEY, news_on BOOLEAN NOT NULL DEFAULT FALSE,
 digest_on BOOLEAN NOT NULL DEFAULT FALSE, news_cursor BIGINT NOT NULL DEFAULT 0,
 digest_sent DATE
);
"""

# An unfinished reply reserves the conversation for ten minutes. A completed
# reply stays assigned until the player sends the next message or the ticket closes.
ACTIVE_ASSIGNEE = "CASE WHEN answered OR assigned_at>NOW()-INTERVAL '10 minutes' THEN assigned_admin END"


class TicketBusy(ValueError):
    def __init__(self,assignee,answered=False):
        self.assignee=assignee
        self.answered=bool(answered)
        super().__init__("На этот вопрос уже ответил другой администратор." if answered else "Другой администратор уже занялся этим вопросом.")


def check_ticket_owner(row,actor):
    if not row or row[1]:raise ValueError("Обращение закрыто или не найдено")
    if row[2] is not None and row[2]!=actor:raise TicketBusy(row[2],row[3])


def valid_id(value):
    if type(value) is not int and (not isinstance(value,str) or not value.isascii() or not value.isdigit() or len(value)>19):raise ValueError("Некорректный ID")
    v=int(value)
    if not 1<=v<=MAX_ID:raise ValueError("Некорректный ID")
    return v

def cleaned_text(value,limit,label="Текст"):
    if not isinstance(value,str):raise ValueError(label+" должен быть текстом")
    s=value.strip()
    if not s or len(s)>limit or "\x00" in s:raise ValueError(f"{label}: от 1 до {limit} символов")
    return s

def parse_poll(raw):
    parts=[p.strip() for p in raw.split("|")]
    if not 3<=len(parts)<=7:raise ValueError("Формат: вопрос | вариант 1 | вариант 2 (до 6 вариантов)")
    question=cleaned_text(parts[0],180,"Вопрос")
    choices=[cleaned_text(x,60,"Вариант") for x in parts[1:]]
    if len({x.casefold() for x in choices})!=len(choices):raise ValueError("Варианты должны отличаться")
    return question,choices

def parse_news(raw):
    parts=raw.split("|",1)
    if len(parts)!=2:raise ValueError("Формат: заголовок | текст новости")
    return cleaned_text(parts[0],100,"Заголовок"),cleaned_text(parts[1],1200,"Новость")

def money(n):
    return f"{int(n):,}".replace(","," ")

def poll_result(id_,question,choices,closed,at,counts,own):
    total=sum(counts)
    return dict(id=str(id_),question=question,options=[dict(label=x,votes=n,percent=round(100*n/total) if total else 0) for x,n in zip(choices,counts)],closed=bool(closed),at=at,total=total,own=own)

class CommunityHub:
    def __init__(self,get_db):
        self.get_db=get_db
        self.lock=threading.Lock()
        self.ready=False

    def initialize(self):
        global HUB_READY
        if self.ready:return
        with self.lock:
            if self.ready:return
            with self.get_db() as db:
                c=db.cursor();c.execute("SET LOCAL lock_timeout='3s'")
                c.execute("SELECT pg_advisory_xact_lock(648207115)")
                c.execute(SCHEMA)
                # Add assignment columns only on the first upgrade of an existing DB.
                c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='hub_tickets'")
                columns={row[0] for row in c.fetchall()}
                for column,decl in (("assigned_admin","BIGINT"),("assigned_at","TIMESTAMPTZ"),("answered","BOOLEAN NOT NULL DEFAULT FALSE")):
                    if column not in columns:
                        c.execute(f"ALTER TABLE hub_tickets ADD COLUMN IF NOT EXISTS {column} {decl}")
                db.commit()
            self.ready=True
            HUB_READY=True

    def registered(self,uid):
        with self.get_db() as db:
            c=db.cursor();c.execute("SELECT 1 FROM users WHERE user_id=%s",(uid,))
            return bool(c.fetchone())

    def news(self,limit=10):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor();c.execute("SELECT id,title,body,EXTRACT(EPOCH FROM at)::bigint FROM hub_news ORDER BY id DESC LIMIT %s",(limit,))
            return [dict(id=str(i),title=t,body=b,at=at) for i,t,b,at in c.fetchall()]

    def news_item(self,id_):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor();c.execute("SELECT id,title,body,EXTRACT(EPOCH FROM at)::bigint FROM hub_news WHERE id=%s",(valid_id(id_),))
            row=c.fetchone()
            return dict(id=str(row[0]),title=row[1],body=row[2],at=row[3]) if row else None

    def publish(self,author,title,body):
        self.initialize()
        title=cleaned_text(title,100,"Заголовок");body=cleaned_text(body,1200,"Новость")
        with self.get_db() as db:
            c=db.cursor();c.execute("INSERT INTO hub_news(author,title,body) VALUES(%s,%s,%s) RETURNING id",(author,title,body))
            id_=c.fetchone()[0];db.commit()
            return str(id_)

    def release(self):
        self.initialize()
        commit=os.getenv("RENDER_GIT_COMMIT","").strip()
        key="render:"+commit if re.fullmatch(r"[0-9a-fA-F]{7,64}",commit) else "notes:"+RELEASE_ID
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT pg_advisory_xact_lock(648207116)")
            c.execute("SELECT 1 FROM hub_news WHERE release_key=%s OR title=%s LIMIT 1",("notes:"+RELEASE_ID,RELEASE_TITLE))
            first=not bool(c.fetchone())
            title=RELEASE_TITLE if first else "Обновление бота"+(" · "+commit[:8] if commit else "")
            body=RELEASE_TEXT if first else "Установлена новая версия бота. Проверьте изменения в игре и Web App."
            c.execute("INSERT INTO hub_news(release_key,title,body) VALUES(%s,%s,%s) ON CONFLICT(release_key) DO NOTHING",(key,title,body))
            db.commit()

    def create_poll(self,author,raw):
        self.initialize()
        question,choices=parse_poll(raw)
        with self.get_db() as db:
            c=db.cursor();c.execute("INSERT INTO hub_polls(author,question,choices) VALUES(%s,%s,%s) RETURNING id",(author,question,choices))
            id_=c.fetchone()[0];db.commit();return str(id_)

    def close_poll(self,poll_id):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor();c.execute("UPDATE hub_polls SET closed=TRUE WHERE id=%s AND NOT closed RETURNING id",(valid_id(poll_id),))
            ok=bool(c.fetchone());db.commit();return ok

    def polls(self,uid,poll_id=None):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            if poll_id is None:
                c.execute("""SELECT id,question,choices,closed,EXTRACT(EPOCH FROM at)::bigint FROM hub_polls
                    ORDER BY closed ASC,id DESC LIMIT 10""")
            else:
                c.execute("SELECT id,question,choices,closed,EXTRACT(EPOCH FROM at)::bigint FROM hub_polls WHERE id=%s",(valid_id(poll_id),))
            rows=c.fetchall()
            if not rows:return []
            ids=[row[0] for row in rows]
            c.execute("SELECT poll_id,choice,COUNT(*) FROM hub_votes WHERE poll_id=ANY(%s) GROUP BY poll_id,choice",(ids,))
            counts={(pid,choice):n for pid,choice,n in c.fetchall()}
            c.execute("SELECT poll_id,choice FROM hub_votes WHERE uid=%s AND poll_id=ANY(%s)",(uid,ids))
            own=dict(c.fetchall())
        return [poll_result(pid,q,opts,closed,at,[counts.get((pid,i),0) for i in range(len(opts))],own.get(pid)) for pid,q,opts,closed,at in rows]

    def vote(self,uid,poll_id,choice):
        self.initialize();pid=valid_id(poll_id)
        if type(choice) is not int or choice<0:raise ValueError("Некорректный вариант")
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT 1 FROM users WHERE user_id=%s AND COALESCE(banned,0)=0",(uid,))
            if not c.fetchone():raise ValueError("Нет доступа")
            c.execute("SELECT choices,closed FROM hub_polls WHERE id=%s FOR UPDATE",(pid,))
            row=c.fetchone()
            if not row or row[1]:raise ValueError("Голосование закрыто или не найдено")
            if choice>=len(row[0]):raise ValueError("Некорректный вариант")
            c.execute("""INSERT INTO hub_votes(poll_id,uid,choice) VALUES(%s,%s,%s)
                ON CONFLICT(poll_id,uid) DO UPDATE SET choice=EXCLUDED.choice,at=NOW()""",(pid,uid,choice))
            db.commit()
        return self.polls(uid,pid)[0]

    def tickets(self,uid=None,page=0):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            if uid is None:
                c.execute("""SELECT t.id,t.uid,t.closed,EXTRACT(EPOCH FROM t.updated)::bigint,
                    COALESCE(u.custom_name,u.username,'Игрок'),
                    CASE WHEN t.answered OR t.assigned_at>NOW()-INTERVAL '10 minutes' THEN t.assigned_admin END,t.answered
                    FROM hub_tickets t LEFT JOIN users u ON u.user_id=t.uid
                    WHERE NOT t.closed ORDER BY t.updated DESC LIMIT 20 OFFSET %s""",(max(0,min(10000,int(page)))*20,))
                return [dict(id=str(i),uid=str(u),closed=cl,at=at,name=n,assignee=str(a) if a is not None else None,answered=bool(answered))
                        for i,u,cl,at,n,a,answered in c.fetchall()]
            c.execute("""SELECT t.id,t.uid,t.closed,EXTRACT(EPOCH FROM t.updated)::bigint,'' FROM hub_tickets t
                WHERE uid=%s ORDER BY t.closed ASC,t.updated DESC LIMIT 10""",(uid,))
            return [dict(id=str(i),uid=str(u),closed=cl,at=at,name=n) for i,u,cl,at,n in c.fetchall()]

    def ticket(self,uid,ticket_id,is_admin=False,page=0):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor();c.execute(f"SELECT id,uid,closed,{ACTIVE_ASSIGNEE},answered FROM hub_tickets WHERE id=%s",(valid_id(ticket_id),))
            row=c.fetchone()
            if not row or (not is_admin and row[1]!=uid):raise ValueError("Обращение не найдено")
            page=max(0,min(10000,int(page)))
            c.execute("""SELECT is_admin,body,EXTRACT(EPOCH FROM at)::bigint FROM hub_ticket_messages
                WHERE ticket_id=%s ORDER BY id DESC LIMIT 3 OFFSET %s""",(row[0],page*2))
            newest=c.fetchall()
            messages=[dict(admin=a,body=b,at=at) for a,b,at in reversed(newest[:2])]
            result=dict(id=str(row[0]),uid=str(row[1]),closed=row[2],messages=messages,page=page,older=len(newest)>2)
            if is_admin:result.update(assignee=str(row[3]) if row[3] is not None else None,answered=bool(row[4]))
            return result

    def user_message(self,uid,text):
        self.initialize();body=cleaned_text(text,700,"Сообщение")
        with self.get_db() as db:
            c=db.cursor();c.execute("SELECT user_id FROM users WHERE user_id=%s FOR UPDATE",(uid,))
            if not c.fetchone():raise ValueError("Сначала откройте /start")
            c.execute("""SELECT COUNT(*) FROM hub_ticket_messages m JOIN hub_tickets t ON t.id=m.ticket_id
                WHERE t.uid=%s AND NOT m.is_admin AND m.at>=NOW()-INTERVAL '1 minute'""",(uid,))
            if c.fetchone()[0]>=5:raise ValueError("Слишком много сообщений. Попробуйте через минуту.")
            c.execute("SELECT id FROM hub_tickets WHERE uid=%s AND NOT closed FOR UPDATE",(uid,))
            row=c.fetchone();new=row is None
            if new:
                c.execute("INSERT INTO hub_tickets(uid) VALUES(%s) RETURNING id",(uid,));row=c.fetchone()
            tid=row[0]
            c.execute("INSERT INTO hub_ticket_messages(ticket_id,sender,is_admin,body) VALUES(%s,%s,FALSE,%s)",(tid,uid,body))
            # A supplement during a draft remains with its current admin. Once
            # answered, the next player message starts a fresh assignment round.
            c.execute(f"""UPDATE hub_tickets SET updated=NOW(),
                assigned_admin=CASE WHEN answered THEN NULL ELSE assigned_admin END,
                assigned_at=CASE WHEN answered THEN NULL ELSE assigned_at END,answered=FALSE
                WHERE id=%s RETURNING {ACTIVE_ASSIGNEE}""",(tid,))
            assigned=c.fetchone()[0];db.commit()
        return dict(id=str(tid),new=new,assignee=str(assigned) if assigned is not None else None)

    def claim_ticket(self,actor,ticket_id):
        self.initialize();tid=valid_id(ticket_id)
        with self.get_db() as db:
            c=db.cursor();c.execute(f"SELECT uid,closed,{ACTIVE_ASSIGNEE},answered FROM hub_tickets WHERE id=%s FOR UPDATE",(tid,))
            row=c.fetchone();check_ticket_owner(row,actor)
            new=row[2] is None
            if not row[3]:
                c.execute("UPDATE hub_tickets SET assigned_admin=%s,assigned_at=NOW() WHERE id=%s",(actor,tid))
            db.commit()
        return dict(id=str(tid),claimed=new,answered=bool(row[3]))

    def release_ticket(self,actor,ticket_id):
        self.initialize();tid=valid_id(ticket_id)
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""UPDATE hub_tickets SET assigned_admin=NULL,assigned_at=NULL
                WHERE id=%s AND assigned_admin=%s AND NOT closed AND NOT answered RETURNING id""",(tid,actor))
            released=c.fetchone() is not None
            db.commit();return released

    def admin_reply(self,actor,ticket_id,text):
        self.initialize();tid=valid_id(ticket_id);body=cleaned_text(text,700,"Ответ")
        with self.get_db() as db:
            c=db.cursor();c.execute(f"SELECT uid,closed,{ACTIVE_ASSIGNEE},answered FROM hub_tickets WHERE id=%s FOR UPDATE",(tid,))
            row=c.fetchone();check_ticket_owner(row,actor)
            c.execute("INSERT INTO hub_ticket_messages(ticket_id,sender,is_admin,body) VALUES(%s,%s,TRUE,%s)",(tid,actor,body))
            c.execute("UPDATE hub_tickets SET updated=NOW(),assigned_admin=%s,assigned_at=NOW(),answered=TRUE WHERE id=%s",(actor,tid));db.commit()
        return dict(uid=row[0],id=str(tid),body=body,first_answer=not row[3])

    def close_ticket(self,actor,ticket_id):
        self.initialize();tid=valid_id(ticket_id)
        with self.get_db() as db:
            c=db.cursor();c.execute(f"SELECT uid,closed,{ACTIVE_ASSIGNEE},answered FROM hub_tickets WHERE id=%s FOR UPDATE",(tid,))
            row=c.fetchone()
            if not row or row[1]:return None
            check_ticket_owner(row,actor)
            c.execute("UPDATE hub_tickets SET closed=TRUE,updated=NOW() WHERE id=%s",(tid,))
            db.commit();return row[0]

    def subscriptions(self,uid):
        self.initialize()
        with self.get_db() as db:
            c=db.cursor();c.execute("SELECT news_on,digest_on FROM hub_subscriptions WHERE uid=%s",(uid,))
            row=c.fetchone() or (False,False)
        return dict(news=bool(row[0]),digest=bool(row[1]))

    def set_subscription(self,uid,key,enabled):
        self.initialize()
        if key not in ("news","digest") or type(enabled) is not bool:raise ValueError("Некорректная настройка")
        with self.get_db() as db:
            c=db.cursor()
            if key=="news":
                c.execute("""INSERT INTO hub_subscriptions(uid,news_on,news_cursor)
                  VALUES(%s,%s,(SELECT COALESCE(MAX(id),0) FROM hub_news))
                  ON CONFLICT(uid) DO UPDATE SET news_on=EXCLUDED.news_on,
                  news_cursor=CASE WHEN NOT hub_subscriptions.news_on AND EXCLUDED.news_on THEN EXCLUDED.news_cursor ELSE hub_subscriptions.news_cursor END""",(uid,enabled))
            else:
                c.execute("""INSERT INTO hub_subscriptions(uid,digest_on,digest_sent)
                  VALUES(%s,%s,(NOW() AT TIME ZONE 'UTC')::date)
                  ON CONFLICT(uid) DO UPDATE SET digest_on=EXCLUDED.digest_on,
                  digest_sent=CASE WHEN NOT hub_subscriptions.digest_on AND EXCLUDED.digest_on THEN EXCLUDED.digest_sent ELSE hub_subscriptions.digest_sent END""",(uid,enabled))
            db.commit()
        return self.subscriptions(uid)

    def deliveries(self):
        """Claims at most 30 deliveries of each kind per poll (at-most-once attempts)."""
        self.initialize()
        with self.get_db() as db:
            c=db.cursor()
            c.execute("""SELECT s.uid,n.id,n.title,n.body FROM hub_subscriptions s
                JOIN users u ON u.user_id=s.uid AND COALESCE(u.banned,0)=0
                JOIN LATERAL (SELECT id,title,body FROM hub_news WHERE id>s.news_cursor ORDER BY id LIMIT 1)n ON TRUE
                WHERE s.news_on ORDER BY s.uid LIMIT 30 FOR UPDATE OF s SKIP LOCKED""")
            news=c.fetchall()
            for uid,nid,_,_ in news:c.execute("UPDATE hub_subscriptions SET news_cursor=%s WHERE uid=%s",(nid,uid))
            c.execute("""SELECT s.uid FROM hub_subscriptions s JOIN users u ON u.user_id=s.uid AND COALESCE(u.banned,0)=0
                WHERE s.digest_on AND (s.digest_sent IS NULL OR s.digest_sent<(NOW() AT TIME ZONE 'UTC')::date)
                ORDER BY s.uid LIMIT 30 FOR UPDATE OF s SKIP LOCKED""")
            digest=[r[0] for r in c.fetchall()]
            for uid in digest:c.execute("UPDATE hub_subscriptions SET digest_sent=(NOW() AT TIME ZONE 'UTC')::date WHERE uid=%s",(uid,))
            db.commit()
        return news,digest

    def activity(self,uid,yesterday=False):
        # Calendar and transaction history use UTC. No invented historic data.
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT ((NOW() AT TIME ZONE 'UTC')::date-%s)::text",(1 if yesterday else 0,))
            day=c.fetchone()[0]
            c.execute("SELECT kind,n FROM fp_chat_events WHERE uid=%s AND day=%s::date",(uid,day))
            events=dict(c.fetchall())
            c.execute("SELECT COUNT(*) FROM fp_chat_calendar WHERE uid=%s AND day=%s::date",(uid,day))
            daily=c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM fp_market_sales WHERE (buyer_id=%s OR seller_id=%s) AND sold_at>=(%s::date::timestamp AT TIME ZONE 'UTC') AND sold_at<((%s::date+1)::timestamp AT TIME ZONE 'UTC')",(uid,uid,day,day))
            sales=c.fetchone()[0]
            c.execute("SELECT to_regclass('game_balance_ledger')")
            has_ledger=bool(c.fetchone()[0]);ops=0;net=coins=0
            if has_ledger:
                c.execute("""SELECT COUNT(*),COALESCE(SUM(balance_delta),0),COALESCE(SUM(coins_delta),0)
                 FROM game_balance_ledger WHERE uid=%s AND at>=(%s::date::timestamp AT TIME ZONE 'UTC')
                 AND at<((%s::date+1)::timestamp AT TIME ZONE 'UTC')""",(uid,day,day))
                ops,net,coins=c.fetchone()
        return dict(day=day,opened=events.get("open",0),rare=events.get("rare_drop",0),daily=bool(daily),
                    sales=sales,operations=ops,net=str(net),coins=str(coins),tracked=has_ledger)

    def global_activity(self):
        with self.get_db() as db:
            c=db.cursor()
            c.execute("SELECT (NOW() AT TIME ZONE 'UTC')::date::text")
            day=c.fetchone()[0]
            c.execute("""SELECT COUNT(DISTINCT uid),COALESCE(SUM(n) FILTER(WHERE kind='open'),0)
                FROM fp_chat_events WHERE day=%s::date""",(day,))
            event_users,opens=c.fetchone()
            c.execute("SELECT COUNT(*),COALESCE(SUM(price),0) FROM fp_market_sales WHERE sold_at>=(%s::date::timestamp AT TIME ZONE 'UTC')",(day,))
            sales,turnover=c.fetchone()
            c.execute("SELECT to_regclass('game_balance_ledger')")
            tracked=bool(c.fetchone()[0])
            ledger_users=ops=0;net=0
            if tracked:
                c.execute("SELECT COUNT(DISTINCT uid),COUNT(*),COALESCE(SUM(balance_delta),0) FROM game_balance_ledger WHERE at>=(%s::date::timestamp AT TIME ZONE 'UTC')",(day,))
                ledger_users,ops,net=c.fetchone()
        return dict(day=day,event_users=event_users,opens=int(opens),sales=sales,turnover=str(turnover),ledger_users=ledger_users,ops=ops,net=str(net),tracked=tracked)

    def records(self,uid):
        with self.get_db() as db:
            c=db.cursor();c.execute("SELECT COALESCE(cases_opened,0),COALESCE(balance,0) FROM users WHERE user_id=%s",(uid,))
            player=c.fetchone()
            if not player:raise ValueError("Сначала откройте /start")
            c.execute("SELECT COALESCE(SUM(n),0) FROM fp_chat_events WHERE uid=%s AND kind='open'",(uid,))
            opens=c.fetchone()[0]
            c.execute("SELECT COUNT(*),COUNT(DISTINCT slug),COALESCE(MAX(price),0) FROM fp_chat_items WHERE uid=%s AND NOT sold",(uid,))
            count,unique,best=c.fetchone()
            c.execute("SELECT COUNT(*),COALESCE(MAX(price),0) FROM fp_market_sales WHERE seller_id=%s",(uid,))
            sold,best_sale=c.fetchone()
            c.execute("SELECT to_regclass('game_balance_ledger'),to_regclass('game_transfer_log')")
            ledger,transfers=c.fetchone();largest=0;peak=player[1]
            if ledger:
                c.execute("SELECT COALESCE(MAX(balance_after),0) FROM game_balance_ledger WHERE uid=%s",(uid,));peak=max(peak,c.fetchone()[0])
            if transfers:
                c.execute("SELECT COALESCE(MAX(amount),0) FROM game_transfer_log WHERE sender=%s",(uid,));largest=c.fetchone()[0]
        return dict(cases=player[0],opened=int(opens),nft=count,unique=unique,best_nft=str(best),sold=sold,best_sale=str(best_sale),peak=str(peak),largest_transfer=str(largest),history_tracked=bool(ledger))

def news_notifications(c):
    if not HUB_READY:return []
    c.execute("SELECT id,title,body,EXTRACT(EPOCH FROM at)::bigint FROM hub_news ORDER BY id DESC LIMIT 3")
    return [dict(id=f"news:{i}",kind="news",title=t,body=b[:140],at=at) for i,t,b,at in c.fetchall()]

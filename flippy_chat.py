"""Shared Telegram and Web App collectible game features."""
import os
import tg_core as tg
import load_guard
import season
import winter_plus as wp
import tg_market
import logging
import flipe_identity as identity
import json
import random
import asyncio
import threading
import time
from html import escape as html_escape
from game_dashboard import reward_settings, daily_xp
import case_catalog as cc
import daily_case as dc
from community_hub import news_notifications
from cosmetic_style import (BACKGROUNDS, collectible_traits, decorate, trait_text, style_state, change_style, normalize_art, render_card)
from collectibles import (MAX_PRICE, FEE_PERCENT, PAGE_SIZE, ALBUM_XP,
                          parse_price, album_state, profile_title, collectible_mutate,
                          bulk_sale_quote, sell_bulk)
from aiogram.exceptions import TelegramAPIError
from pathlib import Path
from contextlib import contextmanager
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
class MarketFlow(StatesGroup):
    price=State()

class GiftFlow(StatesGroup):
    recipient=State()
    number=State()
    confirm=State()
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

CAT = json.loads(Path(__file__).with_name("flippy_catalog.json").read_text())
TIERS = [tier for tier in CAT if tier!=dc.TIER]
LABELS = dict(zip(TIERS, ["⚪ Обычный","🔵 Редкий","🟣 Эпический","🟡 Легендарный","🔴 Секретный","❄️ Зимний"]))
def record_progress(c,u,k,amount):
    c.execute("INSERT INTO fp_chat_events VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s,%s) ON CONFLICT(uid,day,kind) DO UPDATE SET n=fp_chat_events.n+EXCLUDED.n",(u,k,amount))

def install(get_db,admin_ids=(),can_play=lambda u: True):
    r = Router(name="flippy_chat")
    schema_ready = False
    schema_lock = threading.Lock()
    run_db = load_guard.db.run

    def initialize():
        nonlocal schema_ready
        if schema_ready:
            return
        with schema_lock:
            if schema_ready:
                return
            db = get_db()
            try:
                c = db.cursor()
                c.execute("SET LOCAL lock_timeout = '5s'")
                c.execute("SELECT to_regclass('tg_boot')")
                if c.fetchone()[0]:
                    c.execute("SELECT 1 FROM tg_boot WHERE version=31")
                    if c.fetchone():
                        schema_ready=True
                        return
                    c.execute("SELECT 1 FROM tg_boot WHERE version=2")
                    if c.fetchone():
                        c.execute(wp.SCHEMA)
                        c.execute("INSERT INTO tg_boot VALUES(31) ON CONFLICT DO NOTHING")
                        db.commit()
                        schema_ready=True
                        return
                c.execute(identity.SCHEMA)
                c.execute("""CREATE TABLE IF NOT EXISTS fp_chat_players(uid BIGINT PRIMARY KEY,xp INTEGER NOT NULL DEFAULT 0,premium BOOLEAN NOT NULL DEFAULT FALSE,last_day DATE);
                CREATE TABLE IF NOT EXISTS fp_chat_keys(uid BIGINT,tier TEXT,n INTEGER NOT NULL DEFAULT 0 CHECK(n>=0),PRIMARY KEY(uid,tier));
                CREATE TABLE IF NOT EXISTS fp_chat_serial(slug TEXT PRIMARY KEY,n BIGINT NOT NULL);
                CREATE TABLE IF NOT EXISTS fp_chat_items(id BIGSERIAL PRIMARY KEY,uid BIGINT,slug TEXT,name TEXT,serial BIGINT,price BIGINT,tier TEXT,sold BOOLEAN DEFAULT FALSE,UNIQUE(slug,serial));
                CREATE TABLE IF NOT EXISTS fp_chat_events(uid BIGINT,day DATE,kind TEXT,n BIGINT NOT NULL DEFAULT 0,PRIMARY KEY(uid,day,kind));
                CREATE TABLE IF NOT EXISTS fp_case_feed (
                    item_id BIGINT PRIMARY KEY, game_id BIGINT NOT NULL, slug TEXT NOT NULL,
                    tier TEXT NOT NULL, serial BIGINT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fp_chat_calendar(uid BIGINT,day DATE,PRIMARY KEY(uid,day));
                CREATE TABLE IF NOT EXISTS fp_chat_quests(uid BIGINT,day DATE,kind TEXT,PRIMARY KEY(uid,day,kind));
                CREATE TABLE IF NOT EXISTS fp_chat_claims(uid BIGINT,level INTEGER,premium BOOLEAN,PRIMARY KEY(uid,level,premium));
                CREATE TABLE IF NOT EXISTS fp_keydrops(id BIGSERIAL PRIMARY KEY,tier TEXT NOT NULL,total INTEGER NOT NULL,remaining INTEGER NOT NULL,chat_id BIGINT NOT NULL);
                CREATE TABLE IF NOT EXISTS fp_keydrop_claims(drop_id BIGINT REFERENCES fp_keydrops(id),uid BIGINT,PRIMARY KEY(drop_id,uid));
                CREATE TABLE IF NOT EXISTS fp_album_claims(uid BIGINT,tier TEXT,PRIMARY KEY(uid,tier));
                CREATE TABLE IF NOT EXISTS fp_profiles(uid BIGINT PRIMARY KEY,favorite_id BIGINT);
                CREATE TABLE IF NOT EXISTS fp_profile_style(uid BIGINT PRIMARY KEY,theme TEXT NOT NULL DEFAULT 'ice',frame TEXT NOT NULL DEFAULT 'classic',title TEXT NOT NULL DEFAULT 'auto');
                CREATE TABLE IF NOT EXISTS fp_market_sales(id BIGSERIAL PRIMARY KEY,item_id BIGINT NOT NULL,seller_id BIGINT NOT NULL,buyer_id BIGINT NOT NULL,price BIGINT NOT NULL,fee BIGINT NOT NULL,sold_at TIMESTAMPTZ NOT NULL DEFAULT NOW());""")
                c.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='fp_chat_items'")
                cols=dict(c.fetchall())
                if "background" not in cols:
                    c.execute("ALTER TABLE fp_chat_items ADD COLUMN IF NOT EXISTS background TEXT NOT NULL DEFAULT 'Ледяной синий'")
                if "market_price" not in cols:
                    c.execute("ALTER TABLE fp_chat_items ADD COLUMN IF NOT EXISTS market_price BIGINT CHECK(market_price>0)")
                if "listed_at" not in cols:
                    c.execute("ALTER TABLE fp_chat_items ADD COLUMN IF NOT EXISTS listed_at TIMESTAMPTZ")
                c.execute("SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='fp_chat_events' AND column_name='n'")
                if c.fetchone()[0] != "bigint":
                    c.execute("ALTER TABLE fp_chat_events ALTER COLUMN n TYPE BIGINT")
                c.execute("""CREATE INDEX IF NOT EXISTS fp_items_owner_active ON fp_chat_items(uid,id DESC) WHERE NOT sold;
                CREATE INDEX IF NOT EXISTS fp_items_market ON fp_chat_items(listed_at DESC,id DESC) WHERE NOT sold AND market_price IS NOT NULL;
                CREATE INDEX IF NOT EXISTS fp_items_market_tier ON fp_chat_items(tier,listed_at DESC,id DESC) WHERE NOT sold AND market_price IS NOT NULL;
                CREATE INDEX IF NOT EXISTS fp_market_sales_seller ON fp_market_sales(seller_id);
                CREATE INDEX IF NOT EXISTS fp_market_sales_buyer ON fp_market_sales(buyer_id);""")
                c.execute(cc.SCHEMA)
                c.execute(dc.SCHEMA)
                c.execute(tg.SCHEMA)
                c.execute("CREATE TABLE IF NOT EXISTS tg_boot(version int PRIMARY KEY);INSERT INTO tg_boot VALUES(2) ON CONFLICT DO NOTHING")
                c.execute(wp.SCHEMA)
                c.execute("INSERT INTO tg_boot VALUES(31) ON CONFLICT DO NOTHING")
                db.commit()
                schema_ready = True
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    @contextmanager
    def tx():
        initialize()
        db = get_db()
        try:
            c = db.cursor()
            yield c
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    def identity_number(uid):
        with tx() as c:
            return identity.current(c,uid)

    def case_definitions():
        with tx() as c:return cc.snapshot(c)[1]

    def case_labels():
        return cc.labels(case_definitions())

    def case_art(slug):
        from nft_art import preview_for
        image=preview_for(slug)
        if image is not None:return image
        with tx() as c:return cc.custom_preview(c,slug)

    def case_luck(actor, payload=None):
        with tx() as c:
            if payload is None:
                return cc.luck_state(c)
            if actor not in admin_ids:
                raise ValueError("Только для админов")
            return cc.set_luck(c, actor, payload)

    def case_admin_read():
        with tx() as c:return cc.admin_view(c)

    def case_admin_save(actor,payload):
        with tx() as c:
            old=cc.snapshot(c,True)[1]
            cc.admin_save(c,actor,payload)
            wp.log_case(c,actor,old,cc.snapshot(c)[1])
            return cc.admin_view(c)

    def kb(rows):
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in rows])
    def player(c,u,lock=True):
        if not lock:
            c.execute("SELECT xp,premium,last_day FROM fp_chat_players WHERE uid=%s",(u,))
            return c.fetchone() or (0,False,None)
        c.execute("INSERT INTO fp_chat_players(uid) VALUES(%s) ON CONFLICT DO NOTHING",(u,))
        c.execute("SELECT xp,premium,last_day FROM fp_chat_players WHERE uid=%s"+(" FOR UPDATE" if lock else ""),(u,))
        return c.fetchone()
    def key(c,u,t,n=1):
        if t==dc.TIER:raise ValueError("Бесплатный кейс не использует ключи")
        c.execute("INSERT INTO fp_chat_keys VALUES(%s,%s,%s) ON CONFLICT(uid,tier) DO UPDATE SET n=fp_chat_keys.n+EXCLUDED.n",(u,t,n))
    quests={"rare_drop":("Выбить редкий NFT или выше",1,150,False),"premium_rare_drop":("Выбить 2 редких NFT или выше",2,300,True),"bank":("Вложить в банк 10 млн",10000000,100,False),"transfer":("Перевести игрокам 5 млн",5000000,100,False),"premium_bank":("Вложить в банк 100 млн",100000000,250,True),"premium_transfer":("Перевести игрокам 50 млн",50000000,250,True),"daily":("Забрать ключ календаря",1,50,False),"open":("Открыть 1 кейс",1,100,False),"sell":("Продать 1 NFT",1,100,False),"premium_open":("Открыть 3 кейса",3,250,True),"premium_sell":("Продать 2 NFT",2,200,True)}
    quests={k:(name,goal,(bonus//2 if paid else {"bank":110,"transfer":60,"daily":100,"open":120,"sell":110,"rare_drop":80}[k]),paid) for k,(name,goal,bonus,paid) in quests.items()}
    weekly={"weekOpen":("За неделю открыть 30 кейсов",30,100,False),
            "weekMaster":("За неделю открыть 70 кейсов",70,150,False)}
    quests["practice"]=("Открыть 5 кейсов за день",5,160,False)
    quests.update(weekly)
    week_start="date_trunc('week', NOW() AT TIME ZONE 'UTC')::date"

    def event(c,u,k,drop=None):
        if k=="open":
            c.execute("""INSERT INTO fp_chat_events SELECT uid,(NOW() AT TIME ZONE 'UTC')::date,'after_open',1
                       FROM fp_chat_players WHERE uid=%s AND xp>=10000 ON CONFLICT(uid,day,kind)
                       DO UPDATE SET n=fp_chat_events.n+1""",(u,))
        if drop is not None:
            item_id,slug,tier,serial=drop
            c.execute("INSERT INTO fp_case_feed(item_id,game_id,slug,tier,serial) VALUES(%s,%s,%s,%s,%s)",
                      (item_id,identity.current(c,u),slug,tier,serial))
        c.execute("INSERT INTO fp_chat_events VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s,1) ON CONFLICT(uid,day,kind) DO UPDATE SET n=fp_chat_events.n+1",(u,k))
    milestones={5:150,15:250,25:350,35:450,45:550}
    def quest_state(c,u,xp):
        c.execute(f"""WITH params AS (SELECT %s::bigint AS owner,
                         (NOW() AT TIME ZONE 'UTC')::date AS today,{week_start} AS monday)
          SELECT kind, n, 'event' FROM fp_chat_events,params WHERE uid=owner AND day=today
          UNION ALL SELECT kind,0,'claim' FROM fp_chat_quests,params
             WHERE uid=owner AND day IN (today,DATE '1970-01-01')
          UNION ALL SELECT kind,0,'weekly' FROM fp_chat_quests,params WHERE uid=owner AND day=monday
          UNION ALL SELECT 'open',coalesce(sum(n),0),'total' FROM fp_chat_events,params
             WHERE uid=owner AND kind='open' AND day>=monday""",(u,))
        counts,claimed={},set()
        for k,n,group in c.fetchall():
            if group=="event":counts[k]=int(n)
            elif group=="total":counts.update({q:int(n) for q in weekly})
            elif group=="claim" or k in weekly:claimed.add(k)
        counts["practice"]=counts.get("open",0)
        counts["level"]=min(100,xp//100)
        return counts,claimed

    def eligible_quests(counts,claimed,premium):
        for k,(_,goal,bonus,paid) in quests.items():
            if k not in claimed and (premium or not paid) and counts.get(k.removeprefix("premium_"),0)>=goal:
                yield k,bonus
        for level,bonus in milestones.items():
            k=f"level_{level}"
            if counts["level"]>=level and k not in claimed:
                yield k,bonus

    def claim_xp(c,u,xp,premium,kind):
        # player() holds the player row lock for this transaction across both clients.
        counts,claimed=quest_state(c,u,xp)
        if kind in claimed:return "Награда уже получена"
        rows=[]
        params=[]
        rewards={}
        for k,bonus in eligible_quests(counts,claimed,premium):
            if kind not in ("all",k):continue
            period="DATE '1970-01-01'" if k.startswith("level_") else week_start if k in weekly else "(NOW() AT TIME ZONE 'UTC')::date"
            rows.append(f"(%s,{period},%s)")
            params.extend((u,k))
            rewards[k]=bonus
        if not rows:
            if kind=="all":return "Нет доступных наград XP"
            if kind.startswith("premium_") and not premium:return "🔒 Нужен премиум-пасс"
            return "Задание ещё не выполнено. Проверьте текущий прогресс."
        c.execute("INSERT INTO fp_chat_quests(uid,day,kind) VALUES "+",".join(rows)+
                  " ON CONFLICT DO NOTHING RETURNING kind",tuple(params))
        total=sum(rewards[k] for k, in c.fetchall())
        if not total:return "Награда уже получена"
        c.execute("UPDATE fp_chat_players SET xp=xp+%s WHERE uid=%s",(total,u))
        return f"🎉 Получено +{total} XP"

    def quest_menu_data(u):
        with tx() as c:
            xp,p,_=player(c,u,False)
            counts,claimed=quest_state(c,u,xp)
            return xp,p,counts,claimed

    async def quest_menu(m,u,notice="",edit=True):
        xp,p,counts,claimed=await run_db(quest_menu_data,u)
        lines=["📜 FLIPE • ЗАДАНИЯ",f"Уровень {counts['level']}/100 · {xp} XP",f"Ежедневные обновятся через {tg.reset_in()}"]
        if notice:lines.append("\n"+notice)
        rows=[]
        if xp>=10000:
            lines.append("❄️ После 100-го уровня • ежедневно")
            for code,(goal,amount) in wp.BONUS.items():
                n=counts.get("after_open",0)
                mark="✅" if code in claimed else "🎁" if n>=goal else "❄️"
                lines.append(f"{mark} Открыть кейсы • {min(n,goal)}/{goal} · {amount//10**6} млн ¢")
                if n>=goal and code not in claimed:rows.append([(f"Забрать {amount//10**6} млн",f"fp:bonus:{code}")])
        for k,(name,target,bonus,paid) in quests.items():
            if k=="weekOpen": lines.append("\nЕженедельные • сброс в понедельник UTC")
            n=counts.get(k.replace("premium_",""),0)
            status="🔒" if paid and not p else "✅" if k in claimed else "🎁" if n>=target else "👑" if paid else "❄️"
            lines.append(f"{status} {name} • {min(n,target)}/{target} • +{bonus} XP")
            if (p or not paid) and k not in claimed and n>=target: rows.append([(f"{name} · +{bonus} XP",f"fp:quest:{k}")])
        lines.append("\n🏆 Сезонные задания")
        for l,bonus in milestones.items():
            done=f"level_{l}" in claimed
            lines.append(f"{'✅' if done else '🎁' if xp>=l*100 else '🔒'} Достичь уровня {l} • +{bonus} XP")
            if not done and xp>=l*100: rows.append([(f"Уровень {l}: +{bonus} XP",f"fp:milestone:{l}")])
        total=sum(bonus for _,bonus in eligible_quests(counts,claimed,p))
        if total:rows.insert(0,[(f"🎁 Забрать все XP · +{total}","fp:quest:all")])
        rows.append([("🔄 Обновить","fp:quests"),("‹ К пассу","fp:current")])
        await market_replace(m,html_escape("\n".join(lines)),rows,edit)
    r.quest_menu=quest_menu

    async def take_xp(m,uid,kind,edit=True):
        result,_,_,_=await run_db(mutate,uid,["fp","quest",kind])
        print("button quest committed",flush=True)
        try:
            await quest_menu(m,uid,result,edit=edit)
        except Exception as exc:
            tg.report_button_error("quest_refresh",exc)
            await m.answer(result,reply_markup=kb([[("Обновить задания","fp:quests")]]))
    r.take_xp=take_xp
    photo_cache={}
    def photo_file(bot_id,key,value=None):
        with tx() as c:
            if value is None:
                c.execute("SELECT file_id FROM tg_files WHERE bot=%s AND key=%s",(bot_id,key))
                row=c.fetchone()
                return row[0] if row else None
            c.execute("INSERT INTO tg_files VALUES(%s,%s,%s) ON CONFLICT(bot,key) DO UPDATE SET file_id=excluded.file_id",(bot_id,key,value))

    art_cache={}
    art_locks={}
    async def gift_card(m,slug,caption,markup,traits=None):
        from aiogram.types import BufferedInputFile
        label=caption+(("\n"+trait_text(traits)) if traits else "")+"\n🖼 Игровой коллекционный предмет"
        cache_key=(slug,traits["code"] if traits else None)
        bid=m.bot.id
        from nft_art import ART_VERSION
        stored="v1:"+ART_VERSION+":"+json.dumps(cache_key)
        if cache_key not in photo_cache:
            try:
                file=await run_db(photo_file,bid,stored)
                if file:
                    if len(photo_cache)>=256:photo_cache.pop(next(iter(photo_cache)))
                    photo_cache[cache_key]=file
            except Exception:logging.warning("NFT cache read failed")
        if cache_key in photo_cache:
            try:
                return await m.answer_photo(photo_cache[cache_key],caption=label,reply_markup=markup)
            except TelegramAPIError:
                photo_cache.pop(cache_key,None)
        # Use the same offline artwork as the Web App, including legacy NFTs.
        async with art_locks.setdefault(slug,asyncio.Lock()):
            art=art_cache.get(slug)
            if not art:
                try:
                    data=await run_db(case_art,slug)
                    art=await asyncio.to_thread(normalize_art,data) if data else None
                except (OSError,ValueError):
                    art=None
                if art:art_cache[slug]=art
        if art:
            try:
                photo=await asyncio.to_thread(render_card,art,traits)
                sent=await m.answer_photo(BufferedInputFile(photo,filename=slug+".jpg"),caption=label,reply_markup=markup)
                if sent and sent.photo:
                    if len(photo_cache)>=256:photo_cache.pop(next(iter(photo_cache)))
                    photo_cache[cache_key]=sent.photo[-1].file_id
                    try:await run_db(photo_file,bid,stored,photo_cache[cache_key])
                    except Exception:logging.warning("NFT cache write failed")
                return sent
            except (TelegramAPIError,OSError,ValueError):
                pass
        return await m.answer(label+"\nИзображение временно недоступно.",reply_markup=markup)
    def money(n): return f"{n:,}".replace(","," ")
    cash=season.cash
    def key_count(l,paid):
        return (7 if paid else 3) if l==50 else (3 if paid else 1)
    def reward(l,p):
        if l==100 and p:return "🎁 Сюрприз"
        if l>=60 and not l%10:return season.special(l,p)
        return (LABELS[TIERS[l//10-1]]+" ×"+str(key_count(l,p))) if l%10==0 else money(cash(l,p))+" ¢"
    def pass_data(u):
        with tx() as c:
            xp,p,_=player(c,u,False)
            c.execute("SELECT level,premium FROM fp_chat_claims WHERE uid=%s",(u,))
            claimed=set(c.fetchall())
            c.execute("SELECT kind,n FROM fp_chat_events WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            counts=dict(c.fetchall())
            c.execute("SELECT extract(epoch FROM ends-now())::bigint,(SELECT label FROM fp_past ORDER BY started DESC LIMIT 1) FROM tg_season WHERE id=1")
            seconds,label=c.fetchone()
            left=int(seconds)
        counts["practice"]=counts.get("open",0)
        targets=[(counts.get(k.replace("premium_",""),0),goal) for k,(_,goal,_,paid) in quests.items() if k not in weekly and (p or not paid)]
        return xp,p,claimed,left,sum(n>=g for n,g in targets),len(targets),label

    async def show(m,u,page=None,edit=False,notice=""):
        xp,p,claimed,left,done,total,label=await run_db(pass_data,u)
        lv=min(100,xp//100)
        if page is None:page=max(0,(lv-1)//5)
        levels=list(range(page*5+1,page*5+6))
        rows=[[("🆓 Бесплатная дорожка","fp:info")]]
        for paid in (False,True):
            if paid: rows.append([("👑 Премиальная дорожка","fp:premium")])
            row=[]
            for l in levels:
                status="✅" if (l,paid) in claimed else "🔒" if l>lv or (paid and not p) else "🎁"
                value=("🔑×"+str(key_count(l,paid))) if l%10==0 else str(cash(l,paid)//1000000000)+"ккк"
                if l>=60 and not l%10:value=reward(l,paid).split()[0]
                row.append((f"{status}{str(l)+'·' if l%10==0 else ''}{value}",f"fp:claim:{l}:{int(paid)}"))
            rows.append(row)
        rows.append([("◀",f"fp:page:{max(0,page-1)}"),(f"{page+1}/20","fp:info"),("▶",f"fp:page:{min(19,page+1)}")])
        rows.append([("📜 Квесты","fp:quests"),("👑 Донат-пасс","fp:premium")])
        rows.append([("🔑 Кейсы","fp:cases"),("📅 Календарь","fp:calendar")])
        available=sum((l,b) not in claimed for l in range(1,lv+1) for b in (False,True) if not b or p)
        if available:rows.insert(0,[(f"🎁 Забрать всё · {available}","fp:takeall")])
        rows.append([("‹ Профиль","profile_open")])
        progress=100 if lv==100 else xp%100
        timer=f"{left//86400} дн. {tg.clock(left%86400)}" if left>0 else "срок завершён"
        msg=(f"<b>❄️ FLIPE PASS • {html_escape(label or 'ЗИМА')}</b>\n\n"+("👑 Премиум активирован" if p else "🔒 Бесплатная дорожка")+
            f"\n🏆 Уровень <b>{lv}/100</b> · Награды {levels[0]}–{levels[-1]}\n"+"▰"*(progress//10)+"▱"*(10-progress//10)+f" {progress}%"+
            (f"\n⚡ {progress}/100 XP · осталось {100-progress} XP" if lv<100 else "\n🏅 Максимальный уровень")+
            f"\n\n🎁 Доступно наград · {available}\n📜 Задания дня · {done}/{total}\n⏳ До конца сезона · {timer}")
        rows.insert(-1,[("🎟 Мои открытия","fp:tickets")])
        if levels[-1]>=60:
            l=levels[-1]
            msg+=f"\n\n{l} · 🆓 {reward(l,False)}\n👑 {reward(l,True)}"
        if notice:msg+="\n\n"+html_escape(notice)
        await market_replace(m,msg,rows,edit)
    @r.message(F.text.casefold().in_(["❄️ флипи-пасс","флипи-пасс","флипи пасс","пасс"]),F.chat.type=="private")
    async def pass_menu(m): await show(m,m.from_user.id)
    @r.message(F.text.casefold().in_(["📅 календарь","календарь"]),F.chat.type=="private")
    async def calendar(m):
        await calendar_view(m,m.from_user.id)
    def calendar_state(c,u,last):
        # The server's UTC date and real claims are authoritative in both clients.
        c.execute("SELECT COUNT(*),MAX(day),(NOW() AT TIME ZONE 'UTC')::date FROM fp_chat_calendar WHERE uid=%s",(u,))
        return calendar_values(last,*c.fetchone())

    def calendar_values(last,count,last_claim,today):
        collected=min(31,count)
        ready=collected<31 and (last is None or last<today) and (last_claim is None or last_claim<today)
        return dict(claimed=collected,total=31,ready=ready,next_day=collected+1 if collected<31 else None,
                    today=today.isoformat())

    def calendar_summary(u):
        with tx() as c:
            _,premium,last=player(c,u,False)
            cal=calendar_state(c,u,last)
            settings=reward_settings(c)
            cal["reward_xp"]=daily_xp(settings,premium)
            cal["event"]=settings["event_name"] if settings["event_active"] else ""
            return cal

    async def calendar_view(m,u,edit=False,notice=None):
        state=await run_db(calendar_summary,u)
        claimed=state["claimed"]
        available=state["next_day"] if state["ready"] else None
        rows=[]
        for start in range(1,32,5):
            rows.append([(f"{d}"+("✅" if d<=claimed else "🎁" if d==available else "🔒"),"fp:daily" if d==available else "fp:info") for d in range(start,min(start+5,32))])
        msg=f"❄️ ЗИМНИЙ КАЛЕНДАРЬ • 31 день\n\nПолучено: {claimed}/31\n🎁 Доступно • ✅ Получено • 🔒 Закрыто\nОдин случайный ключ в день (00:00 UTC)."
        msg+=f"\nНаграда: +{state['reward_xp']} XP"
        rows.append([("↻ Обновить","fp:calendar"),("‹ К пассу","fp:current")])
        if claimed==31:msg+="\n🏆 Все подарки получены."
        elif available:msg+=f"\n✨ Сегодня · день {available} · случайный ключ доступен!"
        else:msg+=f"\n✅ Сегодня · день {claimed}\nСледующий ключ · день {claimed+1} через {tg.reset_in()}"
        if state["event"]:msg+="\n🎉 Событие: "+state["event"]
        if notice: msg+="\n\n"+notice
        markup=kb(rows)
        if edit:
            try:
                await m.edit_text(msg,reply_markup=markup)
                return
            except TelegramAPIError as exc:
                if "message is not modified" in str(exc).lower(): return
        await m.answer(msg,reply_markup=markup)
    @r.message(F.text.casefold().in_(["🔑 кейсы","кейсы"]),F.chat.type=="private")
    async def cases(m):
        await case_menu(m,m.from_user.id)
    def case_menu_data(u):
        with tx() as c:
            cases=cc.snapshot(c)[1]
            c.execute("SELECT tier,n FROM fp_chat_keys WHERE uid=%s",(u,))
            counts=dict(c.fetchall())
            return cases,counts,dc.state(c,u)

    async def case_menu(m,u):
        definitions,counts,free=await run_db(case_menu_data,u)
        active=cc.active_catalog(definitions)
        rows=[[(f"🎁 Бесплатный • {free['remaining']}/{free['limit']}" if free["remaining"] else "🔒 Бесплатный • 0/10","fp:free_case")]]
        rows.extend([[(f"{definitions[t]['label']} • {counts.get(t,0)}",f"fp:open:{t}")] for t in active if t!=dc.TIER])
        if any(counts.get(t) for t in season.NAMES):rows.append([("🎟 Мои открытия","fp:tickets")])
        rows.append([("‹ Профиль","profile_open")])
        await m.answer("🔑 FLIPE • КЕЙСЫ",reply_markup=kb(rows))

    async def free_case_view(m,u,edit=False):
        definitions,_,quota=await run_db(case_menu_data,u)
        pool=definitions[dc.TIER]["items"]
        left=quota["remaining"]
        text=f"🎁 БЕСПЛАТНЫЙ КЕЙС\n\nСегодня доступно: {left}/{quota['limit']}\nНовый лимит в 00:00 UTC. Ключи не нужны.\n\n"
        total=sum(i["weight"] for i in pool)
        text+="\n".join(f"{i['name']} — {money(i['price'])} ¢ • {100*i['weight']/total:g}%" for i in pool)
        text+="\n\nЦены базовые. Редкие фоны и номера повышают цену обычных NFT до 20 млрд."
        rows=[[(f"🎁 Открыть бесплатно • {left}/10","fp:open:"+dc.TIER)]] if left else [[("🔒 До следующего дня","fp:info")]]
        rows.append([("← К кейсам","fp:cases")])
        await market_replace(m,html_escape(text),rows,edit)
    @r.message(Command("freecase"),F.chat.type=="private")
    @r.message(F.text.in_(["Бесплатный кейс","бесплатный кейс","🎁 Бесплатный кейс"]),F.chat.type=="private")
    async def free_case_command(m):
        await free_case_view(m,m.from_user.id)
    def inventory_page(u,page):
        with tx() as c:
            c.execute("""WITH counts AS (SELECT count(*) AS n FROM fp_chat_items WHERE uid=%s AND NOT sold)
                SELECT counts.n,a.* FROM counts LEFT JOIN LATERAL
                (SELECT id,name,serial,price,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold
                ORDER BY id DESC LIMIT %s OFFSET LEAST(%s,GREATEST(counts.n-1,0)/%s)*%s) a ON true ORDER BY a.id DESC""",
                (u,u,PAGE_SIZE,max(0,page),PAGE_SIZE,PAGE_SIZE))
            rows=c.fetchall()
            total=rows[0][0]
            return min(max(0,page),max(0,(total-1)//PAGE_SIZE)),total,[row[1:] for row in rows if row[1]!=None]

    async def inventory(m,u,page=0,edit=False):
        page,total,items=await run_db(inventory_page,u,page)
        rows=[[(f"{'🛒 ' if listing else ''}{n} #{serial} • {money(listing or price)}",f"fp:item:{i}")] for i,n,serial,price,listing in items]
        if total>PAGE_SIZE:rows.append([("◀",f"fp:inv:{max(0,page-1)}"),(f"{page+1}/{max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)}","fp:info"),("▶",f"fp:inv:{page+1}")])
        if total:rows.append([("💰 Продать всё","fp:sell_all")])
        rows.extend([[("🎁 Подарить NFT","fp:gift"),("🛒 Маркет","fp:market:all:0")],[("📚 Коллекции","fp:album")]])
        rows.append([("‹ Профиль","profile_open")])
        await market_replace(m,f"<b>🎒 FLIPE • ИНВЕНТАРЬ</b>\n\n{total} NFT · Выберите предмет." if items else "Инвентарь пока пуст.",rows,edit)
    def inventory_sale_quote(u):
        with tx() as c:
            c.execute("SELECT id,price,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold AND NOT locked",(u,))
            return bulk_sale_quote(u,c.fetchall())

    async def bulk_sale_view(m,u,edit=True):
        quote=await run_db(inventory_sale_quote,u)
        rows=[[("← Инвентарь","fp:inv")]]
        if not quote["count"]:
            await market_replace(m,"Нет NFT, доступных для продажи. Лоты на маркете останутся.",rows,edit=edit)
            return
        text=("⚠️ <b>Вы точно хотите продать все NFT?</b>\n\n"
              f"Количество: {quote['count']}\nНа баланс: {money(int(quote['total']))} ¢\n"
              "Защищённые NFT останутся. Проданные NFT вернуть нельзя.")
        if quote["listed"]:text+=f"\n\nНа маркете останется NFT: {quote['listed']}."
        rows=[[("✅ Да, продать всё","fp:sell_all_confirm:"+quote["token"])],
              [("❌ Отмена","fp:sell_all_cancel")]]
        await market_replace(m,text,rows,edit=edit)

    @r.message(F.text.casefold().in_(["продать все нфт","продать всё нфт","/sellnft"]),F.chat.type=="private")
    async def sale_command(m):
        await bulk_sale_view(m,m.from_user.id,edit=False)

    @r.message(F.text.casefold().in_(["🎒 инвентарь","инвентарь","мои нфт"]),F.chat.type=="private")
    async def inv(m): await inventory(m,m.from_user.id)
    def drop_text(label,total,left):
        return f"🎁 РАЗДАЧА КЛЮЧЕЙ!\n🔑 Тип: {label}\n📦 Осталось: {left} из {total}\n👤 Один ключ на игрока." + ("\n✅ Раздача завершена." if not left else "")
    @r.message(Command("keydrop"))
    async def keydrop(m):
        if not m.from_user or m.from_user.id not in admin_ids: return
        p=m.text.split()
        definitions={t:d for t,d in (await run_db(case_definitions)).items() if t!=dc.TIER}
        if len(p)!=3 or p[1].lower() not in definitions or not p[2].isascii() or not p[2].isdigit() or len(p[2])>5 or not 1<=int(p[2])<=10000:
            await m.answer("Формат: /keydrop legendary 100\nТипы: "+", ".join(definitions)); return
        t,total=p[1].lower(),int(p[2])
        if definitions[t]["end"] is not None and definitions[t]["end"]<=time.time():
            await m.answer("Коллекция завершена.");return
        def transaction():
            with tx() as c:
                c.execute("INSERT INTO fp_keydrops(tier,total,remaining,chat_id) VALUES(%s,%s,%s,%s) RETURNING id",(t,total,total,m.chat.id))
                d=c.fetchone()[0]
            return d
        d=await run_db(transaction)
        await m.answer(drop_text(definitions[t]["label"],total,total),reply_markup=kb([[("🔑 Забрать ключ",f"keydrop:{d}")]]))
    @r.callback_query(F.data.regexp(r"^keydrop:[0-9]{1,18}$"))
    async def keydrop_claim(q):
        if not q.message: return
        d=int(q.data.split(":")[1])
        u=q.from_user.id
        def transaction():
            label=total=left=None
            with tx() as c:
                c.execute("SELECT tier,total,remaining FROM fp_keydrops WHERE id=%s AND chat_id=%s FOR UPDATE",(d,q.message.chat.id))
                row=c.fetchone()
                status="Раздача не найдена."
                if row:
                    t,total,left=row
                    definition=cc.snapshot(c)[1].get(t)
                    label=definition["label"] if definition else t
                    c.execute("SELECT 1 FROM fp_keydrop_claims WHERE drop_id=%s AND uid=%s",(d,u))
                    if c.fetchone(): status="Вы уже получили ключ."
                    elif not left: status="Все ключи разобраны."
                    elif not definition or (definition["end"] is not None and definition["end"]<=time.time()): status="Коллекция завершена."
                    else:
                        c.execute("SELECT 1 FROM users WHERE user_id=%s",(u,))
                        if not c.fetchone(): status="Сначала зарегистрируйтесь через /start в личке бота."
                        else:
                            c.execute("INSERT INTO fp_keydrop_claims VALUES(%s,%s)",(d,u))
                            key(c,u,t)
                            c.execute("UPDATE fp_keydrops SET remaining=remaining-1 WHERE id=%s",(d,))
                            left-=1
                            status="✅ Получен ключ: "+label
            return status,row,label,total,left
        status,row,label,total,left=await run_db(transaction)
        await q.answer(status,show_alert=True)
        if row:
            try:
                await q.message.edit_text(drop_text(label,total,left),reply_markup=kb([[("🔑 Забрать ключ",f"keydrop:{d}")]]) if left else None)
            except TelegramAPIError:
                pass
    @r.message(Command("fpkeys"),F.chat.type=="private")
    async def admin_keys(m):
        if m.from_user.id not in admin_ids: return
        parts=m.text.split()
        definitions={t:d for t,d in (await run_db(case_definitions)).items() if t!=dc.TIER}
        if len(parts)!=4 or parts[2] not in definitions or not parts[3].isascii() or len(parts[3])>5 or not parts[3].isdigit() or not 1<=int(parts[3])<=10000:
            await m.answer("Формат: /fpkeys @username common 5\nТипы: "+", ".join(definitions)); return
        if definitions[parts[2]]["end"] is not None and definitions[parts[2]]["end"]<=time.time():
            await m.answer("Коллекция завершена.");return
        def issue():
            from flippy_pass_admin import resolve_player
            from control import record
            with tx() as c:
                uid,_=resolve_player(c,parts[1])
                key(c,uid,parts[2],int(parts[3]))
                record(c,m.from_user.id,uid,"key",int(parts[3]),parts[2])
                c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,'tg_keys',%s)",(m.from_user.id,f"ID {uid} · {parts[2]} ×{parts[3]}"))
                return uid
        try:uid=await run_db(issue)
        except ValueError as exc:return await m.answer(str(exc))
        await m.answer(f"✅ Ключи выданы · ID {uid} · {definitions[parts[2]]['label']} ×{parts[3]}")
    def premium_active(u):
        with tx() as c:
            c.execute("SELECT premium FROM fp_chat_players WHERE uid=%s",(u,))
            row=c.fetchone()
            return bool(row and row[0])
    @r.callback_query(F.data=="fp:gift",F.message.chat.type=="private")
    async def gift_start(q,state:FSMContext):
        await state.clear()
        await state.set_state(GiftFlow.recipient)
        await q.answer()
        await q.message.answer("Введите @username получателя. Для отмены напишите отмена.")
    @r.message(GiftFlow.recipient,F.chat.type=="private")
    async def gift_recipient(m,state:FSMContext):
        t=(m.text or "").strip()
        if t.casefold() in ("отмена","/cancel","/start","я","профиль"):
            await state.clear(); await m.answer("Передача отменена."); return
        def transaction():
            with tx() as c:
                c.execute("SELECT user_id,username FROM users WHERE LOWER(username)=LOWER(%s) AND COALESCE(banned,0)=0 LIMIT 2",(t.lstrip("@"),))
                targets=c.fetchall()
                row=targets[0] if len(targets)==1 else None
                c.execute("SELECT id,name,serial FROM fp_chat_items WHERE uid=%s AND NOT sold AND NOT locked AND market_price IS NULL ORDER BY id DESC",(m.from_user.id,))
                items=c.fetchall()
            return row,items
        row,items=await run_db(transaction)
        if not row or row[0]==m.from_user.id:
            await m.answer("Получатель не найден или это вы. Введите другой @username."); return
        if not items:
            await state.clear(); await m.answer("Инвентарь пуст."); return
        await state.update_data(target=row[0],target_name=row[1],ids=[x[0] for x in items])
        await state.set_state(GiftFlow.number)
        for start in range(0,len(items),50):
            await m.answer("\n".join(f"{j+1}. {n} #{serial}" for j,(_,n,serial) in enumerate(items[start:start+50],start)))
        await m.answer("Введите номер NFT из списка или отмена.")
    @r.message(GiftFlow.number,F.chat.type=="private")
    async def gift_number(m,state:FSMContext):
        t=(m.text or "").strip()
        if t.casefold() in ("отмена","/cancel","/start","я","профиль"):
            await state.clear(); await m.answer("Передача отменена."); return
        d=await state.get_data()
        if not t.isascii() or not t.isdigit() or len(t)>10 or not 1<=int(t)<=len(d["ids"]):
            await m.answer("Введите корректный номер NFT."); return
        i=d["ids"][int(t)-1]
        def prepare():
            with tx() as c:
                c.execute("SELECT name,serial FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold AND NOT locked AND market_price IS NULL",(i,m.from_user.id))
                row=c.fetchone()
                if not row:return None,None
                c.execute("UPDATE tg_intents SET used=true WHERE uid=%s AND kind='gift' AND NOT used",(m.from_user.id,))
                return row,tg.intent(c,m.from_user.id,"gift",dict(item=i,target=d["target"],target_name=d["target_name"]))
        row,token=await run_db(prepare)
        if not row:
            await state.clear(); await m.answer("NFT уже недоступен."); return
        await state.update_data(item=i,token=token)
        await state.set_state(GiftFlow.confirm)
        await m.answer(f"Вы точно хотите подарить {row[0]} #{row[1]} игроку @{d['target_name']}?",reply_markup=kb([[("Да",f"gift:yes:{token}"),("Отмена",f"gift:no:{token}")]]))
    def finish_gift(u,token,accept):
        with tx() as c:
            d=tg.take(c,u,"gift",token)
            if not d or not accept:return d,None
            c.execute("SELECT user_id FROM users WHERE user_id=%s AND COALESCE(banned,0)=0",(d["target"],))
            if not c.fetchone():return d,None
            c.execute("UPDATE fp_chat_items SET uid=%s WHERE id=%s AND uid=%s AND NOT sold AND NOT locked AND market_price IS NULL RETURNING name,serial,price,tier,background,slug",(d["target"],d["item"],u))
            row=c.fetchone()
            if row:c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=%s",(u,d["item"]))
            return d,row

    @r.message(GiftFlow.confirm,F.chat.type=="private")
    async def gift_wait(m,state:FSMContext):
        if (m.text or "").strip().casefold() in ("отмена","/cancel","/start","я","профиль"):
            await run_db(finish_gift,m.from_user.id,(await state.get_data())["token"],False)
            await state.clear(); await m.answer("Передача отменена.")
        else: await m.answer("Нажмите Да или Отмена под подтверждением.")
    @r.callback_query(F.data.startswith("gift:"),F.message.chat.type=="private")
    async def gift_finish(q,state:FSMContext):
        u=q.from_user.id
        accept=q.data.startswith("gift:yes:")
        d,row=await run_db(finish_gift,u,q.data.split(":")[-1],accept)
        if not d:return await q.answer("Подтверждение устарело")
        await state.clear()
        await q.answer()
        if not accept:return await q.message.edit_text("Передача отменена.")
        if not row:
            await q.message.edit_text("Передача не выполнена: NFT или получатель недоступен."); return
        await q.message.edit_text(f"NFT {row[0]} #{row[1]} подарен @{d['target_name']}.")
        class Recipient:
            bot=q.bot
            async def answer_photo(self,*args,**kwargs): return await q.bot.send_photo(d["target"],*args,**kwargs)
            async def answer(self,*args,**kwargs): return await q.bot.send_message(d["target"],*args,**kwargs)
        try:
            labels=await run_db(case_labels)
            await gift_card(Recipient(),row[5],f"🎁 Вам подарили NFT!\nОт: {q.from_user.full_name}\n{row[0]} #{row[1]}\n{labels.get(row[3],row[3])}\nФон: {row[4]}\nЦена: {money(row[2])} ¢\nЭтот NFT добавлен в ваш инвентарь.",None,collectible_traits(row[5],row[1],row[4]))
        except TelegramAPIError:
            await q.message.answer("NFT передан, но уведомление получателю не доставлено.")
    def profile_data(c,u,items,xp,definitions=None):
        definitions=cc.snapshot(c)[1] if definitions is None else definitions
        for item in items:decorate(item)
        c.execute("""SELECT p.favorite_id,s.theme,s.frame,s.title,coalesce(a.balance,0),
               coalesce(a.coins,0),a.custom_name,a.username,coalesce(a.ref_count,0),g.game_id,
               ARRAY(SELECT tier FROM fp_album_claims WHERE uid=u.uid)
            FROM (SELECT %s::bigint AS uid) u LEFT JOIN fp_profiles p ON p.uid=u.uid
            LEFT JOIN fp_profile_style s ON s.uid=u.uid LEFT JOIN users a ON a.user_id=u.uid
            LEFT JOIN fp_identity g ON g.uid=u.uid""",(u,))
        data=c.fetchone()
        row=data[:4]
        balance,coins,custom,username,refs,gid,tiers=data[4:]
        claimed=set(tiers)
        album=album_state(cc.album_catalog(definitions,(i["tier"] for i in items),claimed),items,claimed,cc.xp_for(definitions))
        for a in album:
            d=definitions[a["tier"]]
            a.update(label=d["label"],end=d["end"],active=cc.is_open(d))
        favorite=next((i for i in items if row and i["id"]==row[0]),None)
        complete=sum(a["claimed"] for a in album)
        style=style_state(row[1:] if row and row[1] else None,complete,profile_title(album),xp>=10000)
        profile=dict(game_id=gid if gid is not None else identity.current(c,u),telegram_id=u,title=style["display_title"],style=style,favorite=favorite,
                     nft_count=len(items),nft_value=sum(i["price"] for i in items),
                     unique_count=sum(a["owned"] for a in album),catalog_count=sum(a["total"] for a in album),
                     collections_claimed=complete,collections_total=len(album),balance=balance,coins=coins,
                     display_name=custom or username,referrals=refs)
        return profile,album

    def profile_summary(u):
        with tx() as c:
            xp,_,_=player(c,u,False)
            c.execute("SELECT id,slug,name,serial,price,tier,background,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold",(u,))
            items=[dict(zip(("id","slug","name","serial","price","tier","background","market_price"),row)) for row in c.fetchall()]
            return profile_data(c,u,items,xp)

    def public_profile_summary(u):
        # Read-only public projection. Never creates another player's pass row
        # or selects their financial fields, private inventory, or activity.
        with tx() as c:
            c.execute("""SELECT u.custom_name,u.username,s.theme,s.frame,s.title,
                EXISTS(SELECT 1 FROM fp_chat_players WHERE uid=u.user_id AND xp>=10000)
                FROM users u LEFT JOIN fp_profile_style s ON s.uid=u.user_id
                WHERE u.user_id=%s AND COALESCE(u.banned,0)=0""",(u,))
            row=c.fetchone()
            if not row:return None
            c.execute("SELECT COUNT(*),COUNT(DISTINCT slug),COALESCE(SUM(price),0) FROM fp_chat_items WHERE uid=%s AND NOT sold",(u,))
            count,unique,value=c.fetchone()
            c.execute("SELECT tier FROM fp_album_claims WHERE uid=%s",(u,))
            claimed=[x[0] for x in c.fetchall()]
            definitions=cc.snapshot(c)[1]
            c.execute("SELECT DISTINCT tier FROM fp_chat_items WHERE uid=%s AND NOT sold",(u,))
            collection_catalog=cc.album_catalog(definitions,(x[0] for x in c.fetchall()),claimed)
            st=style_state(row[2:5] if row[2] else None,len(claimed),profile_title([{"claimed":True} for _ in claimed]),row[5])
            c.execute("""SELECT i.slug,i.name,i.serial,i.tier,i.background FROM fp_profiles p
                JOIN fp_chat_items i ON i.id=p.favorite_id AND i.uid=p.uid
                WHERE p.uid=%s AND NOT i.sold""",(u,))
            favorite=c.fetchone()
            favorite=decorate(dict(zip(("slug","name","serial","tier","background"),favorite))) if favorite else None
            return dict(id=str(u),display_name=row[0] or row[1] or "Игрок",
                title=st["display_title"],style={k:st[k] for k in ("theme","frame","theme_icon","display_title")},
                nft_count=count,unique_count=unique,catalog_count=sum(len(group) for group in collection_catalog.values()),nft_value=str(value),favorite=favorite)

    def market_page(u,tier="all",page=0):
        if tier=="categories":
            with tx() as c:
                c.execute("""SELECT i.tier,COUNT(*),COUNT(*) FILTER (WHERE i.uid=%s)
                             FROM fp_chat_items i JOIN users s ON s.user_id=i.uid
                             WHERE NOT i.sold AND i.market_price IS NOT NULL AND COALESCE(s.banned,0)=0
                             GROUP BY i.tier""",(u,))
                records=c.fetchall()
            return dict(tier="categories",counts={t:n for t,n,_ in records},
                        mine=sum(n for _,_,n in records),total=sum(n for _,n,_ in records),fee=FEE_PERCENT)
        with tx() as c:
            definitions=cc.snapshot(c)[1]
            if tier not in ("all","mine",*definitions):tier="all"
            where="NOT i.sold AND i.market_price IS NOT NULL AND COALESCE(s.banned,0)=0"
            params=[]
            if tier=="mine":
                where+=" AND i.uid=%s"; params.append(u)
            elif tier in definitions:
                where+=" AND i.tier=%s"; params.append(tier)
            join=" FROM fp_chat_items i JOIN users s ON s.user_id=i.uid WHERE "+where
            c.execute("SELECT COUNT(*)"+join,params)
            total=c.fetchone()[0]
            page=max(0,min(page,max(0,(total-1)//PAGE_SIZE)))
            c.execute("SELECT i.id,i.slug,i.name,i.serial,i.price,i.tier,i.background,i.market_price,i.uid,s.username"+join+
                      " ORDER BY i.listed_at DESC NULLS LAST,i.id DESC LIMIT %s OFFSET %s",(*params,PAGE_SIZE,page*PAGE_SIZE))
            items=[dict(zip(("id","slug","name","serial","price","tier","background","market_price","seller_id","seller"),row)) for row in c.fetchall()]
        for item in items:
            item["mine"]=item.pop("seller_id")==u
            item["seller"]=item["seller"] or "Игрок"
            decorate(item)
        return dict(items=items,tier=tier,page=page,pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE),total=total,fee=FEE_PERCENT)

    async def remove_market_message(m):
        try:
            await m.delete()
        except TelegramAPIError:
            pass

    async def market_replace(m,text,rows,edit=False):
        markup=kb(rows)
        if edit and getattr(m,"text",None):
            try:
                await m.edit_text(text,reply_markup=markup,parse_mode="HTML")
                return
            except TelegramAPIError as exc:
                if "message is not modified" in str(exc).lower():
                    return
        sent=await m.answer(text,reply_markup=markup,parse_mode="HTML")
        # A photo card cannot be edited into text. Replace it, rather than
        # leaving old navigation screens scattered through the conversation.
        if edit and sent:
            await remove_market_message(m)

    market_view=tg_market.install(r,tx,run_db,market_replace,gift_card)

    async def album_view(m,u,tier=None,edit=False,notice=None):
        profile,album=await run_db(profile_summary,u)
        if any(a["tier"]==tier for a in album):
            a=next(a for a in album if a["tier"]==tier)
            filled=10*a["owned"]//max(1,a["total"])
            text=f"📚 {a['label']}\nСобрано {a['owned']}/{a['total']}\n"+"▰"*filled+"▱"*(10-filled)+"\n\n"+"\n".join(("✅ " if i["owned"] else "◻️ ")+i["name"]+(" (зачтён старый NFT)" if i["legacy_credit"] else "") for i in a["items"])
            if a["end"] is not None: text+="\n"+("🎟 Временная коллекция" if a["active"] else "🏁 Выпуск завершён")
            text+=f"\n\nНаграда: +{a['xp']} XP"+(" • получена" if a["claimed"] else "")
            rows=[]
            if a["owned"]==a["total"] and not a["claimed"]: rows.append([("🎁 Забрать XP",f"fp:album_claim:{tier}")])
            rows.append([("◀ Все коллекции","fp:album"),("🛒 Маркет",f"fp:market:{tier}:0")])
        else:
            text=f"📚 FLIPE • КОЛЛЕКЦИИ\nУникальные NFT: {profile['unique_count']}/{profile['catalog_count']}\nСоберите все предметы одного типа. Награда за каждую коллекцию выдаётся один раз, предметы сохраняются.\n"
            rows=[[(f"{'🏆 ' if a['claimed'] else ''}{a['label']} • {a['owned']}/{a['total']}",f"fp:album:{a['tier']}")] for a in album]
            rows.append([("🛒 NFT-маркет","fp:market:all:0"),("🎒 Инвентарь","fp:inv")])
            rows.append([("‹ Профиль","profile_open")])
        await market_replace(m,html_escape(text+("\n\n"+notice if notice else "")),rows,edit)

    @r.message(F.text.casefold().in_(["🛒 nft-маркет","nft-маркет","нфт маркет"]),F.chat.type=="private")
    async def market_menu(m): await market_view(m,m.from_user.id)

    @r.message(F.text.casefold().in_(["📚 коллекции","коллекции","альбом"]),F.chat.type=="private")
    async def album_menu(m): await album_view(m,m.from_user.id)

    @r.callback_query(F.data.startswith("fp:album"),F.message.chat.type=="private")
    async def album_callback(q):
        # The claim route is also handled here to refresh the correct album.
        a=q.data.split(":")
        await q.answer()
        result=None
        if a[1]=="album_claim":
            result,_,_,_=await run_db(mutate,q.from_user.id,a)
        await album_view(q.message,q.from_user.id,a[2] if len(a)>2 else None,True,result)

    @r.callback_query(F.data.startswith("fp:list_start:"),F.message.chat.type=="private")
    async def list_start(q,state:FSMContext):
        i=int(q.data.split(":")[2]); u=q.from_user.id
        def available():
            with tx() as c:
                c.execute("SELECT 1 FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold AND NOT locked AND market_price IS NULL",(i,u))
                return c.fetchone() is not None
        ok=await run_db(available)
        await q.answer()
        if not ok:
            await q.message.answer("NFT недоступен или уже выставлен."); return
        await state.clear()
        await state.set_state(MarketFlow.price)
        await state.update_data(item=i)
        await q.message.answer("Введите цену в ¢, например 1ккк или 1500000000. Комиссия при продаже 5%. Для отмены напишите отмена.")

    @r.message(MarketFlow.price,F.chat.type=="private")
    async def list_price(m,state:FSMContext):
        value=(m.text or "").strip()
        if value.casefold() in ("отмена","/cancel","/start"):
            await state.clear(); await m.answer("Выставление отменено."); return
        price=parse_price(value)
        if price is None:
            await m.answer("Введите целую положительную цену или «отмена»."); return
        data=await state.get_data()
        await state.clear()
        result,_,_,_=await run_db(mutate,m.from_user.id,["fp","list",str(data["item"]),str(price)])
        await m.answer(result,reply_markup=kb([[("🛒 Мои лоты","fp:market:mine:0"),("🎒 Инвентарь","fp:inv")]]))

    def registered(u):
        with tx() as c:
            c.execute("SELECT COALESCE(banned,0) FROM users WHERE user_id=%s",(u,))
            row=c.fetchone()
            return row is not None and not row[0]

    async def guard(handler,event,data):
        u=event.from_user.id if event.from_user else None
        if u is not None and can_play(u) and (u in admin_ids or await run_db(registered,u)):
            return await handler(event,data)
        msg="Сейчас недоступно. Проверьте доступ или откройте /start в личке бота."
        if hasattr(event,"data"): await event.answer(msg,show_alert=True)
        else: await event.answer(msg)

    r.message.middleware(guard)
    r.callback_query.middleware(guard)

    async def style_menu(m,u,kind=None,notice=None):
        from tg_profile import profile
        st=(await run_db(profile,get_db,u,"Игрок"))["style"]
        labels={"theme":"Оформление","frame":"Рамка","title":"Титул"}
        if kind in labels:
            text=f"<b>{labels[kind]}</b>\n\nВыберите вариант."
            rows=[]
            for o in st["options"][kind]:
                mark="✅" if st[kind]==o["id"] else o.get("icon","") or "◈" if o["unlocked"] else "🔒"
                desc=f"{mark} {o['label']}"
                if not o["unlocked"]:desc+=f" · {o['required']} коллекц."
                rows.append([(desc,f"fp:style:{kind}:{o['id']}" if o["unlocked"] else "fp:info")])
            rows.append([("← К оформлению","fp:style")])
        else:
            text=(f"<b>{st['theme_icon']} ОФОРМЛЕНИЕ ПРОФИЛЯ</b>\n\n"
                  f"🎨 Тема: {st['theme_name']}\n🖼 Рамка: {st['frame_name']}\n"
                  f"🏅 Титул: {st['display_title'] or 'Не выбран'}\n\nНа 100-м уровне доступны титул «Чемпион зимы» и рамка «Полярная корона».")
            rows=[[("🎨 Тема","fp:style:theme"),("🖼 Рамка","fp:style:frame")],
                  [("🏅 Титулы","fp:style:title")],[("← Профиль","profile_open")]]
        if notice:text+="\n\n"+html_escape(notice)
        await market_replace(m,text,rows,edit=True)

    @r.callback_query(F.data.regexp(r"^fp:style(?::(?:theme|frame|title)(?::[a-z_]+)?)?$"),F.message.chat.type=="private")
    async def profile_style_callback(q):
        a=q.data.split(":"); u=q.from_user.id
        await q.answer()
        kind=a[2] if len(a)>2 else None
        notice=None
        if len(a)==4:
            notice,_,_,_=await run_db(mutate,u,a)
        await style_menu(q.message,u,kind,notice)

    @r.callback_query(F.data.startswith("fp:"),F.message.chat.type=="private")
    async def action(q):
        u=q.from_user.id
        a=q.data.split(":")
        op=a[1]
        await q.answer()
        if op in ("protect","bonus"):
            try:
                data={"op":"bonus","kind":a[2]} if op=="bonus" else {"op":"protect","id":int(a[2]),"locked":a[3]=="1"}
                note,_=await run_db(plus,u,data,False)
            except (ValueError,IndexError) as exc:note=str(exc)
            if op=="bonus":return await quest_menu(q.message,u,note)
            return await q.message.answer(note,reply_markup=kb([[("К предмету",f"fp:item:{a[2]}"),("Инвентарь","fp:inv")]]))
        if op=="tickets":
            def read():
                with tx() as c:
                    c.execute("SELECT tier,n FROM fp_chat_keys WHERE uid=%s AND n>0",(u,))
                    return [[(f"{season.NAMES[t]} · открыть 1 из {n}",f"fp:redeem:{t}:{n}")] for t,n in c.fetchall() if t in season.NAMES]
            buttons=await run_db(read)
            await market_replace(q.message,"🎟 Открытия за уровни 60, 70, 80"+("" if buttons else "\nПока нет доступных открытий."),buttons+[[("‹ Пасс","fp:current")]],True)
            return
        if op=="current":return await show(q.message,u,edit=True)
        if op=="page":
            await show(q.message,u,max(0,min(19,int(a[2]))),edit=True); return
        if op=="admin_keys":
            if u in admin_ids: await q.message.answer("🔑 Выдача ключей\n/fpkeys @username common 5\nТипы: "+", ".join(t for t in (await run_db(case_labels)) if t!=dc.TIER))
            return
        if op=="info": return
        if op=="cases":
            await case_menu(q.message,u)
            await remove_market_message(q.message)
            return
        if op=="free_case":
            await free_case_view(q.message,u,True); return
        if op=="calendar":
            await calendar_view(q.message,u,edit=True); return
        if op=="premium":
            if await run_db(premium_active,u):
                await q.message.answer("👑 Ваш Флипи-пасс уже активен! Премиальные награды открываются с достижением нужного уровня.");return
            contact=os.getenv("FLIPPY_OWNER_USERNAME","")
            await q.message.answer("👑 Для покупки донат-пасса напишите @shaptes в личные сообщения.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💬 Купить донат-пасс",url="https://t.me/shaptes")]])); return
        if op=="inv":
            await inventory(q.message,u,int(a[2]) if len(a)>2 else 0,True); return
        if op=="sell_all":
            await bulk_sale_view(q.message,u); return
        if op=="sell_all_cancel":
            await market_replace(q.message,"Продажа отменена. Все NFT сохранены.",[[("🎒 Инвентарь","fp:inv")]],edit=True)
            return
        if op=="sell_all_confirm":
            result,_,_,_=await run_db(mutate,u,["fp","sell_all",a[2] if len(a)==3 else ""])
            await market_replace(q.message,result,[[("🎒 Инвентарь","fp:inv")]],edit=True)
            return
        if op in ("quest","milestone") and len(a)==3:
            return await take_xp(q.message,u,"level_"+a[2] if op=="milestone" else a[2])
        if op=="quests":
            await quest_menu(q.message,u); return
        result=""
        markup=None
        winner=None
        photo_slug=None
        result,markup,winner,photo_slug=await run_db(mutate,u,a,"open:"+str(q.message.message_id) if op=="open" else None)
        if op in ("claim","takeall","redeem"):
            for item in photo_slug or []:
                await gift_card(q.message,item["slug"],season.desc(item),kb([[("🎒 Инвентарь","fp:inv")]]),collectible_traits(item["slug"],item["serial"],item["background"]))
            if op=="redeem":
                return await market_replace(q.message,result,[[("🎟 Мои открытия","fp:tickets"),("‹ Пасс","fp:current")]],True)
            return await show(q.message,u,(int(a[2])-1)//5 if op=="claim" else None,True,result)
        if winner:
            try:await q.message.edit_reply_markup(reply_markup=kb([[("‹ К кейсам","fp:cases")]]))
            except TelegramAPIError:pass
        if op=="daily":
            await calendar_view(q.message,u,edit=True,notice=result)
            return
        if (op=="buy" and len(a)==6) or (op=="unlist" and len(a)==5):
            origin,page=a[-2:]
            if origin in ("mine",*(await run_db(case_labels))) and page.isdigit():
                await market_view(q.message,u,origin,int(page),edit=True,notice=result)
                return
        if winner:
            t,name,_=winner
            try:
                definitions=await run_db(case_definitions)
                pool=definitions.get(t,{}).get("items") or [{"name":name}]
                spin=await q.message.answer("❄️ Открываем кейс…")
                for j,delay in enumerate([0.8,1.0,1.2,1.5]):
                    await asyncio.sleep(delay)
                    names=[random.choice(pool)["name"] for _ in range(3)]
                    if j==3: names[1]=name
                    await spin.edit_text(f"❄️ ЗИМНЯЯ РУЛЕТКА • {j+1}/4\n╭──────────────╮\n   {names[0]}\n▶ {names[1]} ◀\n   {names[2]}\n╰──────────────╯")
                await asyncio.sleep(0.7)
                await spin.edit_text("🎉 Рулетка завершена!\n▶ "+name+" ◀")
            except TelegramAPIError:
                pass
        if photo_slug:
            slug,serial,bg=photo_slug
            await gift_card(q.message,slug,("🎉 ВЫИГРЫШ!\n\n" if winner else "")+result,markup,collectible_traits(slug,serial,bg))
        elif result: await q.message.answer(result,reply_markup=markup)
    r.cash_costs=season.COSTS

    def mutate(u,a,ref=None):
        import season
        op=a[1]
        result=""
        markup=None
        winner=None
        photo_slug=None
        with tx() as c:
            xp,p,last=player(c,u,op!="item")
            if op in ("claim","takeall"):
                result,photo_slug=season.claim(c,u,xp,p,a,key,TIERS,key_count,reward)
            elif op=="redeem":
                result,photo_slug=season.redeem(c,u,a[2],int(a[3]),event)
            elif op=="roll_id":
                result=identity.roll(c,u,a[2],int(a[3]))
            elif op=="style":
                result=change_style(c,u,a[2],a[3])
            elif op in ("list","unlist","buy","album_claim","favorite"):
                if op=="album_claim":
                    definitions=cc.snapshot(c)[1]
                    catalog={t:d["items"] for t,d in definitions.items() if d["start"] is None or time.time()>=d["start"]}
                    result=collectible_mutate(c,u,op,a,catalog,cc.xp_for(definitions))
                else:result=collectible_mutate(c,u,op,a,CAT)
            elif op=="sell_all":
                result,count=sell_bulk(c,u,a[2] if len(a)==3 else "")
                if count:record_progress(c,u,"sell",count)
                markup=kb([[("🎒 Инвентарь","fp:inv")]])
            elif op=="daily":
                cal=calendar_state(c,u,last)
                if cal["claimed"]>=31: return "Все 31 награда получены",None,None,None
                if not cal["ready"]: return "Сегодня награда уже получена (UTC).",None,None,None
                settings=reward_settings(c)
                gained=daily_xp(settings,p)
                c.execute("UPDATE fp_chat_players SET last_day=(NOW() AT TIME ZONE 'UTC')::date,xp=xp+%s WHERE uid=%s AND (last_day IS NULL OR last_day<(NOW() AT TIME ZONE 'UTC')::date) RETURNING uid",(gained,u))
                if c.fetchone():
                    t=random.choices(TIERS,weights=[59,25,10,4.5,.5,1])[0]
                    key(c,u,t)
                    c.execute("INSERT INTO fp_chat_calendar VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date) ON CONFLICT DO NOTHING",(u,))
                    event(c,u,"daily")
                    result=("❄️ РЕДКИЙ ПОДАРОК • Зимний ключ!" if t=="winter" else "🎁 "+LABELS[t]+" ключ!")+f" +{gained} XP." 
                else: result="Сегодня награда уже получена (UTC)."
            elif op in ("quest","milestone") and len(a)==3:
                kind="level_"+a[2] if op=="milestone" else a[2]
                result=claim_xp(c,u,xp,p,kind)
            elif op=="open" and len(a)==5 and a[3]=="cash" and a[2] in season.COSTS:
                # Only the authenticated Web App can request a balance opening.
                if ref is not None:
                    return "Откройте этот кейс в Web App.",None,None,None
                t=a[2]
                cost=season.COSTS[t]
                c.execute("SELECT 1 FROM fp_chat_keys WHERE uid=%s AND tier=%s AND n>0",(u,t))
                if c.fetchone():
                    return "Сначала используйте бесплатное открытие из пасса.",None,None,None
                c.execute("SELECT 1 FROM tg_once WHERE uid=%s AND ref LIKE 'webcase:%%' AND at>clock_timestamp()-interval '1 second'",(u,))
                if c.fetchone() or not tg.once(c,u,"webcase:"+a[4]):
                    return "Повторное нажатие. Баланс не списан.",None,None,None
                c.execute("UPDATE users SET balance=balance-%s WHERE user_id=%s AND COALESCE(banned,0)=0 AND balance>=%s RETURNING balance",(cost,u,cost))
                if not c.fetchone():
                    return "Недостаточно средств для открытия кейса.",None,None,None
                pool=cc.boosted(season.PAID_CASES[t],cc.luck_state(c)["x"])
                item=random.choices(pool,weights=[i["weight"] for i in pool])[0]
                prize=season.mint(c,u,item["slug"],item["collection"]+" · "+item["name"],item["price"],"legendary",dc.choose_background())
                event(c,u,"open",(prize["id"],prize["slug"],t,prize["serial"]))
                event(c,u,"rare_drop")
                winner=(t,item["name"],prize["id"])
                result=season.desc(prize)
            elif op=="open":
                t=a[2]
                definition=cc.snapshot(c)[1].get(t)
                if not definition or not cc.is_open(definition):return "Кейс недоступен: событие ещё не началось или завершилось.",None,None,None
                pool=definition["items"]
                if ref:
                    c.execute("SELECT 1 FROM tg_once WHERE uid=%s AND ref=%s",(u,ref))
                    if c.fetchone():return "Этот кейс уже открыт. Выберите следующий.",kb([[("К кейсам","fp:cases")]]),None,None
                free_left=None
                if t==dc.TIER:
                    c.execute("SELECT 1 FROM users WHERE user_id=%s AND COALESCE(banned,0)=0",(u,))
                    if not c.fetchone():return "Открытие недоступно.",None,None,None
                    free_left=dc.consume(c,u)
                    if free_left is None:
                        return "🔒 Все 10 бесплатных кейсов открыты. Новый лимит в 00:00 UTC.",kb([[("← К кейсам","fp:cases")]]),None,None
                    available=True
                else:
                    c.execute("UPDATE fp_chat_keys SET n=n-1 WHERE uid=%s AND tier=%s AND n>0 RETURNING n",(u,t))
                    available=bool(c.fetchone())
                if not available:
                    result="🔒 Нет ключа этого типа. Получи ключ в календаре или пассе."
                    markup=kb([[("📅 Календарь","fp:calendar"),("❄️ Пасс","fp:page:0")]])
                else:
                    if ref and not tg.once(c,u,ref):raise RuntimeError("Duplicate action after player lock")
                    if ref is None:pool=cc.boosted(pool,cc.luck_state(c)["x"])
                    item=random.choices(pool,weights=[i["weight"] for i in pool])[0]
                    serial=season.next_serial(c,item["slug"])
                    bg=dc.choose_background()
                    price=dc.mint_price(item,t,serial,bg)
                    c.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id",(u,item["slug"],item["name"],serial,price,t,bg))
                    i=c.fetchone()[0]
                    event(c,u,"open",(i,item["slug"],t,serial))
                    if t!="common": event(c,u,"rare_drop")
                    winner=(t,item["name"],i)
                    photo_slug=(item["slug"],serial,bg)
                    result=f"🎁 {item['name']} #{serial}\nРедкость: {definition['label']}\nФон: {bg}\nЦена: {money(price)} ¢"
                    if free_left is not None:result+=f"\n🎁 Осталось сегодня: {free_left}/10"
                    rows=[[("🛒 Выставить",f"fp:list_start:{i}"),("💰 Продать боту",f"fp:sell:{i}")],[("⭐ В профиль",f"fp:favorite:{i}"),("🎒 Инвентарь","fp:inv")]]
                    if free_left is not None:
                        rows.append([(f"🎁 Ещё кейс • {free_left}/10","fp:open:"+dc.TIER)] if free_left else [("🔒 Лимит исчерпан","fp:info")])
                    markup=kb(rows)
            elif op in ("item","sell"):
                i=int(a[2])
                if op=="sell":
                    c.execute("UPDATE fp_chat_items SET sold=TRUE WHERE id=%s AND uid=%s AND NOT sold AND NOT locked AND market_price IS NULL RETURNING price",(i,u))
                    row=c.fetchone()
                    if row:
                        c.execute("UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s",(row[0],u))
                        if c.rowcount!=1: raise RuntimeError("User not registered")
                        c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=%s",(u,i))
                        event(c,u,"sell")
                        result="Продано за "+money(row[0])+" ¢"
                    else: result="Предмет недоступен"
                else:
                    c.execute("SELECT name,serial,price,tier,background,slug,market_price,locked FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold",(i,u))
                    row=c.fetchone()
                    if row:
                        photo_slug=(row[5],row[1],row[4])
                        labels=cc.labels(cc.snapshot(c)[1])
                        result=f"{row[0]} #{row[1]}\n{labels.get(row[3],row[3])}\nФон: {row[4]}\nЦена: {money(row[2])} ¢"
                        if row[7]:
                            result+="\n🔒 Защищено от продажи, подарка и апгрейда"
                            markup=kb([[("Снять защиту",f"fp:protect:{i}:0")],[("‹ Инвентарь","fp:inv")]])
                        elif row[6]:
                            result+=f"\n🛒 На рынке: {money(row[6])} ¢"
                            markup=kb([[("Управлять лотом",f"fp:lot:{i}:mine:0:new")],[("⭐ В профиль",f"fp:favorite:{i}"),("‹ Инвентарь","fp:inv")]])
                        else:
                            markup=kb([[("🔒 Защитить",f"fp:protect:{i}:1")],[("🛒 Выставить",f"fp:list_start:{i}"),("💰 Продать боту",f"fp:sell:{i}")],[("⭐ В профиль",f"fp:favorite:{i}"),("‹ Инвентарь","fp:inv")]])
                    else: result="Предмет недоступен"
            if op in ("quest","milestone","daily","album_claim") and "XP" in result:
                c.execute("SELECT xp FROM fp_chat_players WHERE uid=%s",(u,))
                new=min(100,c.fetchone()[0]//100)
                if new>xp//100:result+=f"\n\n{'👑' if new%10==0 else '🏆'} НОВЫЙ УРОВЕНЬ • {new}/100\nЗаберите награды Флипи-пасса!"
        return result,markup,winner,photo_slug
    def notifications(c,u,cal):
        c.execute("""SELECT s.id,i.name,i.serial,s.seller_id,s.buyer_id,s.price,s.fee,
                            EXTRACT(EPOCH FROM s.sold_at)::bigint
                     FROM fp_market_sales s JOIN fp_chat_items i ON i.id=s.item_id
                     WHERE s.seller_id=%s OR s.buyer_id=%s ORDER BY s.id DESC LIMIT 15""",(u,u))
        feed=[]
        for sid,name,serial,seller,buyer,price,fee,ts in c.fetchall():
            sold=seller==u
            feed.append(dict(id=f"market:{sid}",kind="sale" if sold else "purchase",
                             title="NFT продан" if sold else "NFT куплен",body=f"{name} #{serial} · "+money(price-fee if sold else price)+" ¢",
                             at=ts))
        if cal["ready"]:
            feed.insert(0,dict(id="daily:"+cal["today"],kind="daily",title="Ежедневный ключ доступен",
                               body=f"Заберите награду за день {cal['next_day']}.",at=None))
        return sorted(feed+news_notifications(c),key=lambda i:(i["at"] is None,i["at"] or 0),reverse=True)

    def notification_summary(u,include_luck=False):
        with tx() as c:
            c.execute("""SELECT coalesce(banned,0),p.last_day,
                (SELECT count(*) FROM fp_chat_calendar WHERE uid=a.user_id),
                (SELECT max(day) FROM fp_chat_calendar WHERE uid=a.user_id),
                (NOW() AT TIME ZONE 'UTC')::date
                FROM users a LEFT JOIN fp_chat_players p ON p.uid=a.user_id WHERE a.user_id=%s""",(u,))
            user=c.fetchone()
            if not user or user[0]:return ([],None) if include_luck else []
            feed=notifications(c,u,calendar_values(*user[1:]))
            return (feed,cc.luck_state(c)) if include_luck else feed

    def latest_drops():
        # Snapshot at opening. A later gift or sale must not change the winner.
        with tx() as c:
            c.execute("SELECT item_id,game_id,slug,tier,serial FROM fp_case_feed ORDER BY item_id DESC LIMIT 8")
            return [dict(zip(("id","game_id","slug","tier","serial"),row)) for row in c.fetchall()]

    def plus(u,d,owner=False):
        with tx() as c:
            if d["op"]=="lab":
                wp.check(u in admin_ids,"Только для администраторов")
                return "",wp.lab(c,u,d,owner)
            xp,_,_=player(c,u)
            c.execute("SELECT 1 FROM users WHERE user_id=%s AND coalesce(banned,0)=0",(u,))
            wp.check(c.fetchone(),"Нет доступа")
            return wp.act(c,u,xp,d,event)
    r.plus=plus

    def web_state(u):
        with tx() as c:
            # One coherent snapshot for inventory, tickets, claims and progression.
            c.execute("""SELECT coalesce(p.xp,0),coalesce(p.premium,false),p.last_day,
                (SELECT jsonb_object_agg(tier,n) FROM fp_chat_keys WHERE uid=t.uid),
                (SELECT jsonb_agg(jsonb_build_array(level,premium)) FROM fp_chat_claims WHERE uid=t.uid),
                (SELECT extract(epoch FROM ends)::bigint FROM tg_season WHERE id=1),
                (SELECT count(*) FROM fp_chat_calendar WHERE uid=t.uid),
                (SELECT max(day) FROM fp_chat_calendar WHERE uid=t.uid),
                (NOW() AT TIME ZONE 'UTC')::date,
                coalesce((SELECT used FROM fp_free_case_quota
                    WHERE uid=t.uid AND day=(NOW() AT TIME ZONE 'UTC')::date),0),
                extract(epoch FROM (date_trunc('day',NOW() AT TIME ZONE 'UTC')+
                    interval '1 day') AT TIME ZONE 'UTC')::bigint,
                (SELECT multiplier FROM fp_case_luck WHERE id=1),
                (SELECT expires FROM fp_case_luck WHERE id=1)
                FROM (SELECT %s::bigint uid) t LEFT JOIN fp_chat_players p ON p.uid=t.uid""",(u,))
            xp,p,last,keys,claims,season_end,num,latest,today,used,reset,mult,end=c.fetchone()
            keys=keys or {}
            claims=[tuple(pair) for pair in claims or []]
            cal=calendar_values(last,num,latest,today)
            free=dict(limit=dc.LIMIT,used=used,remaining=dc.LIMIT-used,reset_at=int(reset))
            now=int(time.time())
            luck=dict(x=mult,end=end,now=now) if end and end>now else dict(x=1,end=0,now=now)
            c.execute("SELECT id,slug,name,serial,price,tier,background,market_price,locked FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC",(u,))
            items=[dict(zip(("id","slug","name","serial","price","tier","background","market_price","locked"),row)) for row in c.fetchall()]
            counts,claimed=quest_state(c,u,xp)
            done=sorted(claimed)
            extra=wp.state(c,u,xp,counts,done)
            extra["milestones"]=milestones
            extra["quest_xp"]=sum(b for _,b in eligible_quests(counts,claimed,p))
            definitions=cc.snapshot(c)[1]
            profile,album=profile_data(c,u,items,xp,definitions)
            settings=reward_settings(c)
            cal["reward_xp"]=daily_xp(settings,p)
            cal["event"]=settings["event_name"] if settings["event_active"] else ""
            feed=notifications(c,u,cal)
        quote=bulk_sale_quote(u,((i["id"],i["price"],i["market_price"]) for i in items if not i["locked"]))
        extra["paid"]={}
        extra["paid_prices"]={}
        web_catalog=cc.active_catalog(definitions)
        for t,pool in season.PAID_CASES.items():
            if keys.get(t,0)>0:
                web_catalog[t]=season.CASES[t]
                extra["paid"][t]=[i["weight"] for i in cc.boosted(pool,luck["x"])]
                extra["paid_prices"][t]=[i["price"] for i in pool]
            else:
                web_catalog[t]=[dict(i,upgrade_price=original["price"])
                                for i,original in zip(pool,season.CASES[t])]
        web_labels={**cc.labels(definitions),**{t:n+" кейс" for t,n in season.NAMES.items()}}
        return dict(workshop=extra,cash_costs=season.COSTS,bulk_sale=quote,free_case=free,profile=profile,album=album,calendar=cal,notifications=feed,xp=xp,premium=p,keys=keys,items=items,claims=claims,luck=luck,catalog={t:cc.boosted(items,1 if t in season.COSTS and keys.get(t,0)>0 else luck["x"]) for t,items in web_catalog.items()},labels=web_labels,case_events={t:{"start":d["start"],"end":d["end"],"active":cc.is_open(d)} for t,d in definitions.items() if d["start"] is not None},quests=quests,counts=counts,done=done,last=str(last),rewards=[[reward(l,False),reward(l,True)] for l in range(1,101)],ticket_names=season.NAMES,season_end=season_end)
    r.case_luck=case_luck
    r.case_admin_read=case_admin_read
    r.case_admin_save=case_admin_save
    r.case_definitions=case_definitions
    r.case_art=case_art
    r.finish_gift=finish_gift
    r.inventory_page=inventory_page
    r.pass_data=pass_data
    r.photo_file=photo_file
    r.winter_initialize=initialize
    r.winter_run_db=run_db
    r.winter_market=market_page
    r.identity_number=identity_number
    r.latest_drops=latest_drops
    r.winter_profile=profile_summary
    r.winter_public_profile=public_profile_summary
    r.winter_notifications=notification_summary
    r.winter_state=web_state
    r.winter_mutate=mutate
    return r

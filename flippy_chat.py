"""Shared Telegram and Web App collectible game features."""
import os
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
    db_slots = asyncio.Semaphore(4)

    async def run_db(fn, *args):
        # The new operations do not block the Telegram/aiohttp event loop.
        async with db_slots:
            return await asyncio.to_thread(fn, *args)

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
                c.execute("""CREATE TABLE IF NOT EXISTS fp_chat_players(uid BIGINT PRIMARY KEY,xp INTEGER NOT NULL DEFAULT 0,premium BOOLEAN NOT NULL DEFAULT FALSE,last_day DATE);
                CREATE TABLE IF NOT EXISTS fp_chat_keys(uid BIGINT,tier TEXT,n INTEGER NOT NULL DEFAULT 0 CHECK(n>=0),PRIMARY KEY(uid,tier));
                CREATE TABLE IF NOT EXISTS fp_chat_serial(slug TEXT PRIMARY KEY,n BIGINT NOT NULL);
                CREATE TABLE IF NOT EXISTS fp_chat_items(id BIGSERIAL PRIMARY KEY,uid BIGINT,slug TEXT,name TEXT,serial BIGINT,price BIGINT,tier TEXT,sold BOOLEAN DEFAULT FALSE,UNIQUE(slug,serial));
                CREATE TABLE IF NOT EXISTS fp_chat_events(uid BIGINT,day DATE,kind TEXT,n BIGINT NOT NULL DEFAULT 0,PRIMARY KEY(uid,day,kind));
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
    def case_definitions():
        with tx() as c:return cc.snapshot(c)[1]

    def case_labels():
        return cc.labels(case_definitions())

    def case_art(slug):
        from nft_art import preview_for
        image=preview_for(slug)
        if image is not None:return image
        with tx() as c:return cc.custom_preview(c,slug)

    def case_admin_read():
        with tx() as c:return cc.admin_view(c)

    def case_admin_save(actor,payload):
        with tx() as c:
            cc.admin_save(c,actor,payload)
            return cc.admin_view(c)

    def kb(rows):
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in rows])
    def player(c,u,lock=True):
        c.execute("INSERT INTO fp_chat_players(uid) VALUES(%s) ON CONFLICT DO NOTHING",(u,))
        c.execute("SELECT xp,premium,last_day FROM fp_chat_players WHERE uid=%s"+(" FOR UPDATE" if lock else ""),(u,))
        return c.fetchone()
    def key(c,u,t,n=1):
        if t==dc.TIER:raise ValueError("Бесплатный кейс не использует ключи")
        c.execute("INSERT INTO fp_chat_keys VALUES(%s,%s,%s) ON CONFLICT(uid,tier) DO UPDATE SET n=fp_chat_keys.n+EXCLUDED.n",(u,t,n))
    quests={"rare_drop":("Выбить редкий NFT или выше",1,150,False),"premium_rare_drop":("Выбить 2 редких NFT или выше",2,300,True),"bank":("Вложить в банк 10 млн",10000000,100,False),"transfer":("Перевести игрокам 5 млн",5000000,100,False),"premium_bank":("Вложить в банк 100 млн",100000000,250,True),"premium_transfer":("Перевести игрокам 50 млн",50000000,250,True),"daily":("Забрать ключ календаря",1,50,False),"open":("Открыть 1 кейс",1,100,False),"sell":("Продать 1 NFT",1,100,False),"premium_open":("Открыть 3 кейса",3,250,True),"premium_sell":("Продать 2 NFT",2,200,True)}
    def event(c,u,k):
        c.execute("INSERT INTO fp_chat_events VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s,1) ON CONFLICT(uid,day,kind) DO UPDATE SET n=fp_chat_events.n+1",(u,k))
    milestones={5:150,15:250,25:350,35:450,45:550}
    def quest_menu_data(u):
        with tx() as c:
            xp,p,_=player(c,u,False)
            c.execute("SELECT kind FROM fp_chat_quests WHERE uid=%s AND day=DATE '1970-01-01'",(u,))
            season_claimed={x[0] for x in c.fetchall()}
            c.execute("SELECT kind,n FROM fp_chat_events WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            counts=dict(c.fetchall())
            c.execute("SELECT kind FROM fp_chat_quests WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            claimed={x[0] for x in c.fetchall()}
        return xp,p,season_claimed,counts,claimed
    async def quest_menu(m,u):
        xp,p,season_claimed,counts,claimed=await run_db(quest_menu_data,u)
        lines=["📜 ЗИМНИЕ КВЕСТЫ • сброс 00:00 UTC"]
        rows=[]
        for k,(name,target,bonus,paid) in quests.items():
            n=counts.get(k.replace("premium_",""),0)
            status="🔒" if paid and not p else "✅" if k in claimed else "👑" if paid else "❄️"
            lines.append(f"{status} {name} • {min(n,target)}/{target} • +{bonus} XP")
            if (p or not paid) and k not in claimed and n>=target: rows.append([(f"Забрать +{bonus} XP",f"fp:quest:{k}")])
        lines.append("\n🏆 Сезонные задания")
        for l,bonus in milestones.items():
            done=f"level_{l}" in season_claimed
            lines.append(f"{'✅' if done else '🎁' if xp>=l*100 else '🔒'} Достичь уровня {l} • +{bonus} XP")
            if not done and xp>=l*100: rows.append([(f"Уровень {l}: +{bonus} XP",f"fp:milestone:{l}")])
        await m.answer("\n".join(lines),reply_markup=kb(rows) if rows else None)
    photo_cache={}
    art_cache={}
    art_locks={}
    async def gift_card(m,slug,caption,markup,traits=None):
        from aiogram.types import BufferedInputFile
        label=caption+(("\n"+trait_text(traits)) if traits else "")+"\n🖼 Игровой коллекционный предмет"
        cache_key=(slug,traits["code"] if traits else None)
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
                return sent
            except (TelegramAPIError,OSError,ValueError):
                pass
        return await m.answer(label+"\nИзображение временно недоступно.",reply_markup=markup)
    def money(n): return f"{n:,}".replace(","," ")
    def cash(l,p): return (1+((l-1)*44)//48)*1000000000
    def reward(l,p):
        return (LABELS[TIERS[l//10-1]]+" ×"+str(3 if p else 1)) if l%10==0 else money(cash(l,p))+" ¢"
    async def show(m,u,page=0,edit=False):
        with tx() as c:
            xp,p,_=player(c,u,False)
            c.execute("SELECT level,premium FROM fp_chat_claims WHERE uid=%s",(u,))
            claimed=set(c.fetchall())
        lv=min(50,xp//100)
        levels=list(range(page*5+1,page*5+6))
        rows=[[("🆓 Бесплатная дорожка","fp:info")]]
        for paid in (False,True):
            if paid: rows.append([("👑 Премиальная дорожка","fp:premium")])
            row=[]
            for l in levels:
                status="✅" if (l,paid) in claimed else "🔒" if l>lv or (paid and not p) else "🎁"
                value=("🔑×"+str(3 if paid else 1)) if l%10==0 else str(cash(l,paid)//1000000000)+"ккк"
                row.append((f"{status}{value}",f"fp:claim:{l}:{int(paid)}"))
            rows.append(row)
        rows.append([("◀",f"fp:page:{max(0,page-1)}"),(f"{page+1}/10","fp:info"),("▶",f"fp:page:{min(9,page+1)}")])
        rows.append([("📜 Квесты","fp:quests"),("👑 Донат-пасс","fp:premium")])
        rows.append([("🔑 Кейсы","fp:cases"),("📅 Календарь","fp:calendar")])
        msg=f"❄️ ФЛИПИ-ПАСС\nУровень {lv}/50 • XP {xp}\n"+"▰"*(lv//5)+"▱"*(10-lv//5)+("\n👑 Премиум активен" if p else "\n🔒 Премиальная дорожка закрыта")
        if edit:
            try:
                await m.edit_text(msg,reply_markup=kb(rows))
                return
            except TelegramAPIError:
                pass
        await m.answer(msg,reply_markup=kb(rows))
    @r.message(F.text=="❄️ Флипи-пасс",F.chat.type=="private")
    async def pass_menu(m): await show(m,m.from_user.id)
    @r.message(F.text=="📅 Календарь",F.chat.type=="private")
    async def calendar(m):
        await calendar_view(m,m.from_user.id)
    def calendar_state(c,u,last):
        # The server's UTC date and real claims are authoritative in both clients.
        c.execute("SELECT COUNT(*),MAX(day),(NOW() AT TIME ZONE 'UTC')::date FROM fp_chat_calendar WHERE uid=%s",(u,))
        count,last_claim,today=c.fetchone()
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
    @r.message(F.text=="🔑 Кейсы",F.chat.type=="private")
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
        await m.answer("🔑 Коллекционные кейсы",reply_markup=kb(rows))

    async def free_case_view(m,u):
        definitions,_,quota=await run_db(case_menu_data,u)
        pool=definitions[dc.TIER]["items"]
        left=quota["remaining"]
        text=f"🎁 БЕСПЛАТНЫЙ КЕЙС\n\nСегодня доступно: {left}/{quota['limit']}\nНовый лимит в 00:00 UTC. Ключи не нужны.\n\n"
        total=sum(i["weight"] for i in pool)
        text+="\n".join(f"{i['name']} — {money(i['price'])} ¢ • {100*i['weight']/total:g}%" for i in pool)
        text+="\n\nЦены базовые. Редкие фоны и номера повышают цену обычных NFT до 20 млрд."
        rows=[[(f"🎁 Открыть бесплатно • {left}/10","fp:open:"+dc.TIER)]] if left else [[("🔒 До следующего дня","fp:info")]]
        rows.append([("← К кейсам","fp:cases")])
        await m.answer(text,reply_markup=kb(rows))
    @r.message(Command("freecase"),F.chat.type=="private")
    @r.message(F.text.in_(["Бесплатный кейс","бесплатный кейс","🎁 Бесплатный кейс"]),F.chat.type=="private")
    async def free_case_command(m):
        await free_case_view(m,m.from_user.id)
    def inventory_page(u,page):
        with tx() as c:
            c.execute("SELECT COUNT(*) FROM fp_chat_items WHERE uid=%s AND NOT sold",(u,))
            total=c.fetchone()[0]
            page=max(0,min(page,max(0,(total-1)//PAGE_SIZE)))
            c.execute("SELECT id,name,serial,price,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC LIMIT %s OFFSET %s",(u,PAGE_SIZE,page*PAGE_SIZE))
            return page,total,c.fetchall()

    async def inventory(m,u,page=0):
        page,total,items=await run_db(inventory_page,u,page)
        rows=[[(f"{'🛒 ' if listing else ''}{n} #{serial} • {money(listing or price)}",f"fp:item:{i}")] for i,n,serial,price,listing in items]
        rows.append([("◀",f"fp:inv:{max(0,page-1)}"),(f"{page+1}/{max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)}","fp:info"),("▶",f"fp:inv:{page+1}")])
        if total:rows.append([("💰 Продать всё","fp:sell_all")])
        rows.extend([[("🎁 Подарить NFT","fp:gift"),("🛒 Маркет","fp:market:all:0")],[("📚 Коллекции","fp:album")]])
        await m.answer(f"🎒 ИНВЕНТАРЬ • {total} NFT\n"+("Выберите предмет, чтобы управлять им." if items else "У вас пока нет коллекционных предметов."),reply_markup=kb(rows))
    def inventory_sale_quote(u):
        with tx() as c:
            c.execute("SELECT id,price,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold",(u,))
            return bulk_sale_quote(u,c.fetchall())

    async def bulk_sale_view(m,u):
        quote=await run_db(inventory_sale_quote,u)
        rows=[[("← Инвентарь","fp:inv")]]
        if not quote["count"]:
            await market_replace(m,"Нет NFT, доступных для продажи. Лоты на маркете останутся.",rows,edit=True)
            return
        text=("⚠️ <b>Вы точно хотите продать все NFT?</b>\n\n"
              f"Количество: {quote['count']}\nНа баланс: {money(int(quote['total']))} ¢\n"
              "Проданные NFT исчезнут из инвентаря. Вернуть их нельзя.")
        if quote["listed"]:text+=f"\n\nНа маркете останется NFT: {quote['listed']}."
        rows=[[("✅ Да, продать всё","fp:sell_all_confirm:"+quote["token"])],
              [("❌ Отмена","fp:sell_all_cancel")]]
        await market_replace(m,text,rows,edit=True)

    @r.message(F.text=="🎒 Инвентарь",F.chat.type=="private")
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
        with tx() as c:
            c.execute("INSERT INTO fp_keydrops(tier,total,remaining,chat_id) VALUES(%s,%s,%s,%s) RETURNING id",(t,total,total,m.chat.id))
            d=c.fetchone()[0]
        await m.answer(drop_text(definitions[t]["label"],total,total),reply_markup=kb([[("🔑 Забрать ключ",f"keydrop:{d}")]]))
    @r.callback_query(F.data.regexp(r"^keydrop:[0-9]{1,18}$"))
    async def keydrop_claim(q):
        if not q.message: return
        d=int(q.data.split(":")[1])
        u=q.from_user.id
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
        if len(parts)!=4 or parts[2] not in definitions or not parts[3].isdigit() or not 1<=int(parts[3])<=10000:
            await m.answer("Формат: /fpkeys @username common 5\nТипы: "+", ".join(definitions)); return
        if definitions[parts[2]]["end"] is not None and definitions[parts[2]]["end"]<=time.time():
            await m.answer("Коллекция завершена.");return
        target=parts[1].lstrip("@")
        with tx() as c:
            if target.isdigit(): c.execute("SELECT user_id FROM users WHERE user_id=%s",(int(target),))
            else: c.execute("SELECT user_id FROM users WHERE LOWER(username)=LOWER(%s)",(target,))
            row=c.fetchone()
            if row: key(c,row[0],parts[2],int(parts[3]))
        await m.answer("✅ Ключи выданы: "+definitions[parts[2]]["label"]+" ×"+parts[3] if row else "Игрок не найден")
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
        with tx() as c:
            c.execute("SELECT user_id,username FROM users WHERE LOWER(username)=LOWER(%s) AND COALESCE(banned,0)=0",(t.lstrip("@"),))
            row=c.fetchone()
            c.execute("SELECT id,name,serial FROM fp_chat_items WHERE uid=%s AND NOT sold AND market_price IS NULL ORDER BY id DESC",(m.from_user.id,))
            items=c.fetchall()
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
        if not t.isdigit() or not 1<=int(t)<=len(d["ids"]):
            await m.answer("Введите корректный номер NFT."); return
        i=d["ids"][int(t)-1]
        with tx() as c:
            c.execute("SELECT name,serial FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold AND market_price IS NULL",(i,m.from_user.id))
            row=c.fetchone()
        if not row:
            await state.clear(); await m.answer("NFT уже недоступен."); return
        import secrets
        token=secrets.token_hex(8)
        await state.update_data(item=i,token=token)
        await state.set_state(GiftFlow.confirm)
        await m.answer(f"Вы точно хотите подарить {row[0]} #{row[1]} игроку @{d['target_name']}?",reply_markup=kb([[("Да",f"gift:yes:{token}"),("Отмена",f"gift:no:{token}")]]))
    @r.message(GiftFlow.confirm,F.chat.type=="private")
    async def gift_wait(m,state:FSMContext):
        if (m.text or "").strip().casefold() in ("отмена","/cancel","/start","я","профиль"):
            await state.clear(); await m.answer("Передача отменена.")
        else: await m.answer("Нажмите Да или Отмена под подтверждением.")
    @r.callback_query(F.data.startswith("gift:"),F.message.chat.type=="private")
    async def gift_finish(q,state:FSMContext):
        d=await state.get_data()
        if await state.get_state()!=GiftFlow.confirm.state or q.data.split(":")[-1]!=d.get("token"):
            await q.answer("Подтверждение устарело"); return
        await state.clear()
        await q.answer()
        if q.data.startswith("gift:no:"):
            await q.message.edit_text("Передача отменена."); return
        u=q.from_user.id
        with tx() as c:
            c.execute("SELECT user_id FROM users WHERE user_id=%s AND COALESCE(banned,0)=0",(d["target"],))
            if not c.fetchone(): row=None
            else:
                c.execute("UPDATE fp_chat_items SET uid=%s WHERE id=%s AND uid=%s AND NOT sold AND market_price IS NULL RETURNING name,serial,price,tier,background,slug",(d["target"],d["item"],u))
                row=c.fetchone()
                if row: c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=%s",(u,d["item"]))
        if not row:
            await q.message.edit_text("Передача не выполнена: NFT или получатель недоступен."); return
        await q.message.edit_text(f"NFT {row[0]} #{row[1]} подарен @{d['target_name']}.")
        class Recipient:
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
        c.execute("SELECT tier FROM fp_album_claims WHERE uid=%s",(u,))
        claimed={row[0] for row in c.fetchall()}
        album=album_state(cc.album_catalog(definitions,(i["tier"] for i in items),claimed),items,claimed,cc.xp_for(definitions))
        for a in album:
            d=definitions[a["tier"]]
            a.update(label=d["label"],end=d["end"],active=cc.is_open(d))
        c.execute("SELECT p.favorite_id,s.theme,s.frame,s.title FROM (SELECT %s::bigint AS uid) u LEFT JOIN fp_profiles p ON p.uid=u.uid LEFT JOIN fp_profile_style s ON s.uid=u.uid",(u,))
        row=c.fetchone()
        favorite=next((i for i in items if row and i["id"]==row[0]),None)
        complete=sum(a["claimed"] for a in album)
        style=style_state(row[1:] if row and row[1] else None,complete,profile_title(album))
        c.execute("SELECT COALESCE(balance,0),COALESCE(coins,0),custom_name,username,COALESCE(ref_count,0) FROM users WHERE user_id=%s",(u,))
        balance,coins,custom,username,refs=c.fetchone() or (0,0,None,None,0)
        profile=dict(title=style["display_title"],style=style,favorite=favorite,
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
            c.execute("""SELECT u.custom_name,u.username,s.theme,s.frame,s.title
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
            st=style_state(row[2:] if row[2] else None,len(claimed),profile_title([{"claimed":True} for _ in claimed]))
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

    def market_item(u,i):
        with tx() as c:
            c.execute("SELECT i.slug,i.name,i.serial,i.tier,i.background,i.market_price,i.uid,s.username FROM fp_chat_items i JOIN users s ON s.user_id=i.uid WHERE i.id=%s AND NOT i.sold AND i.market_price IS NOT NULL AND COALESCE(s.banned,0)=0",(i,))
            return c.fetchone()

    def market_lots_label(n):
        word="лотов" if 11<=n%100<=14 else "лот" if n%10==1 else "лота" if 2<=n%10<=4 else "лотов"
        return f"{n} {word}"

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

    async def market_view(m,u,tier="all",page=0,edit=False,notice=None):
        labels=await run_db(case_labels)
        tiers=list(labels)
        if tier not in ("mine",*tiers):
            data=await run_db(market_page,u,"categories",0)
            counts=data["counts"]
            rows=[]
            for j in range(0,len(tiers),2):
                rows.append([(f"{labels[t]} · {counts.get(t,0)}",f"fp:market:{t}:0") for t in tiers[j:j+2]])
            rows.extend([[(f"📦 Мои лоты · {data['mine']}","fp:market:mine:0")],
                         [("＋ Выставить NFT","fp:inv")]])
            text=f"<b>🛒 NFT-МАРКЕТ</b>\n\n💎 {market_lots_label(data['total'])} на рынке\nВыберите редкость NFT.\n\n<i>Комиссия продавца: {FEE_PERCENT}%</i>"
        else:
            data=await run_db(market_page,u,tier,page)
            label="📦 Мои лоты" if tier=="mine" else html_escape(labels[tier])
            text=f"<b>{label}</b>\n🛒 NFT-маркет\n\n{market_lots_label(data['total'])}"
            if data["items"]:
                text+=" · Страница "+str(data["page"]+1)+"/"+str(data["pages"]) if data["pages"]>1 else ""
                text+="\nВыберите NFT для просмотра."
            else:
                text+="\nВ этой категории пока нет предложений."
            rows=[[(f"{'📦 ' if i['mine'] else ''}{i['name']} #{i['serial']} · {money(i['market_price'])} ¢",f"fp:lot:{i['id']}:{tier}:{data['page']}")] for i in data["items"]]
            nav=[]
            if data["page"]>0: nav.append(("←",f"fp:market:{tier}:{data['page']-1}"))
            if data["page"]+1<data["pages"]: nav.append(("→",f"fp:market:{tier}:{data['page']+1}"))
            if nav: rows.append(nav)
            rows.append([("← К категориям","fp:market:all:0")])
        if notice:
            text+="\n\n"+html_escape(notice)
        await market_replace(m,text,rows,edit=edit)

    async def album_view(m,u,tier=None):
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
            text=f"📚 АЛЬБОМ КОЛЛЕКЦИЙ\nУникальные NFT: {profile['unique_count']}/{profile['catalog_count']}\nСоберите все предметы одного типа. Награда за каждую коллекцию выдаётся один раз, предметы сохраняются.\n"
            rows=[[(f"{'🏆 ' if a['claimed'] else ''}{a['label']} • {a['owned']}/{a['total']}",f"fp:album:{a['tier']}")] for a in album]
            rows.append([("🛒 NFT-маркет","fp:market:all:0"),("🎒 Инвентарь","fp:inv")])
        await m.answer(text,reply_markup=kb(rows))

    @r.message(F.text.casefold().in_(["🛒 nft-маркет","nft-маркет","нфт маркет"]),F.chat.type=="private")
    async def market_menu(m): await market_view(m,m.from_user.id)

    @r.message(F.text.casefold().in_(["📚 коллекции","коллекции","альбом"]),F.chat.type=="private")
    async def album_menu(m): await album_view(m,m.from_user.id)

    @r.callback_query(F.data.startswith("fp:market:"),F.message.chat.type=="private")
    async def market_callback(q):
        _,_,tier,page=q.data.split(":")
        await q.answer()
        await market_view(q.message,q.from_user.id,tier,int(page),edit=True)

    @r.callback_query(F.data.startswith("fp:album"),F.message.chat.type=="private")
    async def album_callback(q):
        # The claim route is also handled here to refresh the correct album.
        a=q.data.split(":")
        await q.answer()
        if a[1]=="album_claim":
            result,_,_,_=await run_db(mutate,q.from_user.id,a)
            await q.message.answer(result)
        await album_view(q.message,q.from_user.id,a[2] if len(a)>2 else None)

    @r.callback_query(F.data.startswith("fp:lot:"),F.message.chat.type=="private")
    async def lot_callback(q):
        a=q.data.split(":")
        i=int(a[2]); u=q.from_user.id
        await q.answer()
        row=await run_db(market_item,u,i)
        labels=await run_db(case_labels)
        origin=a[3] if len(a)>4 and a[3] in ("mine",*labels) else (row[3] if row else "all")
        page=int(a[4]) if len(a)>4 and a[4].isdigit() else 0
        if not row:
            await market_view(q.message,u,origin,page,edit=True,notice="Лот больше недоступен.")
            return
        slug,name,serial,tier,bg,price,seller,username=row
        rows=[[("Снять с рынка",f"fp:unlist:{i}:{origin}:{page}")]] if seller==u else [[(f"Купить за {money(price)} ¢",f"fp:buy:{i}:{price}:{origin}:{page}")]]
        rows.append([("← К лотам",f"fp:market:{origin}:{page}")])
        caption=f"💎 {name} #{serial}\n{labels.get(tier,tier)} · {bg}\n\n💰 {money(price)} ¢\nПродавец: {'Вы' if seller==u else username or 'Игрок'}"
        sent=await gift_card(q.message,slug,caption,kb(rows),collectible_traits(slug,serial,bg))
        if sent:
            await remove_market_message(q.message)

    @r.callback_query(F.data.startswith("fp:list_start:"),F.message.chat.type=="private")
    async def list_start(q,state:FSMContext):
        i=int(q.data.split(":")[2]); u=q.from_user.id
        def available():
            with tx() as c:
                c.execute("SELECT 1 FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold AND market_price IS NULL",(i,u))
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
        profile,_=await run_db(profile_summary,u)
        st=profile["style"]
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
                  f"🏅 Титул: {st['display_title'] or 'Не выбран'}\n\nВсе темы и рамки доступны бесплатно.")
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
        if op=="page":
            await show(q.message,u,max(0,min(9,int(a[2]))),edit=True); return
        if op=="admin_keys":
            if u in admin_ids: await q.message.answer("🔑 Выдача ключей\n/fpkeys @username common 5\nТипы: "+", ".join(t for t in (await run_db(case_labels)) if t!=dc.TIER))
            return
        if op=="info": return
        if op=="cases":
            await case_menu(q.message,u); return
        if op=="free_case":
            await free_case_view(q.message,u); return
        if op=="calendar":
            await calendar_view(q.message,u); return
        if op=="premium":
            if await run_db(premium_active,u):
                await q.message.answer("👑 Ваш Флипи-пасс уже активен! Премиальные награды открываются с достижением нужного уровня.");return
            contact=os.getenv("FLIPPY_OWNER_USERNAME","")
            await q.message.answer("👑 Для покупки донат-пасса напишите @shaptes в личные сообщения.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💬 Купить донат-пасс",url="https://t.me/shaptes")]])); return
        if op=="inv":
            await inventory(q.message,u,int(a[2]) if len(a)>2 else 0); return
        if op=="sell_all":
            await bulk_sale_view(q.message,u); return
        if op=="sell_all_cancel":
            await market_replace(q.message,"Продажа отменена. Все NFT сохранены.",[[("🎒 Инвентарь","fp:inv")]],edit=True)
            return
        if op=="sell_all_confirm":
            result,_,_,_=await run_db(mutate,u,["fp","sell_all",a[2] if len(a)==3 else ""])
            await market_replace(q.message,result,[[("🎒 Инвентарь","fp:inv")]],edit=True)
            return
        if op=="quests":
            await quest_menu(q.message,u); return
        result=""
        markup=None
        winner=None
        photo_slug=None
        result,markup,winner,photo_slug=await run_db(mutate,u,a)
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
    def mutate(u,a):
        op=a[1]
        result=""
        markup=None
        winner=None
        photo_slug=None
        with tx() as c:
            xp,p,last=player(c,u,op!="item")
            if op=="style":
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
                    result="🎁 "+LABELS[t]+f" ключ! +{gained} XP." 
                else: result="Сегодня награда уже получена (UTC)."
            elif op=="milestone" and int(a[2]) in milestones:
                l=int(a[2]); bonus=milestones[l]
                if xp<l*100: result="🔒 Уровень ещё не достигнут"
                else:
                    c.execute("INSERT INTO fp_chat_quests VALUES(%s,DATE '1970-01-01',%s) ON CONFLICT DO NOTHING RETURNING uid",(u,f"level_{l}"))
                    if c.fetchone():
                        c.execute("UPDATE fp_chat_players SET xp=xp+%s WHERE uid=%s",(bonus,u))
                        result=f"🏆 Сезонное задание выполнено! +{bonus} XP"
                    else: result="Награда уже получена"
            elif op=="quest" and a[2] in quests:
                k=a[2]; name,target,bonus,paid=quests[k]
                c.execute("SELECT n FROM fp_chat_events WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date AND kind=%s",(u,k.replace("premium_","")))
                row=c.fetchone()
                if (paid and not p) or not row or row[0]<target: result="🔒 Квест не выполнен или закрыт"
                else:
                    c.execute("INSERT INTO fp_chat_quests VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s) ON CONFLICT DO NOTHING RETURNING uid",(u,k))
                    if c.fetchone():
                        c.execute("UPDATE fp_chat_players SET xp=xp+%s WHERE uid=%s",(bonus,u))
                        result=f"🎉 Квест выполнен! +{bonus} XP"
                    else: result="Награда уже получена"
            elif op=="claim":
                l=int(a[2]); premium=a[3]=="1"
                if not 1<=l<=50 or xp<l*100 or (premium and not p): result="🔒 Награда закрыта"
                else:
                    c.execute("INSERT INTO fp_chat_claims VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING uid",(u,l,premium))
                    if not c.fetchone(): result="Уже получено"
                    else:
                        if l%10==0: key(c,u,TIERS[l//10-1],3 if premium else 1)
                        else:
                            c.execute("UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s",(cash(l,premium),u))
                            if c.rowcount!=1: raise RuntimeError("User not registered")
                        result="🎁 Получено: "+reward(l,premium)
            elif op=="open":
                t=a[2]
                definition=cc.snapshot(c)[1].get(t)
                if not definition or not cc.is_open(definition):return "Кейс недоступен: событие ещё не началось или завершилось.",None,None,None
                pool=definition["items"]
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
                    item=random.choices(pool,weights=[i["weight"] for i in pool])[0]
                    c.execute("INSERT INTO fp_chat_serial VALUES(%s,1) ON CONFLICT(slug) DO UPDATE SET n=fp_chat_serial.n+1 RETURNING n",(item["slug"],))
                    serial=c.fetchone()[0]
                    bg=dc.choose_background()
                    price=dc.mint_price(item,t,serial,bg)
                    c.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id",(u,item["slug"],item["name"],serial,price,t,bg))
                    i=c.fetchone()[0]
                    event(c,u,"open")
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
                    c.execute("UPDATE fp_chat_items SET sold=TRUE WHERE id=%s AND uid=%s AND NOT sold AND market_price IS NULL RETURNING price",(i,u))
                    row=c.fetchone()
                    if row:
                        c.execute("UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s",(row[0],u))
                        if c.rowcount!=1: raise RuntimeError("User not registered")
                        c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=%s",(u,i))
                        event(c,u,"sell")
                        result="Продано за "+money(row[0])+" ¢"
                    else: result="Предмет недоступен"
                else:
                    c.execute("SELECT name,serial,price,tier,background,slug,market_price FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold",(i,u))
                    row=c.fetchone()
                    if row:
                        photo_slug=(row[5],row[1],row[4])
                        labels=cc.labels(cc.snapshot(c)[1])
                        result=f"{row[0]} #{row[1]}\n{labels.get(row[3],row[3])}\nФон: {row[4]}\nЦена: {money(row[2])} ¢"
                        if row[6]:
                            result+=f"\n🛒 На рынке: {money(row[6])} ¢"
                            markup=kb([[("Снять с рынка",f"fp:unlist:{i}")],[("⭐ В профиль",f"fp:favorite:{i}")]])
                        else:
                            markup=kb([[("🛒 Выставить",f"fp:list_start:{i}"),("💰 Продать боту",f"fp:sell:{i}")],[("⭐ В профиль",f"fp:favorite:{i}")]])
                    else: result="Предмет недоступен"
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

    def notification_summary(u):
        with tx() as c:
            c.execute("SELECT COALESCE(banned,0) FROM users WHERE user_id=%s",(u,))
            user=c.fetchone()
            if not user or user[0]:return []
            c.execute("SELECT last_day FROM fp_chat_players WHERE uid=%s",(u,))
            row=c.fetchone()
            return notifications(c,u,calendar_state(c,u,row[0] if row else None))

    def web_state(u):
        with tx() as c:
            xp,p,last=player(c,u,False)
            c.execute("SELECT tier,n FROM fp_chat_keys WHERE uid=%s",(u,))
            keys=dict(c.fetchall())
            c.execute("SELECT id,slug,name,serial,price,tier,background,market_price FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC",(u,))
            items=[dict(zip(("id","slug","name","serial","price","tier","background","market_price"),row)) for row in c.fetchall()]
            c.execute("SELECT level,premium FROM fp_chat_claims WHERE uid=%s",(u,))
            claims=c.fetchall()
            c.execute("SELECT kind,n FROM fp_chat_events WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            counts=dict(c.fetchall())
            c.execute("SELECT kind FROM fp_chat_quests WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            done=[x[0] for x in c.fetchall()]
            definitions=cc.snapshot(c)[1]
            profile,album=profile_data(c,u,items,xp,definitions)
            cal=calendar_state(c,u,last)
            settings=reward_settings(c)
            cal["reward_xp"]=daily_xp(settings,p)
            cal["event"]=settings["event_name"] if settings["event_active"] else ""
            feed=notifications(c,u,cal)
            free=dc.state(c,u)
        quote=bulk_sale_quote(u,((i["id"],i["price"],i["market_price"]) for i in items))
        return dict(bulk_sale=quote,free_case=free,profile=profile,album=album,calendar=cal,notifications=feed,xp=xp,premium=p,keys=keys,items=items,claims=claims,catalog=cc.active_catalog(definitions),labels=cc.labels(definitions),case_events={t:{"start":d["start"],"end":d["end"],"active":cc.is_open(d)} for t,d in definitions.items() if d["start"] is not None},quests=quests,counts=counts,done=done,last=str(last),rewards=[[reward(l,False),reward(l,True)] for l in range(1,51)])
    r.case_admin_read=case_admin_read
    r.case_admin_save=case_admin_save
    r.case_definitions=case_definitions
    r.case_art=case_art
    r.winter_initialize=initialize
    r.winter_run_db=run_db
    r.winter_market=market_page
    r.winter_profile=profile_summary
    r.winter_public_profile=public_profile_summary
    r.winter_notifications=notification_summary
    r.winter_state=web_state
    r.winter_mutate=mutate
    return r

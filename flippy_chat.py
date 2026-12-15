"""Chat-only Flippy Pass. Separate from the existing Web App."""
import os
import json
import random
import asyncio
from aiogram.exceptions import TelegramAPIError
from pathlib import Path
from contextlib import contextmanager
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

CAT = json.loads(Path(__file__).with_name("flippy_catalog.json").read_text())
TIERS = list(CAT)
LABELS = dict(zip(TIERS, ["⚪ Обычный","🔵 Редкий","🟣 Эпический","🟡 Легендарный","🔴 Секретный","❄️ Зимний"]))
def install(get_db):
    r = Router(name="flippy_chat")
    @contextmanager
    def tx():
        db = get_db()
        try:
            c = db.cursor()
            c.execute("""CREATE TABLE IF NOT EXISTS fp_chat_players(uid BIGINT PRIMARY KEY,xp INTEGER NOT NULL DEFAULT 0,premium BOOLEAN NOT NULL DEFAULT FALSE,last_day DATE);
            CREATE TABLE IF NOT EXISTS fp_chat_keys(uid BIGINT,tier TEXT,n INTEGER NOT NULL DEFAULT 0 CHECK(n>=0),PRIMARY KEY(uid,tier));
            CREATE TABLE IF NOT EXISTS fp_chat_serial(slug TEXT PRIMARY KEY,n BIGINT NOT NULL);
            CREATE TABLE IF NOT EXISTS fp_chat_items(id BIGSERIAL PRIMARY KEY,uid BIGINT,slug TEXT,name TEXT,serial BIGINT,price BIGINT,tier TEXT,sold BOOLEAN DEFAULT FALSE,UNIQUE(slug,serial));
            ALTER TABLE fp_chat_items ADD COLUMN IF NOT EXISTS background TEXT NOT NULL DEFAULT 'Ледяной синий';
            CREATE TABLE IF NOT EXISTS fp_chat_events(uid BIGINT,day DATE,kind TEXT,n INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(uid,day,kind));
            CREATE TABLE IF NOT EXISTS fp_chat_quests(uid BIGINT,day DATE,kind TEXT,PRIMARY KEY(uid,day,kind));
            CREATE TABLE IF NOT EXISTS fp_chat_claims(uid BIGINT,level INTEGER,premium BOOLEAN,PRIMARY KEY(uid,level,premium));""")
            yield c
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    def kb(rows):
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in rows])
    def player(c,u):
        c.execute("INSERT INTO fp_chat_players(uid) VALUES(%s) ON CONFLICT DO NOTHING",(u,))
        c.execute("SELECT xp,premium,last_day FROM fp_chat_players WHERE uid=%s FOR UPDATE",(u,))
        return c.fetchone()
    def key(c,u,t,n=1):
        c.execute("INSERT INTO fp_chat_keys VALUES(%s,%s,%s) ON CONFLICT(uid,tier) DO UPDATE SET n=fp_chat_keys.n+EXCLUDED.n",(u,t,n))
    quests={"daily":("Забрать ключ календаря",1,50,False),"open":("Открыть 1 кейс",1,100,False),"sell":("Продать 1 NFT",1,100,False),"premium_open":("Открыть 3 кейса",3,250,True),"premium_sell":("Продать 2 NFT",2,200,True)}
    def event(c,u,k):
        c.execute("INSERT INTO fp_chat_events VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s,1) ON CONFLICT(uid,day,kind) DO UPDATE SET n=fp_chat_events.n+1",(u,k))
    async def quest_menu(m,u):
        with tx() as c:
            _,p,_=player(c,u)
            c.execute("SELECT kind,n FROM fp_chat_events WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            counts=dict(c.fetchall())
            c.execute("SELECT kind FROM fp_chat_quests WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            claimed={x[0] for x in c.fetchall()}
        lines=["📜 ЗИМНИЕ КВЕСТЫ • сброс 00:00 UTC"]
        rows=[]
        for k,(name,target,xp,paid) in quests.items():
            n=counts.get(k.replace("premium_",""),0)
            status="🔒" if paid and not p else "✅" if k in claimed else "👑" if paid else "❄️"
            lines.append(f"{status} {name} • {min(n,target)}/{target} • +{xp} XP")
            if (p or not paid) and k not in claimed and n>=target: rows.append([(f"Забрать +{xp} XP",f"fp:quest:{k}")])
        await m.answer("\n".join(lines),reply_markup=kb(rows) if rows else None)
    async def gift_card(m,slug,caption,markup):
        for url in (f"https://nft.fragment.com/gift/{slug}-1.medium.jpg",f"https://nft.fragment.com/gift/{slug}-1.large.jpg"):
            try:
                await asyncio.wait_for(m.answer_photo(photo=url,caption=caption+"\n🖼 Изображение коллекции • игровой предмет",reply_markup=markup),timeout=12)
                return
            except (TelegramAPIError, asyncio.TimeoutError):
                continue
        await m.answer(caption+"\nИзображение временно недоступно.",reply_markup=markup)
    def money(n): return f"{n:,}".replace(","," ")
    def reward(l,p):
        return (LABELS[TIERS[l//10-1]]+" ×"+str(3 if p else 1)) if l%10==0 else money(l*1000000*(3 if p else 1))+" ¢"
    async def show(m,u,page=0,edit=False):
        with tx() as c:
            xp,p,_=player(c,u)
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
                value=("🔑×"+str(3 if paid else 1)) if l%10==0 else str(l*(3 if paid else 1))+"кк"
                row.append((f"{status}{value}",f"fp:claim:{l}:{int(paid)}"))
            rows.append(row)
        rows.append([("◀",f"fp:page:{max(0,page-1)}"),(f"{page+1}/10","fp:info"),("▶",f"fp:page:{min(9,page+1)}")])
        rows.append([("📜 Квесты","fp:quests"),("👑 Донат-пасс","fp:premium")])
        rows.append([("🔑 Кейсы","fp:cases"),("📅 Календарь","fp:calendar")])
        msg=f"❄️ ФЛИПИ-ПАСС\nУровень {lv}/50 • XP {xp}\n"+"▰"*(lv//5)+"▱"*(10-lv//5)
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
        await m.answer("❄️ Зимний календарь • один ключ в сутки",reply_markup=kb([[("🎁 Забрать ключ","fp:daily")]]))
    @r.message(F.text=="🔑 Кейсы",F.chat.type=="private")
    async def cases(m):
        await case_menu(m,m.from_user.id)
    async def case_menu(m,u):
        with tx() as c:
            c.execute("SELECT tier,n FROM fp_chat_keys WHERE uid=%s",(u,))
            counts=dict(c.fetchall())
        await m.answer("🔑 Коллекционные кейсы",reply_markup=kb([[(f"{LABELS[t]} • {counts.get(t,0)}",f"fp:open:{t}")] for t in TIERS]))
    async def inventory(m,u):
        with tx() as c:
            c.execute("SELECT id,name,serial,price FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC LIMIT 30",(u,))
            items=c.fetchall()
        await m.answer("🎒 Инвентарь"+("" if items else " пуст"),reply_markup=kb([[(f"{n} #{s} • {money(p)}",f"fp:item:{i}")] for i,n,s,p in items]) if items else None)
    @r.message(F.text=="🎒 Инвентарь",F.chat.type=="private")
    async def inv(m): await inventory(m,m.from_user.id)
    @r.message(Command("flippypass_grant"),F.chat.type=="private")
    async def grant(m):
        owner=os.getenv("FLIPPY_OWNER_ID","")
        if str(m.from_user.id)!=owner: return
        parts=m.text.split()
        if len(parts)!=2 or not parts[1].isdigit():
            await m.answer("/flippypass_grant USER_ID"); return
        with tx() as c:
            player(c,int(parts[1]))
            c.execute("UPDATE fp_chat_players SET premium=TRUE WHERE uid=%s",(int(parts[1]),))
        await m.answer("👑 Премиум активирован")
    @r.callback_query(F.data.startswith("fp:"),F.message.chat.type=="private")
    async def action(q):
        u=q.from_user.id
        a=q.data.split(":")
        op=a[1]
        await q.answer()
        if op=="page":
            await show(q.message,u,max(0,min(9,int(a[2]))),edit=True); return
        if op=="info": return
        if op=="cases":
            await case_menu(q.message,u); return
        if op=="calendar":
            await calendar(q.message); return
        if op=="premium":
            contact=os.getenv("FLIPPY_OWNER_USERNAME","")
            await q.message.answer("👑 Донат Флипи-пасс: активация создателем. "+("Контакт: "+contact if contact else "Контакт пока не настроен.")); return
        if op=="inv":
            await inventory(q.message,u); return
        if op=="quests":
            await quest_menu(q.message,u); return
        result=""
        markup=None
        winner=None
        photo_slug=None
        with tx() as c:
            xp,p,last=player(c,u)
            if op=="daily":
                c.execute("UPDATE fp_chat_players SET last_day=(NOW() AT TIME ZONE 'UTC')::date,xp=xp+%s WHERE uid=%s AND (last_day IS NULL OR last_day<(NOW() AT TIME ZONE 'UTC')::date) RETURNING uid",(200 if p else 100,u))
                if c.fetchone():
                    t=random.choices(TIERS,weights=[59,25,10,4.5,.5,1])[0]
                    key(c,u,t)
                    event(c,u,"daily")
                    result="🎁 "+LABELS[t]+" ключ! XP начислен."
                else: result="Сегодня награда уже получена (UTC)."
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
                            c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s",(l*1000000*(3 if premium else 1),u))
                            if c.rowcount!=1: raise RuntimeError("User not registered")
                        result="🎁 Получено: "+reward(l,premium)
            elif op=="open" and a[2] in CAT:
                t=a[2]
                c.execute("UPDATE fp_chat_keys SET n=n-1 WHERE uid=%s AND tier=%s AND n>0 RETURNING n",(u,t))
                if not c.fetchone():
                    result="🔒 Нет ключа этого типа. Получи ключ в календаре или пассе."
                    markup=kb([[("📅 Календарь","fp:calendar"),("❄️ Пасс","fp:page:0")]])
                else:
                    item=random.choices(CAT[t],weights=[i["weight"] for i in CAT[t]])[0]
                    c.execute("INSERT INTO fp_chat_serial VALUES(%s,1) ON CONFLICT(slug) DO UPDATE SET n=fp_chat_serial.n+1 RETURNING n",(item["slug"],))
                    serial=c.fetchone()[0]
                    bg=random.choice(["Ледяной синий","Северное сияние","Снежный белый","Рубиновый","Полярная ночь","Золотой"])
                    c.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id",(u,item["slug"],item["name"],serial,item["price"],t,bg))
                    i=c.fetchone()[0]
                    event(c,u,"open")
                    winner=(t,item["name"])
                    photo_slug=item["slug"]
                    result=f"🎁 {item['name']} #{serial}\nРедкость: {LABELS[t]}\nФон: {bg}\nЦена: {money(item['price'])} ¢"
                    markup=kb([[("💰 Продать",f"fp:sell:{i}")],[("🎒 Инвентарь","fp:inv")]])
            elif op in ("item","sell"):
                i=int(a[2])
                if op=="sell":
                    c.execute("UPDATE fp_chat_items SET sold=TRUE WHERE id=%s AND uid=%s AND NOT sold RETURNING price",(i,u))
                    row=c.fetchone()
                    if row:
                        c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s",(row[0],u))
                        if c.rowcount!=1: raise RuntimeError("User not registered")
                        event(c,u,"sell")
                        result="Продано за "+money(row[0])+" ¢"
                    else: result="Предмет недоступен"
                else:
                    c.execute("SELECT name,serial,price,tier,background,slug FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold",(i,u))
                    row=c.fetchone()
                    if row:
                        photo_slug=row[5]
                        result=f"{row[0]} #{row[1]}\n{LABELS[row[3]]}\nФон: {row[4]}\nЦена: {money(row[2])} ¢"
                        markup=kb([[("💰 Продать",f"fp:sell:{i}")]])
                    else: result="Предмет недоступен"
        if winner:
            t,name=winner
            try:
                spin=await q.message.answer("❄️ Открываем кейс…")
                for j,delay in enumerate([0.8,1.0,1.2,1.5]):
                    await asyncio.sleep(delay)
                    names=[random.choice(CAT[t])["name"] for _ in range(3)]
                    if j==3: names[1]=name
                    await spin.edit_text(f"❄️ ЗИМНЯЯ РУЛЕТКА • {j+1}/4\n╭──────────────╮\n   {names[0]}\n▶ {names[1]} ◀\n   {names[2]}\n╰──────────────╯")
                await asyncio.sleep(0.7)
                await spin.edit_text("🎉 Рулетка завершена!\n▶ "+name+" ◀")
            except TelegramAPIError:
                pass
        if photo_slug:
            await gift_card(q.message,photo_slug,("🎉 ВЫИГРЫШ!\n\n" if winner else "")+result,markup)
        elif result: await q.message.answer(result,reply_markup=markup)
    return r

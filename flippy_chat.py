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
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
class GiftFlow(StatesGroup):
    recipient=State()
    number=State()
    confirm=State()
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

CAT = json.loads(Path(__file__).with_name("flippy_catalog.json").read_text())
TIERS = list(CAT)
LABELS = dict(zip(TIERS, ["⚪ Обычный","🔵 Редкий","🟣 Эпический","🟡 Легендарный","🔴 Секретный","❄️ Зимний"]))
def record_progress(c,u,k,amount):
    c.execute("CREATE TABLE IF NOT EXISTS fp_chat_events(uid BIGINT,day DATE,kind TEXT,n BIGINT NOT NULL DEFAULT 0,PRIMARY KEY(uid,day,kind))")
    c.execute("INSERT INTO fp_chat_events VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s,%s) ON CONFLICT(uid,day,kind) DO UPDATE SET n=fp_chat_events.n+EXCLUDED.n",(u,k,amount))

def install(get_db,admin_ids=()):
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
            CREATE TABLE IF NOT EXISTS fp_chat_events(uid BIGINT,day DATE,kind TEXT,n BIGINT NOT NULL DEFAULT 0,PRIMARY KEY(uid,day,kind));
            ALTER TABLE fp_chat_events ALTER COLUMN n TYPE BIGINT;
            CREATE TABLE IF NOT EXISTS fp_chat_calendar(uid BIGINT,day DATE,PRIMARY KEY(uid,day));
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
    quests={"rare_drop":("Выбить редкий NFT или выше",1,150,False),"premium_rare_drop":("Выбить 2 редких NFT или выше",2,300,True),"bank":("Вложить в банк 10 млн",10000000,100,False),"transfer":("Перевести игрокам 5 млн",5000000,100,False),"premium_bank":("Вложить в банк 100 млн",100000000,250,True),"premium_transfer":("Перевести игрокам 50 млн",50000000,250,True),"daily":("Забрать ключ календаря",1,50,False),"open":("Открыть 1 кейс",1,100,False),"sell":("Продать 1 NFT",1,100,False),"premium_open":("Открыть 3 кейса",3,250,True),"premium_sell":("Продать 2 NFT",2,200,True)}
    def event(c,u,k):
        c.execute("INSERT INTO fp_chat_events VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,%s,1) ON CONFLICT(uid,day,kind) DO UPDATE SET n=fp_chat_events.n+1",(u,k))
    milestones={5:150,15:250,25:350,35:450,45:550}
    async def quest_menu(m,u):
        with tx() as c:
            xp,p,_=player(c,u)
            c.execute("SELECT kind FROM fp_chat_quests WHERE uid=%s AND day=DATE '1970-01-01'",(u,))
            season_claimed={x[0] for x in c.fetchall()}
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
        lines.append("\n🏆 Сезонные задания")
        for l,bonus in milestones.items():
            done=f"level_{l}" in season_claimed
            lines.append(f"{'✅' if done else '🎁' if xp>=l*100 else '🔒'} Достичь уровня {l} • +{bonus} XP")
            if not done and xp>=l*100: rows.append([(f"Уровень {l}: +{bonus} XP",f"fp:milestone:{l}")])
        await m.answer("\n".join(lines),reply_markup=kb(rows) if rows else None)
    photo_cache={}
    async def gift_card(m,slug,caption,markup):
        import aiohttp
        from html.parser import HTMLParser
        from urllib.parse import urlparse
        from aiogram.types import BufferedInputFile
        class Preview(HTMLParser):
            url=None
            def handle_starttag(self,tag,attrs):
                d=dict(attrs)
                if tag=="meta" and d.get("property")=="og:image":
                    self.url=d.get("content")
        label=caption+"\n🖼 Изображение коллекции • игровой предмет"
        if slug in photo_cache:
            try:
                await m.answer_photo(photo_cache[slug],caption=label,reply_markup=markup)
                return
            except TelegramAPIError:
                photo_cache.pop(slug,None)
        urls=[f"https://nft.fragment.com/gift/{slug}-1.medium.jpg",f"https://nft.fragment.com/gift/{slug}-1.large.jpg"]
        names={i["slug"]:i["name"] for group in CAT.values() for i in group}
        import re
        short=re.sub(r"[^a-z_]", "", names.get(slug,slug).lower().replace(" ","_"))
        urls.extend([f"https://fragment.com/file/gifts/{slug}/thumb.webp",f"https://cdn.jsdelivr.net/gh/ssamy2/TG_Photos@main/webp/by_name/{short}.webp"])
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as session:
                try:
                    async with session.get(f"https://t.me/nft/{slug}-1") as response:
                        if response.status==200:
                            parser=Preview()
                            parser.feed(await response.text())
                            if parser.url and urlparse(parser.url).scheme=="https" and urlparse(parser.url).hostname=="nft.fragment.com" and slug+"-1." in urlparse(parser.url).path.lower():
                                urls.insert(0,parser.url)
                except (aiohttp.ClientError,asyncio.TimeoutError):
                    pass
                for url in dict.fromkeys(urls):
                    try:
                        async with session.get(url) as response:
                            if response.status!=200 or not response.content_type.startswith("image/"):
                                continue
                            data=bytearray()
                            async for chunk in response.content.iter_chunked(65536):
                                data.extend(chunk)
                                if len(data)>10000000: break
                            if not data or len(data)>10000000: continue
                            data=bytes(data)
                            from PIL import Image
                            from io import BytesIO
                            try:
                                with Image.open(BytesIO(data)) as img:
                                    img.verify()
                                with Image.open(BytesIO(data)) as img:
                                    img.load()
                                    rgba=img.convert("RGBA")
                                    canvas=Image.new("RGB",rgba.size,(235,240,248))
                                    canvas.paste(rgba,mask=rgba.getchannel("A"))
                                    out=BytesIO()
                                    canvas.save(out,format="JPEG",quality=95)
                                    data=out.getvalue()
                            except (OSError,ValueError):
                                continue
                        sent=await m.answer_photo(BufferedInputFile(data,filename=slug+".jpg"),caption=label,reply_markup=markup)
                        if sent.photo: photo_cache[slug]=sent.photo[-1].file_id
                        return
                    except (aiohttp.ClientError,asyncio.TimeoutError,TelegramAPIError):
                        continue
        except (aiohttp.ClientError,asyncio.TimeoutError):
            pass
        await m.answer(caption+"\nИзображение коллекции временно недоступно.",reply_markup=markup)
    def money(n): return f"{n:,}".replace(","," ")
    def cash(l,p): return (1+((l-1)*44)//48)*1000000000
    def reward(l,p):
        return (LABELS[TIERS[l//10-1]]+" ×"+str(3 if p else 1)) if l%10==0 else money(cash(l,p))+" ¢"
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
                value=("🔑×"+str(3 if paid else 1)) if l%10==0 else str(cash(l,paid)//1000000000)+"ккк"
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
        await calendar_view(m,m.from_user.id)
    async def calendar_view(m,u):
        import calendar as cal
        from datetime import datetime,timezone
        now=datetime.now(timezone.utc).date()
        with tx() as c:
            c.execute("SELECT day FROM fp_chat_calendar WHERE uid=%s ORDER BY day",(u,))
            days=set(range(1,len(c.fetchall())+1))
            _,_,last=player(c,u)
            next_day=len(days)+1 if last!=now else 0
        rows=[]
        for start in range(1,32,5):
            rows.append([(f"{d}"+("✅" if d in days else "🎁" if d==next_day else "🔒"),"fp:daily" if d==next_day else "fp:info") for d in range(start,min(start+5,32))])
        await m.answer(f"❄️ ЗИМНИЙ КАЛЕНДАРЬ • 31 день\n🎁 Сегодня • ✅ Получено • 🔒 Закрыто\nОдин случайный ключ в день (UTC).",reply_markup=kb(rows))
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
            c.execute("SELECT id,name,serial,price FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC",(u,))
            items=c.fetchall()
        await m.answer("🎒 Инвентарь"+("" if items else " пуст"),reply_markup=kb([[(f"{j}. {n} #{s} • {money(p)}",f"fp:item:{i}")] for j,(i,n,s,p) in enumerate(items[:90],1)]+[[("🎁 Подарить NFT","fp:gift")]]) if items else None)
    @r.message(F.text=="🎒 Инвентарь",F.chat.type=="private")
    async def inv(m): await inventory(m,m.from_user.id)
    def drop_text(t,total,left):
        return f"🎁 РАЗДАЧА КЛЮЧЕЙ!\n🔑 Тип: {LABELS[t]}\n📦 Осталось: {left} из {total}\n👤 Один ключ на игрока." + ("\n✅ Раздача завершена." if not left else "")
    @r.message(Command("keydrop"))
    async def keydrop(m):
        if not m.from_user or m.from_user.id not in admin_ids: return
        p=m.text.split()
        if len(p)!=3 or p[1].lower() not in CAT or not p[2].isascii() or not p[2].isdigit() or len(p[2])>5 or not 1<=int(p[2])<=10000:
            await m.answer("Формат: /keydrop legendary 100\nТипы: "+", ".join(TIERS)); return
        t,total=p[1].lower(),int(p[2])
        with tx() as c:
            c.execute("CREATE TABLE IF NOT EXISTS fp_keydrops(id BIGSERIAL PRIMARY KEY,tier TEXT NOT NULL,total INTEGER NOT NULL,remaining INTEGER NOT NULL,chat_id BIGINT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS fp_keydrop_claims(drop_id BIGINT REFERENCES fp_keydrops(id),uid BIGINT,PRIMARY KEY(drop_id,uid))")
            c.execute("INSERT INTO fp_keydrops(tier,total,remaining,chat_id) VALUES(%s,%s,%s,%s) RETURNING id",(t,total,total,m.chat.id))
            d=c.fetchone()[0]
        await m.answer(drop_text(t,total,total),reply_markup=kb([[("🔑 Забрать ключ",f"keydrop:{d}")]]))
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
                c.execute("SELECT 1 FROM fp_keydrop_claims WHERE drop_id=%s AND uid=%s",(d,u))
                if c.fetchone(): status="Вы уже получили ключ."
                elif not left: status="Все ключи разобраны."
                else:
                    c.execute("SELECT 1 FROM users WHERE user_id=%s",(u,))
                    if not c.fetchone(): status="Сначала зарегистрируйтесь через /start в личке бота."
                    else:
                        c.execute("INSERT INTO fp_keydrop_claims VALUES(%s,%s)",(d,u))
                        key(c,u,t)
                        c.execute("UPDATE fp_keydrops SET remaining=remaining-1 WHERE id=%s",(d,))
                        left-=1
                        status="✅ Получен ключ: "+LABELS[t]
        await q.answer(status,show_alert=True)
        if row:
            try:
                await q.message.edit_text(drop_text(t,total,left),reply_markup=kb([[("🔑 Забрать ключ",f"keydrop:{d}")]]) if left else None)
            except TelegramAPIError:
                pass
    @r.message(Command("fpkeys"),F.chat.type=="private")
    async def admin_keys(m):
        if m.from_user.id not in admin_ids: return
        parts=m.text.split()
        if len(parts)!=4 or parts[2] not in CAT or not parts[3].isdigit() or not 1<=int(parts[3])<=10000:
            await m.answer("Формат: /fpkeys @username common 5\nТипы: "+", ".join(TIERS)); return
        target=parts[1].lstrip("@")
        with tx() as c:
            if target.isdigit(): c.execute("SELECT user_id FROM users WHERE user_id=%s",(int(target),))
            else: c.execute("SELECT user_id FROM users WHERE LOWER(username)=LOWER(%s)",(target,))
            row=c.fetchone()
            if row: key(c,row[0],parts[2],int(parts[3]))
        await m.answer("✅ Ключи выданы: "+LABELS[parts[2]]+" ×"+parts[3] if row else "Игрок не найден")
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
            c.execute("SELECT id,name,serial FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC",(m.from_user.id,))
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
            c.execute("SELECT name,serial FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold",(i,m.from_user.id))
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
                c.execute("UPDATE fp_chat_items SET uid=%s WHERE id=%s AND uid=%s AND NOT sold RETURNING name,serial,price,tier,background,slug",(d["target"],d["item"],u))
                row=c.fetchone()
        if not row:
            await q.message.edit_text("Передача не выполнена: NFT или получатель недоступен."); return
        await q.message.edit_text(f"NFT {row[0]} #{row[1]} подарен @{d['target_name']}.")
        class Recipient:
            async def answer_photo(self,*args,**kwargs): return await q.bot.send_photo(d["target"],*args,**kwargs)
            async def answer(self,*args,**kwargs): return await q.bot.send_message(d["target"],*args,**kwargs)
        try:
            await gift_card(Recipient(),row[5],f"🎁 Вам подарили NFT!\nОт: {q.from_user.full_name}\n{row[0]} #{row[1]}\n{LABELS[row[3]]}\nФон: {row[4]}\nЦена: {money(row[2])} ¢\nЭтот NFT добавлен в ваш инвентарь.",None)
        except TelegramAPIError:
            await q.message.answer("NFT передан, но уведомление получателю не доставлено.")
    @r.callback_query(F.data.startswith("fp:"),F.message.chat.type=="private")
    async def action(q):
        u=q.from_user.id
        a=q.data.split(":")
        op=a[1]
        await q.answer()
        if op=="page":
            await show(q.message,u,max(0,min(9,int(a[2]))),edit=True); return
        if op=="admin_keys":
            if u in admin_ids: await q.message.answer("🔑 Выдача ключей\n/fpkeys @username common 5\nТипы: "+", ".join(TIERS))
            return
        if op=="info": return
        if op=="cases":
            await case_menu(q.message,u); return
        if op=="calendar":
            await calendar_view(q.message,u); return
        if op=="premium":
            contact=os.getenv("FLIPPY_OWNER_USERNAME","")
            await q.message.answer("👑 Для покупки донат-пасса напишите @shaptes в личные сообщения.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💬 Купить донат-пасс",url="https://t.me/shaptes")]])); return
        if op=="inv":
            await inventory(q.message,u); return
        if op=="quests":
            await quest_menu(q.message,u); return
        result=""
        markup=None
        winner=None
        photo_slug=None
        result,markup,winner,photo_slug=mutate(u,a)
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
    def mutate(u,a):
        op=a[1]
        result=""
        markup=None
        winner=None
        photo_slug=None
        with tx() as c:
            xp,p,last=player(c,u)
            if op=="daily":
                c.execute("SELECT COUNT(*) FROM fp_chat_calendar WHERE uid=%s",(u,))
                if c.fetchone()[0]>=31: return "Все 31 награда получены",None,None,None
                c.execute("UPDATE fp_chat_players SET last_day=(NOW() AT TIME ZONE 'UTC')::date,xp=xp+%s WHERE uid=%s AND (last_day IS NULL OR last_day<(NOW() AT TIME ZONE 'UTC')::date) RETURNING uid",(200 if p else 100,u))
                if c.fetchone():
                    t=random.choices(TIERS,weights=[59,25,10,4.5,.5,1])[0]
                    key(c,u,t)
                    c.execute("INSERT INTO fp_chat_calendar VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date) ON CONFLICT DO NOTHING",(u,))
                    event(c,u,"daily")
                    result="🎁 "+LABELS[t]+" ключ! XP начислен."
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
                    if t!="common": event(c,u,"rare_drop")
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
        return result,markup,winner,photo_slug
    def web_state(u):
        with tx() as c:
            xp,p,last=player(c,u)
            c.execute("SELECT tier,n FROM fp_chat_keys WHERE uid=%s",(u,))
            keys=dict(c.fetchall())
            c.execute("SELECT id,slug,name,serial,price,tier,background FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC",(u,))
            items=[dict(zip(("id","slug","name","serial","price","tier","background"),row)) for row in c.fetchall()]
            c.execute("SELECT level,premium FROM fp_chat_claims WHERE uid=%s",(u,))
            claims=c.fetchall()
            c.execute("SELECT kind,n FROM fp_chat_events WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            counts=dict(c.fetchall())
            c.execute("SELECT kind FROM fp_chat_quests WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date",(u,))
            done=[x[0] for x in c.fetchall()]
        return dict(xp=xp,premium=p,keys=keys,items=items,claims=claims,catalog=CAT,labels=LABELS,quests=quests,counts=counts,done=done,last=str(last),rewards=[[reward(l,False),reward(l,True)] for l in range(1,51)])
    r.winter_state=web_state
    r.winter_mutate=mutate
    return r

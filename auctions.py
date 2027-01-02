"""Telegram-only auctions. A leading bid is debited and held by the lot."""
import asyncio
import json
import logging

from aiogram import F
from aiogram.exceptions import TelegramBadRequest, TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BufferedInputFile
from aiogram.fsm.state import State, StatesGroup

import case_catalog as cc
import limited_nft
import season
import tg_core as tg
import winter_plus as wp
from economy_limits import MIN_NFT_PRICE
from collectibles import parse_price, MAX_PRICE

SCHEMA = """
CREATE TABLE IF NOT EXISTS fp_auction_lots(
 id bigserial PRIMARY KEY, seller bigint NOT NULL, gift jsonb NOT NULL,
 start_price bigint NOT NULL CHECK(start_price>0), step bigint NOT NULL CHECK(step>0),
 ends timestamptz NOT NULL, leader bigint, amount bigint NOT NULL DEFAULT 0,
 status text NOT NULL DEFAULT 'active', delivered bigint,
 CHECK((leader IS NULL AND amount=0) OR (leader IS NOT NULL AND amount>=start_price AND leader<>seller)));
CREATE INDEX IF NOT EXISTS fp_auction_due ON fp_auction_lots(ends,id) WHERE status='active';
CREATE TABLE IF NOT EXISTS fp_auction_bids(
 lot bigint REFERENCES fp_auction_lots(id), bidder bigint NOT NULL, amount bigint NOT NULL,
 placed timestamptz DEFAULT clock_timestamp(), PRIMARY KEY(lot,amount));
CREATE TABLE IF NOT EXISTS fp_auction_notices(
 lot bigint REFERENCES fp_auction_lots(id) ON DELETE CASCADE, uid bigint NOT NULL,
 due timestamptz NOT NULL DEFAULT now(), tries integer NOT NULL DEFAULT 0,
 PRIMARY KEY(lot,uid));
CREATE INDEX IF NOT EXISTS fp_auction_notice_due ON fp_auction_notices(due,lot,uid);
ALTER TABLE fp_auction_notices ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_auction_lots ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_auction_bids ENABLE ROW LEVEL SECURITY;
"""
BACK = [[("‹ Все аукционы","auc:list:0")]]
PAGE = 8


def ensure(ok, message="Откройте список заново."):
    if not ok:
        raise ValueError(message)


def groups(c):
    data=season.gift_catalog(cc.snapshot(c)[1])
    data["exclusive"]=dict(label="Лимитные • Black Edition",items=limited_nft.catalog())
    return data


def inventory(c,u,index=None,page=0):
    sql="""SELECT id,slug,name,serial,price,tier,background FROM fp_chat_items
           WHERE uid=%s AND NOT sold AND NOT locked AND market_price IS NULL """
    if index is not None:
        c.execute(sql+"AND id=%s",(u,index))
    else:
        c.execute(sql+"ORDER BY id DESC LIMIT 9 OFFSET %s",(u,page*PAGE))
    return [dict(zip(("id","slug","name","serial","price","tier","background"),row)) for row in c.fetchall()]


def publish(c,u,token,owner):
    ensure(owner(u),"Только для владельца.")
    draft=tg.take(c,u,"auction",token)
    ensure(draft,"Подтверждение уже использовано или устарело.")
    g,start,step,minutes=draft
    ensure(start>=MIN_NFT_PRICE,"Начальная цена от 1 млн ¢.")
    c.execute("""INSERT INTO fp_auction_lots(seller,gift,start_price,step,ends)
              VALUES(%s,%s,%s,%s,clock_timestamp()+%s*interval '1 minute') RETURNING id""",
              (u,json.dumps(g),start,step,minutes))
    lot=c.fetchone()[0]
    if "id" in g:
        # Negative IDs are reserved for escrow. All existing item actions check uid.
        c.execute("""UPDATE fp_chat_items SET uid=%s WHERE id=%s AND uid=%s AND NOT sold
                  AND NOT locked AND market_price IS NULL AND price=%s RETURNING id""",
                  (-lot,g["id"],u,g["price"]))
        ensure(c.fetchone(),"NFT недоступен. Проверьте инвентарь и блокировку.")
        c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=%s",(u,g["id"]))
    c.execute("""INSERT INTO fp_auction_notices(lot,uid)
                 SELECT %s,user_id FROM users WHERE user_id>0 AND user_id<>%s
                 AND coalesce(banned,0)=0 ON CONFLICT DO NOTHING""",(lot,u))
    return lot


def read(c,lot,lock=False):
    c.execute("""SELECT seller,gift,start_price,step,leader,amount,ends,status
              FROM fp_auction_lots WHERE id=%s"""+(" FOR UPDATE" if lock else ""),(lot,))
    row=c.fetchone()
    ensure(row,"Лот не найден.")
    return row


def bid(c,u,lot,price):
    seller,g,start,step,leader,amount,ends,status=read(c,lot,True)
    ensure(status=="active" and u not in (seller,leader),"Ставка недоступна.")
    minimum=amount+step if leader else start
    ensure(minimum<=MAX_PRICE,"Достигнут предел ставок.")
    ensure(type(price) is int and minimum<=price<=MAX_PRICE,
           f"Цена изменилась. Минимальная ставка сейчас · ¢ {tg.fmt(minimum)}. Деньги не списаны.")
    c.execute("SELECT user_id FROM users WHERE user_id IN (%s,%s) ORDER BY user_id FOR UPDATE",(u,leader))
    ensure(len(c.fetchall())==(2 if leader else 1))
    if "id" in g:
        error=tg.restricted_transfer(c,u,seller)
        ensure(not error,error)
    c.execute("SELECT clock_timestamp()<%s",(ends,))
    ensure(c.fetchone()[0],"Торги завершены.")
    c.execute("""UPDATE users SET balance=balance-%s WHERE user_id=%s AND balance>=%s
              AND coalesce(banned,0)=0 RETURNING balance""",(price,u,price))
    ensure(c.fetchone(),"Недостаточно средств или аккаунт недоступен.")
    if leader:
        c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s",(amount,leader))
        tg.mail(c,leader,f"🔨 Лот №{lot} · вашу ставку перебили. Возвращено {tg.fmt(amount)} ¢.")
    c.execute("INSERT INTO fp_auction_bids(lot,bidder,amount) VALUES(%s,%s,%s)",(lot,u,price))
    c.execute("UPDATE fp_auction_lots SET leader=%s,amount=%s WHERE id=%s",(u,price,lot))


def finish(c,lot,cancel_by=None):
    seller,g,start,step,leader,amount,ends,status=read(c,lot,True)
    if status!="active":return False
    c.execute("SELECT clock_timestamp()>=%s",(ends,))
    due=c.fetchone()[0]
    if cancel_by is not None:
        ensure(cancel_by==seller and not leader and not due,"Снять можно только свой лот без ставок.")
    elif not due:return False
    recipient=leader or seller
    delivered=None
    if "id" in g:
        c.execute("UPDATE fp_chat_items SET uid=%s WHERE id=%s AND uid=%s AND NOT sold RETURNING id",
                  (recipient,g["id"],-lot))
        ensure(c.fetchone(),"Не найден зарезервированный NFT.")
        delivered=g["id"]
        if leader:
            c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s RETURNING user_id",(amount,seller))
            ensure(c.fetchone())
    elif leader:
        # Catalog lots are issued by the game. No user receives the purchase price.
        g=wp.mint(c,leader,g)
        delivered=g["id"]
    status="sold" if leader else "cancelled" if cancel_by else "expired"
    c.execute("UPDATE fp_auction_lots SET status=%s,delivered=%s WHERE id=%s",(status,delivered,lot))
    c.execute("DELETE FROM fp_auction_notices WHERE lot=%s",(lot,))
    note=f"🔨 Лот №{lot} · "+g["name"]
    if leader:
        tg.mail(c,leader,f"🏆 Вы выиграли лот №{lot} за {tg.fmt(amount)} ¢.\n"+season.desc(g))
        note+=f" · продан за {tg.fmt(amount)} ¢."
    else:note+=" · закрыт без ставок."
    tg.mail(c,seller,note)
    return True


def settle(db):
    with tg.transaction(db) as c:
        c.execute("""SELECT id FROM fp_auction_lots WHERE status='active' AND ends<=now()
                  ORDER BY ends,id LIMIT 8 FOR UPDATE SKIP LOCKED""")
        for (lot,) in c.fetchall():
            c.execute("SAVEPOINT closing")
            try:finish(c,lot)
            except Exception:
                c.execute("ROLLBACK TO SAVEPOINT closing")
                logging.exception("Auction settlement failed for %s",lot)
            c.execute("RELEASE SAVEPOINT closing")


async def monitor(db,run):
    while True:
        try:await run(settle,db)
        except Exception:logging.exception("Auction monitor")
        await asyncio.sleep(8)


def reserve_announcements(db):
    """Lease a short batch. Only the publish transaction creates recipients."""
    with tg.transaction(db) as c:
        c.execute("""SELECT q.lot FROM fp_auction_notices q
            JOIN fp_auction_lots a ON a.id=q.lot
            WHERE q.due<=now() AND a.status='active' AND a.ends>now()
            ORDER BY q.due,q.lot,q.uid LIMIT 1 FOR UPDATE OF q SKIP LOCKED""")
        row=c.fetchone()
        if not row:return None
        lot=row[0]
        c.execute("""WITH batch AS (
            SELECT uid FROM fp_auction_notices WHERE lot=%s AND due<=now()
            ORDER BY due,uid LIMIT 10 FOR UPDATE SKIP LOCKED)
            UPDATE fp_auction_notices q SET due=now()+interval '2 minutes',tries=tries+1
            FROM batch WHERE q.lot=%s AND q.uid=batch.uid RETURNING q.uid,q.tries""",(lot,lot))
        return lot,c.fetchall()


def notice_data(db,lot,ids):
    with tg.transaction(db) as c:
        seller,g,start,step,leader,amount,ends,status=read(c,lot)
        c.execute("SELECT EXTRACT(epoch FROM %s-clock_timestamp())",(ends,))
        left=float(c.fetchone()[0])
        if status!="active" or left<=0:return None
        c.execute("SELECT user_id FROM users WHERE user_id=ANY(%s) AND coalesce(banned,0)=0",(ids,))
        allowed={uid for uid, in c.fetchall()}
    price=amount+step if leader else start
    model=g["name"]
    if "id" in g:
        model+=f" #{g['serial']}\nФон · {g['background']}"
    else:
        model+="\nНовый номер получит победитель"
        bg=season.model_background(g["slug"],"Чёрный" if g.get("limited") else "Радужный" if g.get("rainbow") else "случайный")
        model+="\nФон · "+bg
    lines=[f"🔨 FLIPE • НОВЫЙ АУКЦИОН №{lot}","",f"🎁 {model}",
           f"Стоимость NFT · {tg.fmt(g['price'])} ¢","",
           f"Старт · {tg.fmt(start)} ¢",f"Шаг · {tg.fmt(step)} ¢"]
    if leader:lines.append(f"Лучшая ставка · {tg.fmt(amount)} ¢")
    lines.extend([f"Минимальная ставка · {tg.fmt(price)} ¢" if price<=MAX_PRICE else "Достигнут предел ставок",
                  f"⏳ Осталось при отправке · {tg.clock(left)}",
                  f"🏁 Конец · {tg.local_time(ends)}:{ends.second:02d} (UTC+6)","",
                  "Открой лот, выбери минимальную ставку или «Своя сумма» и подтверди. Вводи полную сумму ставки.",
                  "Сумма спишется сразу. Если ставку перебьют, деньги вернутся автоматически.",
                  "В конце торгов NFT получит игрок с наибольшей ставкой."])
    return g,"\n".join(lines),allowed,left


def complete_announcements(db,lot,done,retry,delay):
    with tg.transaction(db) as c:
        if done:
            c.execute("DELETE FROM fp_auction_notices WHERE lot=%s AND uid=ANY(%s)",(lot,done))
        if retry:
            c.execute("""UPDATE fp_auction_notices SET due=now()+%s*interval '1 second'
                         WHERE lot=%s AND uid=ANY(%s)""",(delay,lot,retry))


def notice_image(case_art,g):
    from cosmetic_style import collectible_traits,normalize_art,render_card
    data=case_art(g["slug"])
    if not data:return None
    traits=collectible_traits(g["slug"],g["serial"],g["background"]) if "id" in g else None
    return render_card(normalize_art(data),traits)


async def announce_batch(db,run,bot,case_art,cache):
    batch=await run(reserve_announcements,db)
    if not batch:return 2
    lot,entries=batch
    ids=[uid for uid,_ in entries]
    data=await run(notice_data,db,lot,ids)
    if not data:return 0
    g,text,allowed,left=data
    loop=asyncio.get_running_loop()
    deadline=loop.time()+left
    if lot not in cache:
        if len(cache)>=24:cache.pop(next(iter(cache)))
        try:cache[lot]=await run(notice_image,case_art,g)
        except Exception:
            logging.exception("Auction preview unavailable for lot %s",lot)
            cache[lot]=None
        data=await run(notice_data,db,lot,ids)
        if not data:return 0
        _,text,allowed,left=data
    markup=tg.kb([[("🔨 Открыть лот",f"auc:view:{lot}")]])
    done,retry=[],[]
    delay=5
    pause=0
    for i,(uid,tries) in enumerate(entries):
        if loop.time()>=deadline:break
        if uid not in allowed:
            done.append(uid)
            continue
        try:
            photo=cache[lot]
            if photo:
                try:
                    src=BufferedInputFile(photo,filename="lot.jpg") if isinstance(photo,bytes) else photo
                    sent=await bot.send_photo(uid,src,caption=text,reply_markup=markup,parse_mode=None,request_timeout=6)
                    if sent and sent.photo:cache[lot]=sent.photo[-1].file_id
                except TelegramBadRequest as exc:
                    if "chat not found" in str(exc).lower():raise
                    cache[lot]=photo=None
            if not photo:
                await bot.send_message(uid,text,reply_markup=markup,parse_mode=None,request_timeout=6)
            done.append(uid)
        except TelegramRetryAfter as exc:
            pause=delay=max(1,exc.retry_after+1)
            retry.extend(ids[i:])
            break
        except (TelegramForbiddenError,TelegramBadRequest):
            done.append(uid)
        except (TelegramAPIError,TimeoutError,OSError):
            (retry if tries<5 else done).append(uid)
        await asyncio.sleep(.06)
    await run(complete_announcements,db,lot,done,retry,delay)
    return pause


async def announce(db,run,bot,case_art):
    cache={}
    while True:
        try:pause=await announce_batch(db,run,bot,case_art,cache)
        except Exception:
            logging.exception("Auction broadcast failed")
            pause=5
        await asyncio.sleep(pause)


def pages(rows,items,page,prefix):
    line=[]
    if page:line.append(("‹",prefix+str(page-1)))
    if len(items)>PAGE:line.append(("›",prefix+str(page+1)))
    if line:rows.append(line)


def details(c,u,lot,owner):
    seller,g,start,step,leader,amount,ends,status=read(c,lot)
    c.execute("SELECT EXTRACT(epoch FROM %s-clock_timestamp())",(ends,))
    left=float(c.fetchone()[0])
    text=f"🔨 ЛОТ №{lot}\n\n"+(season.desc(g) if "id" in g else g["name"]+" · новый экземпляр · "+tg.fmt(g["price"])+" ¢")
    text+=f"\nСтарт · {tg.fmt(start)} ¢\nШаг · {tg.fmt(step)} ¢\n"
    text+=("Ставка · "+tg.fmt(amount)+" ¢" if leader else "Ставок пока нет")
    if status!="active" or left<=0:return text+"\nТорги завершены",BACK
    text+="\nОсталось · "+tg.clock(left)+"\nДо "+tg.local_time(ends)+" (UTC+6)"
    price=amount+step if leader else start
    rows=[]
    if u==leader:text+="\n🟢 Ваша ставка лидирует"
    elif u!=seller and price<=MAX_PRICE:
        rows.append([(f"Ставка {tg.fmt(price)} ¢",f"auc:ask:{lot}:{price}")])
        if price<MAX_PRICE:rows.append([("✏️ Своя сумма",f"auc:custom:{lot}")])
    elif price>MAX_PRICE:text+="\nДостигнут предел ставок."
    elif u==seller and not leader and owner(u):rows.append([("Снять лот",f"auc:remove:{lot}")])
    return text,rows+[[("Обновить",f"auc:view:{lot}")]]+BACK


def preview_bid(c,u,lot,balance,op,value=None):
    seller,g,start,step,leader,amount,ends,status=read(c,lot)
    c.execute("SELECT clock_timestamp()<%s",(ends,))
    ensure(status=="active" and c.fetchone()[0],"Торги завершены.")
    ensure(u!=seller,"Нельзя ставить на свой лот.")
    ensure(u!=leader,"Ваша ставка уже лидирует.")
    minimum=amount+step if leader else start
    ensure(minimum<=MAX_PRICE,"Достигнут предел ставок.")
    ensure(balance>=minimum,f"Недостаточно средств. Минимальная ставка · ¢ {tg.fmt(minimum)}.")
    title=f"🔨 ЛОТ №{lot} · "+g["name"]+(f" #{g['serial']}" if "id" in g else "")
    limit=min(balance,MAX_PRICE)
    price=parse_price(value) if value is not None else None
    if op=="ask" and price!=minimum:
        raise ValueError(f"Ставку перебили. Новый минимум · ¢ {tg.fmt(minimum)}.")
    if not price or not minimum<=price<=limit:
        notice=""
        if value is not None:
            notice="Сумма вне диапазона. Попробуйте ещё раз.\n" if price else "Проверьте сумму и введите её ещё раз.\n"
        return (f"{title}\n\n{notice}Минимум · ¢ {tg.fmt(minimum)}\nМаксимум · ¢ {tg.fmt(limit)}"
                f"\nВаш баланс · {tg.fmt(balance)} ¢\n\nВведите полную ставку, не прибавку. "
                "Можно указать любую сумму в диапазоне, например 250к или 1,5кк."),None
    return (f"{title}\n\nВаша ставка · ¢ {tg.fmt(price)}\nОстанется · {tg.fmt(balance-price)} ¢"
            "\n\nСумма спишется после подтверждения и вернётся, если ставку перебьют."),[
                [("Подтвердить",f"auc:bid:{lot}:{price}"),("Отмена",f"auc:view:{lot}")]]


def screen(db,u,owner,op,*args):
    with tg.transaction(db) as c:
        c.execute("SELECT coalesce(balance,0) FROM users WHERE user_id=%s AND coalesce(banned,0)=0",(u,))
        wallet=c.fetchone()
        ensure(wallet,"Сначала откройте /start.")
        if op in ("custom","ask"):
            return preview_bid(c,u,int(args[0]),wallet[0],op,*args[1:])
        if op=="list":
            p=int(args[0])
            c.execute("""SELECT id,gift,amount,start_price FROM fp_auction_lots WHERE status='active'
                      AND ends>now() ORDER BY ends,id LIMIT 9 OFFSET %s""",(p*PAGE,))
            items=c.fetchall()
            rows=[[(f"№{i} · "+g["name"]+" · "+tg.compact(a or s),f"auc:view:{i}")] for i,g,a,s in items[:PAGE]]
            pages(rows,items,p,"auc:list:")
            if owner(u):rows.append([("＋ Создать лот","auc:new")])
            return "🔨 FLIPE • АУКЦИОНЫ\n\n"+("Выберите лот" if items else "Активных лотов пока нет."),rows+[[("‹ Кейсы","fp:cases")]]
        if op in ("view","bid","remove","cancel","publish"):
            if op=="publish":lot=publish(c,u,args[0],owner)
            else:lot=int(args[0])
            if op=="bid":bid(c,u,lot,int(args[1]))
            if op in ("remove","cancel"):
                ensure(owner(u))
                if op=="remove":return f"Снять лот №{lot}?",[[("Снять",f"auc:cancel:{lot}"),("Назад",f"auc:view:{lot}")]]
                finish(c,lot,u)
            text,rows=details(c,u,lot,owner)
            if op=="publish":
                c.execute("SELECT count(*) FROM fp_auction_notices WHERE lot=%s",(lot,))
                text+=f"\n\n📣 В очереди на рассылку · {c.fetchone()[0]} игроков"
            return text,rows
        ensure(owner(u),"Только для владельца.")
        if op=="new":
            return "🔨 Новый лот",[[("Из каталога","auc:groups"),("Из инвентаря","auc:bag:0")]]+BACK
        if op=="bag":
            p=int(args[0])
            items=inventory(c,u,page=p)
            rows=[[(g["name"]+" #"+str(g["serial"]),"auc:item:"+str(g["id"]))] for g in items[:PAGE]]
            pages(rows,items,p,"auc:bag:")
            return "Свободные NFT без блокировки"+("" if items else " · пусто"),rows+[[("‹ Назад","auc:new")]]
        if op=="item":
            items=inventory(c,u,int(args[0]))
            ensure(items,"NFT уже недоступен.")
            return items[0],None
        if op=="draft":
            g,start,step,minutes=args
            token=tg.intent(c,u,"auction",args)
            mode=season.desc(g)+"\nNFT будет зарезервирован. Выручка поступит вам." if "id" in g else g["name"]+"\nНовый номер победителю. Ставка списывается в пользу игры."
            return f"🔨 {mode}\n\nСтарт · {tg.fmt(start)} ¢\nШаг · {tg.fmt(step)} ¢\nСрок · {minutes} мин.\n\n📣 После публикации игроки получат объявление в личку.",[[("Опубликовать","auc:publish:"+token)]]+BACK
        if op=="model":
            gift=tg.take(c,u,"model",args[0])
            ensure(gift,"Выберите модель заново.")
            return gift,None
        data=groups(c)
        if op=="groups":
            return "Выберите коллекцию",[[(v["label"],f"auc:models:{k}:0")] for k,v in data.items() if v["items"]]+[[("‹ Назад","auc:new")]]
        k=args[0]
        items=data[k]["items"]
        if op=="models":
            p=int(args[1])
            rows=[[(i["name"],"auc:model:"+tg.intent(c,u,"model",i if k=="exclusive" else season.gift_template(k,i)))] for i in items[p*PAGE:(p+1)*PAGE]]
            pages(rows,items,p,f"auc:models:{k}:")
            return data[k]["label"],rows+[[("‹ Каталог","auc:groups")]]
        raise ValueError("Выберите лот заново.")


class Auction(StatesGroup):
    custom_bid=State()
    amount=State()


def install(dp,db,run,owner):
    async def execute(u,op,*args):
        try:return await run(screen,db,u,owner,op,*args)
        except ValueError as exc:
            rows=[[("‹ К лоту",f"auc:view:{args[0]}")]] if op in ("ask","bid","custom") else BACK
            return str(exc) or "Проверьте параметры.",rows

    @dp.message(F.chat.type=="private",F.text.lower().in_({"аукцион","аукционы","/auction"}))
    async def auction_home(m,state):
        await state.clear()
        text,rows=await execute(m.from_user.id,"list",0)
        await m.answer(text,reply_markup=tg.kb(rows))

    @dp.callback_query(F.message.chat.type=="private",F.data.startswith("auc:"))
    async def auction_action(q,state):
        await q.answer()
        await state.clear()
        _,op,*args=q.data.split(":")
        text,rows=await execute(q.from_user.id,op,*args)
        if q.message.photo and op=="view":
            return await q.message.answer(text,reply_markup=tg.kb(rows))
        if rows is None and op=="custom":
            await state.set_state(Auction.custom_bid)
            await state.update_data(lot=args[0])
            rows=[[("Отмена",f"auc:view:{args[0]}")]]
        elif rows is None:
            await state.set_state(Auction.amount)
            await state.update_data(gift=text)
            text=text["name"]+"\nВведите старт, шаг и длительность в минутах (1–10080).\nНапример, 1кк 100к 60"
            rows=BACK
        try:await q.message.edit_text(text,reply_markup=tg.kb(rows))
        except TelegramBadRequest as e:
            if "not modified" not in str(e):await q.message.answer(text,reply_markup=tg.kb(rows))

    @dp.message(Auction.custom_bid,F.chat.type=="private",F.text)
    async def auction_custom_bid(m,state):
        lot=(await state.get_data()).get("lot")
        if not lot:
            await state.clear()
            return await m.answer("Откройте лот заново.",reply_markup=tg.kb(BACK))
        text,rows=await execute(m.from_user.id,"custom",lot,m.text.strip())
        if rows is None:
            rows=[[("Отмена",f"auc:view:{lot}")]]
        else:
            await state.clear()
        await m.answer(text,reply_markup=tg.kb(rows))

    @dp.message(Auction.amount,F.chat.type=="private",F.text)
    async def auction_amount(m,state):
        parts=m.text.split()
        if m.text.lower() in ("отмена","/cancel") or not owner(m.from_user.id):
            await state.clear()
            return await m.answer("Отменено.",reply_markup=tg.kb(BACK))
        if len(parts)!=3 or not all(parse_price(v) for v in parts[:2]) or not parts[2].isascii() or not parts[2].isdigit() or len(parts[2])>5 or not 1<=int(parts[2])<=10080:
            return await m.answer("Пример · 1кк 100к 60. Для выхода напишите «отмена».")
        if parse_price(parts[0])<MIN_NFT_PRICE:return await m.answer("Начальная цена от 1 млн ¢.")
        g=(await state.get_data())["gift"]
        text,rows=await execute(m.from_user.id,"draft",g,parse_price(parts[0]),parse_price(parts[1]),int(parts[2]))
        await state.clear()
        await m.answer(text,reply_markup=tg.kb(rows))

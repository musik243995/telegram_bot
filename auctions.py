"""Telegram-only auctions. A leading bid is debited and held by the lot."""
import asyncio
import json
import logging

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.state import State, StatesGroup

import case_catalog as cc
import limited_nft
import season
import tg_core as tg
import winter_plus as wp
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
    ensure(price==(amount+step if leader else start) and price<=MAX_PRICE,
           "Ставку уже перебили. Обновите лот.")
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
    elif u!=seller and price<=MAX_PRICE:rows.append([(f"Ставка {tg.fmt(price)} ¢",f"auc:ask:{lot}:{price}")])
    elif u==seller and not leader and owner(u):rows.append([("Снять лот",f"auc:remove:{lot}")])
    return text,rows+[[("Обновить",f"auc:view:{lot}")]]+BACK


def screen(db,u,owner,op,*args):
    with tg.transaction(db) as c:
        c.execute("SELECT 1 FROM users WHERE user_id=%s AND coalesce(banned,0)=0",(u,))
        ensure(c.fetchone(),"Сначала откройте /start.")
        if op=="list":
            p=int(args[0])
            c.execute("""SELECT id,gift,amount,start_price FROM fp_auction_lots WHERE status='active'
                      AND ends>now() ORDER BY ends,id LIMIT 9 OFFSET %s""",(p*PAGE,))
            items=c.fetchall()
            rows=[[(f"№{i} · "+g["name"]+" · "+tg.compact(a or s),f"auc:view:{i}")] for i,g,a,s in items[:PAGE]]
            pages(rows,items,p,"auc:list:")
            if owner(u):rows.append([("＋ Создать лот","auc:new")])
            return "🔨 FLIPE • АУКЦИОНЫ\n\n"+("Выберите лот" if items else "Активных лотов пока нет."),rows+[[("‹ Кейсы","fp:cases")]]
        if op in ("view","ask","bid","remove","cancel","publish"):
            if op=="publish":lot=publish(c,u,args[0],owner)
            else:lot=int(args[0])
            if op=="ask":
                price=int(args[1])
                return f"Лот №{lot} · поставить {tg.fmt(price)} ¢?\nСумма спишется сразу и вернётся, если ставку перебьют.",[[("Подтвердить",f"auc:bid:{lot}:{price}"),("Назад",f"auc:view:{lot}")]]
            if op=="bid":bid(c,u,lot,int(args[1]))
            if op in ("remove","cancel"):
                ensure(owner(u))
                if op=="remove":return f"Снять лот №{lot}?",[[("Снять",f"auc:cancel:{lot}"),("Назад",f"auc:view:{lot}")]]
                finish(c,lot,u)
            return details(c,u,lot,owner)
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
            return f"🔨 {mode}\n\nСтарт · {tg.fmt(start)} ¢\nШаг · {tg.fmt(step)} ¢\nСрок · {minutes} мин.",[[("Опубликовать","auc:publish:"+token)]]+BACK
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
    amount=State()


def install(dp,db,run,owner):
    async def execute(u,op,*args):
        try:return await run(screen,db,u,owner,op,*args)
        except ValueError as exc:return str(exc) or "Проверьте параметры.",BACK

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
        if rows is None:
            await state.set_state(Auction.amount)
            await state.update_data(gift=text)
            text=text["name"]+"\nВведите старт, шаг и длительность в минутах (1–10080).\nНапример, 1т 100ккк 60"
            rows=BACK
        try:await q.message.edit_text(text,reply_markup=tg.kb(rows))
        except TelegramBadRequest as e:
            if "not modified" not in str(e):await q.message.answer(text,reply_markup=tg.kb(rows))

    @dp.message(Auction.amount,F.chat.type=="private",F.text)
    async def auction_amount(m,state):
        parts=m.text.split()
        if m.text.lower() in ("отмена","/cancel") or not owner(m.from_user.id):
            await state.clear()
            return await m.answer("Отменено.",reply_markup=tg.kb(BACK))
        if len(parts)!=3 or not all(parse_price(v) for v in parts[:2]) or not parts[2].isascii() or not parts[2].isdigit() or len(parts[2])>5 or not 1<=int(parts[2])<=10080:
            return await m.answer("Пример · 1т 100ккк 60. Для выхода напишите «отмена».")
        g=(await state.get_data())["gift"]
        text,rows=await execute(m.from_user.id,"draft",g,parse_price(parts[0]),parse_price(parts[1]),int(parts[2]))
        await state.clear()
        await m.answer(text,reply_markup=tg.kb(rows))

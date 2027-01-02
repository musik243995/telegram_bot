"""Flipe Mines. One durable round per player, game balance only."""
import secrets
from math import comb

from aiogram import F
from aiogram.exceptions import TelegramBadRequest

import tg_core as tg
from collectibles import MAX_BALANCE, parse_amount
from economy_limits import MAX_CASINO_PAYOUT

SCHEMA = """
CREATE TABLE IF NOT EXISTS fp_mines(
 uid bigint PRIMARY KEY, token text NOT NULL, stake numeric(38,0) NOT NULL CHECK(stake>0),
 hazards int NOT NULL CHECK(hazards BETWEEN 1 AND 33554431),
 opened int NOT NULL DEFAULT 0 CHECK(opened BETWEEN 0 AND 33554431),
 CHECK((opened & hazards)=0)
);
ALTER TABLE fp_mines ENABLE ROW LEVEL SECURITY;
"""
HELP = ("💎 FLIPE • МИНЫ\n\n"
        "Напиши «мины 50к 4» — ставка 50 тыс. ¢ и 4 мины.\n"
        "На поле 25 клеток. Можно выбрать от 3 до 24 мин.\n\n"
        "🟩 Выбери клетку\n💎 Кристалл увеличивает выигрыш\n💥 Мина завершает раунд без выплаты\n\n"
        "После первого кристалла можно забрать выигрыш. Последний кристалл зачислит его автоматически. "
        f"Выплата со ставкой до {tg.compact(MAX_CASINO_PAYOUT)} ¢. Только игровая валюта.\n\n"
        "Чтобы продолжить начатую игру, напиши «мины».")
SIZE = 25


def factor(count, moves):
    # Hundredths of a multiplier, rounded down. P(all safe) = C(25-m,k) / C(25,k).
    return 95 * comb(SIZE, moves) // comb(SIZE-count, moves) if moves else 100


def label(hundredths):
    return f"×{hundredths//100},{hundredths%100:02}"


def limit(count,balance=None):
    top=factor(count,SIZE-count)
    if balance is None:return MAX_CASINO_PAYOUT*100//top
    # The stake leaves the wallet before the gross prize is credited.
    return min(balance,limit(count),((MAX_BALANCE-balance)*100+99)//(top-100))


def board(token,stake,hazards,opened,balance,hit=None,paid=None):
    n,k=hazards.bit_count(),opened.bit_count()
    end=hit is not None or paid is not None
    prefix=f"mn:{token}:{k}:"
    rows=[]
    for y in range(5):
        row=[]
        for pos in range(y*5,y*5+5):
            flag=1<<pos
            if opened & flag:icon="💎"
            elif pos==hit:icon="💥"
            elif end:icon="💣" if hazards & flag else "▫️"
            else:icon="🟩"
            row.append((icon,"mn:done" if end or opened & flag else prefix+str(pos)))
        rows.append(row)
    lines=["💎 FLIPE • МИНЫ",f"💣 Мин · {n}     💎 Открыто · {k}/{SIZE-n}",
           f"Ставка · {tg.fmt(stake)} ¢",""]
    if hit is not None:
        lines.append(f"💥 Мина! Потеряно {tg.fmt(stake)} ¢")
    elif paid is not None:
        lines.append(f"✅ Зачислено {tg.fmt(paid)} ¢ · {label(factor(n,k))}")
    else:
        current=factor(n,k)
        if k:lines.append("Сейчас · "+label(current))
        lines.append(f"Следующий кристалл · {label(factor(n,k+1))}")
        lines.append(f"Безопасных клеток · {SIZE-n-k} из {SIZE-k}")
        amount=stake*current//100
        title=f"Забрать {tg.fmt(amount)} ¢" if k else "Отменить и вернуть ставку"
        rows.append([(title,prefix+"take")])
    if end:
        lines.extend([f"Баланс · {tg.fmt(balance)} ¢","","Новая игра · мины "+str(stake)+" "+str(n)])
    return "\n".join(lines),tg.kb(rows)


def play(db,uid,*,request=None,args=(),move=None):
    with tg.transaction(db) as c:
        # Always lock the wallet first, including when no round exists yet.
        c.execute("SELECT balance FROM users WHERE user_id=%s AND coalesce(banned,0)=0 FOR UPDATE",(uid,))
        wallet=c.fetchone()
        if not wallet:return "Игра недоступна.",None
        balance=wallet[0] or 0
        c.execute("SELECT token,stake,hazards,opened FROM fp_mines WHERE uid=%s FOR UPDATE",(uid,))
        active=c.fetchone()
        if move is None:
            if active:return board(*active,balance)
            if not args:return HELP,None
            if len(args)!=2 or not args[1].isascii() or not args[1].isdigit() or len(args[1])>2 or not 3<=int(args[1])<=24:
                return "Выбери от 3 до 24 мин. Пример · мины 50к 4",None
            stake,n=parse_amount(args[0]),int(args[1])
            if not stake:return "Проверьте сумму ставки.",None
            if balance<stake:return f"Недостаточно средств. Баланс · {tg.fmt(balance)} ¢",None
            if stake>limit(n,balance):return f"При {n} минах максимальная ставка · {tg.fmt(limit(n,balance))} ¢. Учитывается выигрыш за всё поле.",None
            if not request or not tg.once(c,uid,"mines:"+request):
                return "Эта команда уже обработана.",None
            token=secrets.token_hex(10)
            hazards=sum(1<<i for i in secrets.SystemRandom().sample(range(SIZE),n))
            c.execute("UPDATE users SET balance=balance-%s WHERE user_id=%s AND balance>=%s RETURNING balance",(stake,uid,stake))
            if not c.fetchone():raise RuntimeError("Mines wallet changed")
            c.execute("INSERT INTO fp_mines(uid,token,stake,hazards) VALUES(%s,%s,%s,%s)",(uid,token,stake,hazards))
            return board(token,stake,hazards,0,balance-stake)

        token,revision,choice=move
        if not active or active[0]!=token:return "Раунд уже закрыт. Напиши «мины».",None
        _,stake,hazards,opened=active
        if revision!=str(opened.bit_count()):return board(*active,balance)
        if choice!="take":
            pos=int(choice)
            if not 0<=pos<SIZE or opened & (1<<pos):return board(*active,balance)
            if hazards & (1<<pos):
                c.execute("DELETE FROM fp_mines WHERE uid=%s",(uid,))
                return board(*active,balance,hit=pos)
            opened|=1<<pos
            if (opened|hazards).bit_count()<SIZE:
                c.execute("UPDATE fp_mines SET opened=%s WHERE uid=%s",(opened,uid))
                return board(token,stake,hazards,opened,balance)
        paid=stake*factor(hazards.bit_count(),opened.bit_count())//100
        if paid>MAX_CASINO_PAYOUT:raise ValueError("Превышен лимит выигрыша")
        if balance>MAX_BALANCE-paid:
            return "Не хватает места на балансе. Освободи его и напиши «мины». Раунд сохранён.",None
        c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s RETURNING balance",(paid,uid))
        after=c.fetchone()[0]
        c.execute("DELETE FROM fp_mines WHERE uid=%s",(uid,))
        return board(token,stake,hazards,opened,after,paid=paid)


def install(dp,db,run,register):
    @dp.message(F.text.regexp(r"(?i)^\s*(?:мины|/mines)(?:\s|$)"))
    async def mines_start(m):
        if not await register(m):return
        def start():
            parts=m.text.split()[1:]
            if len(parts)>2:parts=[" ".join(parts[:-1]),parts[-1]]
            return play(db,m.from_user.id,request=f"{m.chat.id}:{m.message_id}",args=parts)
        text,markup=await run(start)
        await m.answer(text,reply_markup=markup)

    @dp.callback_query(F.data.startswith("mn:"))
    async def mines_move(q):
        await q.answer()
        if q.data=="mn:done":return
        def apply():
            return play(db,q.from_user.id,move=q.data.split(":")[1:])
        text,markup=await run(apply)
        if markup is None:return await q.message.answer(text)
        try:await q.message.edit_text(text,reply_markup=markup)
        except TelegramBadRequest as exc:
            if "not modified" not in str(exc):await q.message.answer(text,reply_markup=markup)

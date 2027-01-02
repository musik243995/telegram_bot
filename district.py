"""Telegram economy extensions. Each operation runs inside one transaction."""

import time, re, secrets
import tg_core as tg
from collectibles import parse_price
from flippy_pass_admin import resolve_player

MILLION = 1_000_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS district(uid bigint PRIMARY KEY, jobs int[] DEFAULT ARRAY[0,0,0],
 staff int DEFAULT 0, collected bigint DEFAULT 0, vault int DEFAULT 1, streak int DEFAULT 0,
 bonus_day date, refs bigint DEFAULT 0, active_refs int DEFAULT 0, active boolean DEFAULT false);
CREATE TABLE IF NOT EXISTS savings(id bigserial PRIMARY KEY,uid bigint, amount bigint, due timestamptz, payout bigint);
CREATE INDEX IF NOT EXISTS savings_uid ON savings(uid);
CREATE TABLE IF NOT EXISTS property_detail(id bigint PRIMARY KEY,fixed boolean DEFAULT false, rent_until timestamptz,ask bigint,offer text);
CREATE TABLE IF NOT EXISTS staff_pay(uid bigint PRIMARY KEY,paid timestamptz);
"""


def row(c, u):
    c.execute("INSERT INTO district(uid) VALUES(%s) ON CONFLICT DO NOTHING", (u,))


def career(c, u, job=None):
    row(c, u)
    if job is not None:
        c.execute(
            "UPDATE district SET jobs[%s]=jobs[%s]+1 WHERE uid=%s RETURNING jobs",
            (job, job, u),
        )
    else:
        c.execute("SELECT jobs FROM district WHERE uid=%s", (u,))
    xp = c.fetchone()[0]
    levels = [min(10, 1 + n // 25) for n in xp]
    rates = [v * (9 + l) * 100 for v, l in zip((10, 20, 50), levels)]
    return " · ".join(
        f"{emoji} ур.{l} ({n} XP · {tg.fmt(r)} ¢)"
        for emoji, l, n, r in zip("🍾⚙🥷", levels, xp, rates)
    ), rates


def sell(c, u, counts):
    title, rates = career(c, u)
    total = 0
    used = []
    for n, r in zip(counts, rates):
        q = min(n or 0, (500_000 - total) // r)
        used.append(q)
        total += q * r
    c.execute(
        "UPDATE users SET balance=coalesce(balance,0)+%s,bottles=bottles-%s,metal=metal-%s,stolen=stolen-%s WHERE user_id=%s",
        (total, *used, u),
    )
    return total, title


def reward_ref(c, ref, amount, active=False):
    row(c, ref)
    c.execute(
        "UPDATE district SET active_refs=active_refs+%s WHERE uid=%s RETURNING active_refs",
        (int(active), ref),
    )
    n = c.fetchone()[0]
    if active:
        amount = (1 + int(n >= 5) + int(n >= 15)) * 100_000
    c.execute("UPDATE district SET refs=refs+%s WHERE uid=%s", (amount, ref))
    c.execute(
        "UPDATE users SET balance=coalesce(balance,0)+%s,ref_count=coalesce(ref_count,0)+%s WHERE user_id=%s",
        (amount, int(not active), ref),
    )
    tg.mail(
        c,
        ref,
        ("🌟 Активный друг" if active else "🎉 Новый игрок")
        + " · +"
        + tg.fmt(amount)
        + " ¢",
    )


def bonus(c, u):
    c.execute(
        "SELECT referrer_id,last_bonus FROM users WHERE user_id=%s FOR UPDATE", (u,)
    )
    ref, old = c.fetchone()
    row(c, u)
    c.execute(
        """UPDATE district SET streak=CASE WHEN bonus_day=(now() AT TIME ZONE 'UTC')::date-1 THEN streak+1 ELSE 1 END,
    bonus_day=(now() AT TIME ZONE 'UTC')::date WHERE uid=%s AND coalesce(bonus_day,to_timestamp(%s)::date)<(now() AT TIME ZONE 'UTC')::date RETURNING streak""",
        (u, old or 0),
    )
    hit = c.fetchone()
    if not hit:
        return "⏳ Бонус уже получен. Обновление в 00:00 UTC."
    days = hit[0]
    value = 50_000 * min(7, days)
    c.execute(
        "UPDATE users SET balance=balance+%s,last_bonus=%s WHERE user_id=%s",
        (value, time.time(), u),
    )
    if ref and days >= 3:
        c.execute(
            "UPDATE district SET active=true WHERE uid=%s AND NOT active RETURNING uid",
            (u,),
        )
        if c.fetchone():
            reward_ref(c, ref, 0, True)
    return f"🔥 Серия · {days} дн.\n🎁 +{tg.fmt(value)} ¢ · завтра {tg.fmt(min(7, days + 1) * 50_000)} ¢"


def capacity(c, u):
    c.execute("SELECT vault FROM district WHERE uid=%s", (u,))
    level = (c.fetchone() or (1,))[0]
    return level, 10 * MILLION * 2 ** (level - 1)


def quote(i, price, fixed):
    # Stable hourly rate. Always based on original cost, never a player's asking price.
    import hashlib

    rate = (
        int.from_bytes(
            hashlib.blake2s(
                f"{i}/{int(time.time() // 3600)}".encode(), digest_size=4
            ).digest(),
            "big",
        )
        % 601
        - 300
    )
    return max(1, price * (10000 + rate + 150 * int(fixed)) // 10000)


def sim_score(num):
    digits = re.sub(r"\D", "", num)[-8:]
    if not digits:
        return 0
    return min(
        100,
        10 * (8 - len(set(digits)))
        + 20 * (digits == digits[::-1])
        + 15 * (digits[:4] == digits[4:])
        + 10 * bool(re.search(r"(\d)\1\1", digits)),
    )


def debit(c, u, n):
    if n <= 0:
        raise ValueError()
    c.execute(
        "UPDATE users SET balance=balance-%s WHERE user_id=%s AND balance>=%s RETURNING balance",
        (n, u, n),
    )
    if not c.fetchone():
        raise ValueError("Недостаточно средств.")


def deposit_payout(n, days):
    rates = {1: 2, 3: 8, 7: 21}
    if days not in rates:
        raise ValueError("Срок вклада — 1, 3 или 7 дней.")
    maximum = ((tg.MAX_PAYOUT + 1) * 1000 - 1) // (1000 + rates[days])
    if not n or not 1000 <= n <= maximum:
        raise ValueError(f"Вклад от 1 000 до {tg.fmt(maximum)} ¢. Выплата с процентами до 1 млрд ¢.")
    return n + n * rates[days] // 1000


def deposit(c, u, n, days):
    payout = deposit_payout(n, days)
    debit(c, u, n)
    from flippy_chat import record_progress

    record_progress(c, u, "bank", n)
    c.execute(
        "INSERT INTO savings(uid,amount,due,payout) VALUES(%s,%s,now()+%s*interval '1 day',%s)",
        (u, n, days, payout),
    )
    return (
        f"🏦 Вклад открыт · {days} дн.\nК получению {tg.fmt(payout)} ¢ через «вклады»."
    )


def collect(c, u):
    # Keep excess deposits intact and available for another collection.
    c.execute("""WITH due_rows AS (
        SELECT id,payout,due FROM savings WHERE uid=%s AND due<=now() ORDER BY due,id FOR UPDATE
    ), running AS (
        SELECT id,sum(payout) OVER (ORDER BY due,id) AS total FROM due_rows
    ) DELETE FROM savings WHERE id IN (SELECT id FROM running WHERE total<=%s)
      RETURNING payout""", (u, tg.MAX_PAYOUT))
    n = sum(x[0] for x in c.fetchall())
    if n:
        c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s", (n, u))
    c.execute(
        "SELECT amount,payout,ceil(extract(epoch FROM due-now())/3600)::int FROM savings WHERE uid=%s ORDER BY due LIMIT 15",
        (u,),
    )
    return "\n".join(
        [
            f"🏦 Получено · {tg.fmt(n)} ¢",
            "Лимит за раз — 1 млрд ¢. Остальные вклады можно забрать повторно.",
            "1 / 3 / 7 дней · +0,2 / 0,8 / 2,1%",
            "Пример · вклад 5кк 3",
        ]
        + [f"{tg.fmt(a)} → {tg.fmt(b)} ¢ · {h} ч" for a, b, h in c.fetchall()]
    )


def property_action(c, u, op, i, price=None, offer=None):
    c.execute("SELECT user_id,price FROM user_apartments WHERE id=%s FOR UPDATE", (i,))
    a = c.fetchone()
    if not a or (op != "купить" and a[0] != u):
        raise ValueError("Квартира недоступна.")
    owner, base = a
    c.execute("INSERT INTO property_detail(id) VALUES(%s) ON CONFLICT DO NOTHING", (i,))
    c.execute(
        "SELECT fixed,rent_until IS NOT NULL,rent_until<=now(),ask,offer FROM property_detail WHERE id=%s FOR UPDATE",
        (i,),
    )
    fixed, rented, due, ask, version = c.fetchone()
    if rented:
        if op != "аренда" or not due:
            raise ValueError("Сначала заберите аренду по окончании суток.")
        income = base * (5 if fixed else 3) // 1000
        c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s", (income, u))
        c.execute("UPDATE property_detail SET rent_until=NULL WHERE id=%s", (i,))
        return f"🏠 Аренда получена · {tg.fmt(income)} ¢"
    if op == "снять":
        c.execute("UPDATE property_detail SET ask=NULL,offer=NULL WHERE id=%s", (i,))
        return "Объявление снято."
    if op == "купить":
        if owner == u or not ask or version != offer:
            raise ValueError("Лот изменён или уже продан.")
        c.execute(
            "SELECT user_id FROM users WHERE user_id IN (%s,%s) AND coalesce(banned,0)=0 ORDER BY user_id FOR UPDATE",
            (owner, u),
        )
        if len(c.fetchall()) != 2:
            raise ValueError("Сделка недоступна.")
        c.execute("SELECT count(*) FROM user_apartments WHERE user_id=%s", (u,))
        if c.fetchone()[0] >= 10:
            raise ValueError("Уже 10 квартир.")
        debit(c, u, ask)
        c.execute(
            "UPDATE users SET balance=balance+%s,invested=greatest(0,invested-%s) WHERE user_id=%s",
            (ask, base, owner),
        )
        c.execute(
            "UPDATE users SET invested=coalesce(invested,0)+%s WHERE user_id=%s",
            (base, u),
        )
        c.execute(
            "UPDATE user_apartments SET user_id=%s,buy_time=%s WHERE id=%s",
            (u, time.time(), i),
        )
        c.execute("UPDATE property_detail SET ask=NULL,offer=NULL WHERE id=%s", (i,))
        tg.mail(c, owner, f"🏠 Квартира №{i} продана · {tg.fmt(ask)} ¢")
        return f"🏠 Квартира №{i} куплена · {tg.fmt(ask)} ¢"
    if ask:
        raise ValueError("Сначала снимите объявление.")
    if op == "ремонт" and not fixed:
        debit(c, u, max(1, base // 100))
        c.execute("UPDATE property_detail SET fixed=true WHERE id=%s", (i,))
        return "🛠 Ремонт завершён · +1,5% к оценке и +0,2% к аренде."
    if op == "аренда":
        c.execute(
            "UPDATE property_detail SET rent_until=now()+interval '1 day' WHERE id=%s",
            (i,),
        )
        return f"🏠 Сдано на сутки. Завтра повторите «аренда {i}» для получения."
    if op == "выставить" and price and 90 * base <= 100 * price <= 110 * base:
        c.execute(
            "UPDATE property_detail SET ask=%s,offer=%s WHERE id=%s",
            (price, secrets.token_hex(6), i),
        )
        return "✅ Опубликовано в «рынок квартир»."
    raise ValueError("Проверьте ремонт или цену (90–110% от базы).")


def status(fixed, ask, rent):
    return ("🛠" if fixed else "") + (
        f" · на продаже {tg.fmt(ask)} ¢"
        if ask
        else f" · аренда до {str(rent)[:16]} UTC"
        if rent
        else ""
    )


def simtrade(c, u, other, mine, theirs, accept=False):
    c.execute(
        "SELECT id,user_id,number FROM user_sims WHERE id IN (%s,%s) ORDER BY id FOR UPDATE",
        (mine, theirs),
    )
    data = {i: (owner, n) for i, owner, n in c.fetchall()}
    if (
        other == u
        or data.get(mine, (None,))[0] != u
        or data.get(theirs, (None,))[0] != other
    ):
        raise ValueError("Проверьте владельцев SIM.")
    if not accept:
        token = tg.intent(c, other, "swap", [u, mine, theirs])
        tg.mail(
            c,
            other,
            f"📱 Игрок {u} предлагает {data[mine][1]} взамен вашей {data[theirs][1]}.\nПринять за 5 минут командой\nобменять {token}",
        )
        return "📱 Предложение отправлено на 5 минут."
    c.execute(
        "UPDATE user_sims SET user_id=CASE WHEN id=%s THEN %s::bigint ELSE %s::bigint END WHERE id IN (%s,%s)",
        (mine, other, u, mine, theirs),
    )
    tg.mail(c, u, f"📱 Обмен выполнен · {data[theirs][1]}")
    return f"📱 Новый номер · {data[mine][1]}"


def preview(c, u, op, parts):
    if op == "вклады":
        return collect(c, u), []
    if op == "рынок":
        c.execute(
            """SELECT a.id,a.apartment_name,d.ask,d.offer,a.price FROM property_detail d JOIN user_apartments a ON a.id=d.id
        WHERE ask IS NOT NULL AND a.user_id<>%s ORDER BY d.ask,a.id LIMIT 15""",
            (u,),
        )
        rows = c.fetchall()
        return "🏠 Рынок квартир · цена и базовая оценка" + (
            "" if rows else "\nОбъявлений нет."
        ), [
            [
                (
                    f"№{i} {name[:14]} · {tg.compact(ask)} / {tg.compact(base)}",
                    f"eco:lot:{i}:{version}",
                )
            ]
            for i, name, ask, version, base in rows
        ]
    if op == "сим":
        c.execute(
            "SELECT id,number,category FROM user_sims WHERE user_id=%s ORDER BY id",
            (u,),
        )
        return "\n".join(
            ["📱 SIM · красота номера /100", "обмен @игрок мой_ID его_ID"]
            + [f"№{i} · {n} · {k} · {sim_score(n)}/100" for i, n, k in c.fetchall()]
        ), []
    if op == "обменять":
        data = tg.take(c, u, "swap", parts[1])
        if not data:
            raise ValueError("Предложение истекло.")
        return "Поменять SIM №%s на №%s?" % (data[2], data[1]), [
            [("Обменять", "eco:ok:" + tg.intent(c, u, "eco", ["swap", *data]))]
        ]
    if op == "обмен":
        other = resolve_player(c, parts[1])[0]
        return simtrade(c, u, other, int(parts[2]), int(parts[3])), []
    if op == "нанять":
        c.execute(
            "SELECT coalesce(d.staff,0) FROM user_companies a LEFT JOIN district d ON a.user_id=d.uid WHERE a.user_id=%s",
            (u,),
        )
        r = c.fetchone()
        if not r or r[0] >= 5:
            raise ValueError("Нужна компания со свободным местом.")
        payload = [op, r[0]]
        msg = (
            f"Сотрудник №{r[0] + 1} · +5% к базовому доходу за {2 * (r[0] + 1)} млн ¢"
        )
    elif op == "нычка":
        l, cap = capacity(c, u)
        if l >= 10:
            raise ValueError("Максимальный уровень.")
        payload = [op, l]
        msg = f"Нычка · лимит {tg.fmt(2 * cap)} ¢ за {tg.fmt(cap // 10)} ¢"
    elif op == "вклад":
        n = parse_price(parts[1])
        days = int(parts[2])
        if not n or n <= 0 or days not in (1, 3, 7):
            raise ValueError("Пример · вклад 1кк 3")
        deposit_payout(n, days)
        payload = [op, n, days]
        msg = f"Вклад {tg.fmt(n)} ¢ на {days} дн. Без досрочного снятия."
    else:
        i = int(parts[1].lstrip("№"))
        c.execute(
            "SELECT price FROM user_apartments WHERE user_id=%s AND id=%s", (u, i)
        )
        r = c.fetchone()
        if not r:
            raise ValueError("Нет такой квартиры.")
        price = parse_price(parts[2]) if op == "выставить" else None
        payload = [op, i, price]
        msg = f"Квартира №{i} · {op} " + (
            {
                "ремонт": f"за {tg.fmt(r[0] // 100)} ¢",
                "аренда": "на сутки / получение · 0,3% или 0,5% с ремонтом",
                "выставить": f"за {tg.fmt(price or 0)} ¢",
            }.get(op, "")
        )
    return msg, [[("Подтвердить", "eco:ok:" + tg.intent(c, u, "eco", payload))]]


def execute(c, u, data):
    op, *args = data
    if op == "вклад":
        return deposit(c, u, *args)
    if op == "swap":
        return simtrade(c, args[0], u, *args[1:], True)
    if op in ("нычка", "нанять"):
        row(c, u)
        l = args[0]
        if op == "нанять":
            c.execute("SELECT 1 FROM user_companies WHERE user_id=%s FOR UPDATE", (u,))
            if not c.fetchone():
                raise ValueError()
            c.execute(
                "UPDATE district SET staff=staff+1 WHERE uid=%s AND staff=%s AND staff<5",
                (u, l),
            )
            cost = 2 * (l + 1) * MILLION
        else:
            c.execute(
                "UPDATE district SET vault=vault+1 WHERE uid=%s AND vault=%s AND vault<10",
                (u, l),
            )
            cost = MILLION * 2 ** (l - 1)
        if not c.rowcount:
            raise ValueError("Уже улучшено.")
        debit(c, u, cost)
        return "✅ Сотрудник принят." if op == "нанять" else "✅ Вместимость удвоена."
    return property_action(c, u, "снять" if op == "убрать" else op, *args)

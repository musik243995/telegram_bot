"""Private Telegram market screens. Web API keeps its existing interface."""

from html import escape

from aiogram import F
from aiogram.fsm.state import State, StatesGroup

import case_catalog as cc
from economy_limits import MIN_NFT_PRICE
from collectibles import (
    FEE_PERCENT,
    PAGE_SIZE,
    collectible_mutate,
    parse_price,
    seller_proceeds,
)
from cosmetic_style import collectible_traits
from tg_core import compact, fmt, intent, kb, mail, take


class Search(StatesGroup):
    query = State()
    price = State()


def settle(c, u, k, accept):
    req = take(c, u, "lot", k)
    if not req:
        return "Подтверждение истекло или уже использовано.", "all", 0, "new"
    i, price, seller, version, tier, page, order, before = req

    def done(text):
        return text, tier, page, order

    if not accept:
        return done("Покупка отменена.")
    c.execute(
        """SELECT name,serial FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold
        AND market_price=%s AND listed_at IS NOT DISTINCT FROM %s::timestamptz FOR UPDATE""",
        (i, seller, price, version),
    )
    row = c.fetchone()
    if not row:
        return done("Лот изменился или уже продан.")
    c.execute(
        "SELECT user_id,balance FROM users WHERE user_id IN (%s,%s) ORDER BY user_id FOR UPDATE",
        (u, seller),
    )
    if dict(c.fetchall()).get(u) != before:
        return done("Баланс изменился. Проверьте сумму заново.")
    result = collectible_mutate(c, u, "buy", ["fp", "buy", i, price], {})
    if result.startswith("✅"):
        mail(
            c,
            seller,
            f"🛒 FLIPE • NFT ПРОДАН\n\n{row[0]} #{row[1]}\nЦена · {fmt(price)} ¢\nЗачислено · {fmt(seller_proceeds(price))} ¢ после комиссии.",
        )
        result += f"\nОстаток · {fmt(before - price)} ¢"
    return done(result)


def install(r, tx, run, replace, gift):
    def browse(u, tier, page, order):
        with tx() as c:
            labels = cc.labels(cc.snapshot(c)[1])
            base = """ FROM fp_chat_items i JOIN users s ON s.user_id=i.uid WHERE NOT i.sold
                AND i.market_price IS NOT NULL AND COALESCE(s.banned,0)=0"""
            if tier == "all":
                c.execute(
                    "SELECT i.tier,count(*),min(i.market_price),count(*) FILTER(WHERE i.uid=%s)"
                    + base
                    + " GROUP BY i.tier",
                    (u,),
                )
                stats = {t: (n, mineprice, mine) for t, n, mineprice, mine in c.fetchall()}
                rows = []
                for t, label in labels.items():
                    n, minimum, _ = stats.get(t, (0, None, 0))
                    rows.append(
                        [
                            (
                                f"{label} · {n}" + (f" · от {compact(minimum)} ¢" if n else ""),
                                f"fp:market:{t}:0",
                            )
                        ]
                    )
                return (
                    f"<b>🛒 FLIPE • NFT-МАРКЕТ</b>\n\nЛотов · {sum(v[0] for v in stats.values())}   Комиссия · {FEE_PERCENT}%\nЦены от минимальной в коллекции.",
                    [
                        [
                            ("🔎 Найти NFT", "fp:find"),
                            (
                                f"Мои объявления · {sum(v[2] for v in stats.values())}",
                                "fp:market:mine:0",
                            ),
                        ],
                        *rows,
                        [("＋ Выставить NFT", "fp:inv"), ("‹ Профиль", "profile_open")],
                    ],
                )
            if tier == "mine":
                title = "📦 Мои объявления"
                base += " AND i.uid=%s"
                args = [u]
            elif tier.startswith("~"):
                c.execute(
                    "SELECT payload FROM tg_intents WHERE uid=%s AND token=%s AND kind='search' AND expires>now()",
                    (u, tier[1:]),
                )
                row = c.fetchone()
                if not row:
                    return "Поиск устарел.", [
                        [("Повторить поиск", "fp:find"), ("‹ К категориям", "fp:market:all:0")]
                    ]
                q = row[0]
                title = "🔎 " + q
                base += " AND (strpos(lower(i.name),lower(%s))>0 OR strpos(lower(i.name||' #'||i.serial::text),lower(%s))>0 OR i.serial::text=%s)"
                args = [q, q, q.lstrip("#")]
            elif tier in labels:
                title = labels[tier]
                base += " AND i.tier=%s"
                args = [tier]
            else:
                return "Коллекция недоступна.", [[("‹ К категориям", "fp:market:all:0")]]
            c.execute("SELECT count(*),min(i.market_price)" + base, args)
            total, minimum = c.fetchone()
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = max(0, min(pages - 1, page))
            sort = {
                "new": "i.listed_at DESC NULLS LAST",
                "up": "i.market_price ASC",
                "down": "i.market_price DESC",
            }[order]
            c.execute(
                "SELECT i.id,i.name,i.serial,i.market_price,i.uid"
                + base
                + " ORDER BY "
                + sort
                + ",i.id DESC LIMIT %s OFFSET %s",
                (*args, PAGE_SIZE, page * PAGE_SIZE),
            )
            rows = [
                [
                    (
                        f"{'📦 ' if owner == u else ''}{name} #{serial} · {compact(price)} ¢",
                        f"fp:lot:{i}:{tier}:{page}:{order}",
                    )
                ]
                for i, name, serial, price, owner in c.fetchall()
            ]
            text = f"<b>{escape(title)}</b>\n\n" + (
                f"От {fmt(minimum)} ¢ · {total} лотов\nСтраница {page + 1}/{pages}"
                if total
                else "Предложений пока нет."
            )
            if total > 1:
                rows.append(
                    [
                        (("✓ " if k == order else "") + label, f"fp:market:{tier}:0:{k}")
                        for k, label in [("up", "Дешевле"), ("down", "Дороже"), ("new", "Новые")]
                    ]
                )
            if pages > 1:
                rows.append(
                    [
                        (arrow, f"fp:market:{tier}:{n}:{order}")
                        for arrow, n in [("←", page - 1), ("→", page + 1)]
                        if 0 <= n < pages
                    ]
                )
            rows.append([("‹ К категориям", "fp:market:all:0")])
            return text, rows

    async def view(m, u, tier="all", page=0, edit=False, notice=None, order="new"):
        text, rows = await run(browse, u, tier, page, order)
        await replace(m, text + ("\n\n" + escape(notice) if notice else ""), rows, edit)

    def lot(u, i, t, p, o):
        with tx() as c:
            c.execute(
                """SELECT i.name,i.serial,i.uid,i.market_price,i.listed_at,i.background,i.slug,s.username,
                b.balance FROM fp_chat_items i JOIN users s ON i.uid=s.user_id JOIN users b ON b.user_id=%s
                WHERE i.id=%s AND NOT sold AND i.market_price IS NOT NULL AND coalesce(s.banned,0)=0""",
                (u, i),
            )
            row = c.fetchone()
            if not row:
                return None
            name, serial, seller, price, version, bg, slug, user, bal = row
            k = intent(
                c,
                u,
                "edit" if seller == u else "lot",
                [i, price, seller, version.isoformat() if version else None, t, p, o, bal],
            )
            return row, k

    def change(u, k, price):
        with tx() as c:
            req = take(c, u, "edit", k)
            if not req:
                return "Объявление устарело."
            i, old, owner, v, *_ = req
            c.execute(
                """UPDATE fp_chat_items SET market_price=%s,listed_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END
               WHERE id=%s AND uid=%s AND NOT sold AND market_price=%s AND listed_at IS NOT DISTINCT FROM %s::timestamptz""",
                (price, price is not None, i, u, old, v),
            )
            if not c.rowcount:
                return "Лот изменился или продан."
            return f"✅ Новая цена · {fmt(price)} ¢" if price else "Лот снят с продажи."

    def query(u, value):
        with tx() as c:
            return "~" + intent(c, u, "search", value)

    def confirm(u, k, ok):
        with tx() as c:
            return settle(c, u, k, ok)

    @r.callback_query(
        F.data.regexp(r"^fp:(market|lot|find|change|withdraw|purchase|skipbuy|buy|unlist)(:|$)"),
        F.message.chat.type == "private",
    )
    async def market_callback(q, state):
        a = q.data.split(":")
        op = a[1]
        m = q.message
        u = q.from_user.id
        await q.answer()
        await state.clear()
        if op in ("find", "change"):
            await state.set_state(Search.query if op == "find" else Search.price)
            if op == "change":
                await state.update_data(k=a[2])
            return await replace(
                m,
                "🔎 Название или номер NFT, например Plush Pepe #77."
                if op == "find"
                else "Введите новую цену в ¢, например 1,5кк.",
                [[("Отмена", "fp:market:all:0")]],
                True,
            )
        if op == "withdraw":
            return await view(m, u, "mine", 0, True, await run(change, u, a[2], None))
        if op in ("purchase", "skipbuy"):
            note, t, p, o = await run(confirm, u, a[2], op == "purchase")
            return await view(m, u, t, p, True, note, o)
        if op in ("buy", "unlist"):
            return await view(m, u, edit=True, notice="Обновите лот перед операцией.")
        j = 3 if op == "lot" else 2
        t = a[j] if len(a) > j else "all"
        p = int(a[j + 1]) if len(a) > j + 1 and a[j + 1].isdigit() else 0
        o = a[j + 2] if len(a) > j + 2 and a[j + 2] in ("up", "down", "new") else "new"
        if op == "market":
            return await view(m, u, t, p, True, order=o)
        data = await run(lot, u, int(a[2]), t, p, o)
        if not data:
            return await view(m, u, t, p, True, "Лот недоступен.", o)
        (name, serial, seller, price, v, bg, slug, user, bal), k = data
        label = "Вы" if seller == u else "@" + user.lstrip("@") if user else f"ID {seller}"
        caption = f"💎 {name} #{serial}\nФон · {bg}\nПродавец · {label}\nЦена · {fmt(price)} ¢"
        rows = []
        if seller == u:
            rows.append([("Изменить цену", "fp:change:" + k), ("Снять", "fp:withdraw:" + k)])
        elif bal >= price:
            caption += f"\n\nБаланс · {fmt(bal)} ¢\nПосле покупки · {fmt(bal - price)} ¢\nПодтвердите покупку в течение 5 минут."
            rows.append([("Подтвердить покупку", "fp:purchase:" + k), ("Отмена", "fp:skipbuy:" + k)])
        else:
            caption += f"\nНе хватает {fmt(price - bal)} ¢"
        rows.append([("‹ К лотам", f"fp:market:{t}:{p}:{o}")])
        if await gift(m, slug, caption, kb(rows), collectible_traits(slug, serial, bg)):
            from contextlib import suppress

            from aiogram.exceptions import TelegramAPIError

            with suppress(TelegramAPIError):
                await m.delete()

    @r.message(Search.query, F.chat.type == "private")
    @r.message(Search.price, F.chat.type == "private")
    async def market_input(m, state):
        value = (m.text or "").strip()
        u = m.from_user.id
        if value.lower() in ("отмена", "/cancel", "/start"):
            await state.clear()
            return await view(m, u)
        if await state.get_state() == Search.query.state:
            if not 1 <= len(value) <= 64:
                return await m.answer("Введите от 1 до 64 символов.")
            await state.clear()
            return await view(m, u, await run(query, u, value))
        price = parse_price(value)
        if not price or price<MIN_NFT_PRICE:
            return await m.answer("Введите цену от 1 млн ¢ или «отмена».")
        k = (await state.get_data())["k"]
        await state.clear()
        await view(m, u, "mine", notice=await run(change, u, k, price))

    return view

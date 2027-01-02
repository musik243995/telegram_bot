"""Role-checked private administration."""

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup

import admin_access
import season
import case_catalog as cc
import daily_case
from admin_operations import FEATURES
from collectibles import parse_price, parse_amount, MAX_BALANCE
from economy_limits import MAX_ADMIN_BALANCE_GRANT, MAX_PAYOUT

from flippy_pass_admin import grant_premium, resolve_player
from tg_core import compact, fmt, intent, kb, local_time, mail, slow, take, transaction


MAX_GRANT = MAX_ADMIN_BALANCE_GRANT
MAX_COINS_GRANT = MAX_PAYOUT


def change_status(c, actor, uid, verb, revision=None):
    field, value, action, result, already = {
        "бан": ("banned", 1, "admin_ban_user", "заблокирован", "уже заблокирован"),
        "разбан": ("banned", 0, "admin_unban_user", "разбанен", "не заблокирован"),
        "выдавать": ("is_creator", 1, "admin_give_creator", "назначен креатором", "уже креатор"),
        "забрать": ("is_creator", 0, "admin_take_creator", "лишён статуса креатора", "не является креатором"),
    }[{"/ban": "бан", "/unban": "разбан"}.get(verb, verb)]
    c.execute(f"SELECT username,coalesce({field},0),xmin::text FROM users WHERE user_id=%s FOR UPDATE", (uid,))
    row = c.fetchone()
    if not row:
        raise ValueError("Игрок не найден.")
    name, current, version = row
    label = f"{name or 'Игрок'} · Telegram ID {uid}"
    if current == value:
        return f"ℹ️ {label} · {already}."
    if revision is not None and version != revision:
        return "Карточка устарела. Найдите игрока заново."
    c.execute(f"UPDATE users SET {field}=%s WHERE user_id=%s RETURNING {field}", (value, uid))
    if c.fetchone() != (value,):
        raise ValueError("Не удалось подтвердить изменение.")
    c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)", (actor, action, f"Telegram ID {uid}"))
    return f"✅ {label} · {result}."


class Flow(StatesGroup):
    player = State()
    amount = State()


def award(c, actor, k, owner):
    data = take(c, actor, "grant", k)
    if not data:
        return "Подтверждение истекло или уже использовано."
    uid, kind, n, tier = data
    if kind == "pass":
        if not owner:
            return "Выдача пасса доступна владельцу."
        if grant_premium(c, actor, str(uid))["already"]:
            return "Пасс уже активен."
        detail = "👑 Флипи-пасс"
    elif kind in ("balance", "coins") and type(n) is int and 0 < n <= (MAX_GRANT if kind == "balance" else MAX_COINS_GRANT):
        c.execute(
            f"UPDATE users SET {kind}=coalesce({kind},0)+%s WHERE user_id=%s AND coalesce({kind},0)<=%s RETURNING user_id", (n, uid, (MAX_BALANCE if kind=="balance" else 2**63-1)-n)
        )
        if not c.fetchone():
            return "Игрок не найден или превышен лимит счёта. Выдача не выполнена."
        detail = fmt(n) + (" ¢" if kind == "balance" else " коинов")
    elif kind == "key" and tier in season.COSTS:
        if not owner:
            return "Только владелец может выдать бесплатные открытия."
        if type(n) is not int or not 1 <= n <= 10000:
            return "Введите от 1 до 10 000 открытий."
        c.execute("SELECT 1 FROM users WHERE user_id=%s FOR UPDATE",(uid,))
        if not c.fetchone():
            return "Игрок не найден."
        c.execute("""INSERT INTO fp_chat_keys(uid,tier,n) VALUES(%s,%s,%s)
                     ON CONFLICT(uid,tier) DO UPDATE SET n=fp_chat_keys.n+excluded.n""",(uid,tier,n))
        detail = f"🎟 {season.NAMES[tier]} · бесплатные открытия ×{n}"
    else:
        return "Проверьте параметры выдачи."
    if kind != "pass":
        c.execute(
            "INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,'tg_award',%s)",
            (actor, f"ID {uid} · {detail}"),
        )
    from control import record
    grant_id=record(c,actor,uid,kind,n,tier)
    mail(c, uid, "🎁 FLIPE • НАЧИСЛЕНИЕ\n\n" + detail)
    return f"✅ Выдано №{grant_id} · {detail}\nИгрок · {uid}"


def install(router, db, run, admins, owner, monitor, operations):
    moderation = Command("ban", "unban", ignore_case=True)

    @router.message.outer_middleware()
    async def addressed_moderation(handler, event, data):
        # Let the existing permission checks, target resolver and audit handler
        # process group commands addressed to this bot only.
        if (event.text or "").lower().startswith(("/ban@", "/unban@")):
            parsed = await moderation(event, data["bot"])
            if parsed:
                command = parsed["command"]
                text = "/" + command.command.lower()
                if command.args:
                    text += " " + command.args
                event = event.model_copy(update={"text": text})
        return await handler(event, data)


    back = [[("‹ Админ-панель", "admin_back")]]

    def read(actor, op, *args):
        with transaction(db) as c:
            if op == "find":
                uid, name = resolve_player(c, args[0])
                c.execute(
                    """SELECT u.xmin::text,u.balance,u.coins,u.banned,coalesce(p.premium,false),
                 (SELECT count(*) FROM fp_chat_items WHERE uid=u.user_id AND NOT sold)
                 FROM users u LEFT JOIN fp_chat_players p ON p.uid=u.user_id WHERE user_id=%s""",
                    (uid,),
                )
                version, bal, coins, ban, premium, n = c.fetchone()
                rows = [
                    [("💵 Деньги", f"mg:balance:{uid}"), ("🪙 Коины", f"mg:coins:{uid}")],
                ]
                if owner(actor):
                    rows.append([("🎟 Бесплатные открытия", f"mg:tickets:{uid}")])
                    if uid!=actor:
                        rows.append([("Снять админку",f"mg:demote:{uid}") if uid in admins else
                                     ("Назначить админом",f"mg:promote:{uid}")])
                if ban:
                    token = intent(c, actor, "unban", [uid, version])
                    rows.append([("🔓 Разбанить", "mg:unlock:" + token)])
                if owner(actor) and not premium:
                    rows[-1].append(("👑 Пасс", f"mg:pass:{uid}"))
                rows.append([("Все NFT",f"team:предметы:{uid}:1"),("Ники",f"team:ники:{uid}:1")])
                rows.append([("История", f"mg:logs:{uid}"), ("Другой игрок", "mg:search")])
                return (
                    f"👤 @{name or '—'} · {uid}\n\nБаланс · {fmt(bal or 0)} ¢\nКоины · {fmt(coins or 0)}\nNFT · {n}\n"
                    f"Пасс · {'премиум' if premium else 'бесплатный'}\n{'Заблокирован' if ban else 'Активен'}",
                    rows + back,
                )
            if op == "logs":
                c.execute(
                    "SELECT timestamp,action_type,action_details FROM user_logs WHERE user_id=%s ORDER BY id DESC LIMIT 12",
                    (args[0],),
                )
                return "📋 Действия игрока\n\n" + (
                    "\n".join(
                        f"{d:%d.%m %H:%M} · {a[:40]} · {(s or '')[:140]}" for d, a, s in c.fetchall()
                    )
                    or "Записей нет."
                ), [[("‹ Игрок", "mg:find:" + args[0])]]
            if op == "audit":
                c.execute("""SELECT at,actor,detail FROM game_admin_audit
                    WHERE action IN ('tg_award','flippy_pass_grant','tg_keys','tg_balance') ORDER BY id DESC LIMIT 18""")
                return "📋 FLIPE • ВЫДАЧИ · UTC+6\n\n" + (
                    "\n".join(f"{local_time(d)} · {a}\n{s[:110]}" for d, a, s in c.fetchall())
                    or "Выдач пока нет."
                ), back
            if op == "keys":return "Раздел закрыт.",back
            if op == "prepare":
                uid, kind, n, tier = args
                k = intent(c, actor, "grant", args)
                what = {
                    "balance": "¢",
                    "coins": "коинов",
                    "key": "открытий · "+season.NAMES[tier] if tier in season.COSTS else "ключей · " + tier,
                    "pass": "Флипи-пасс",
                }[kind]
                return f"Подтвердить выдачу?\n\nTelegram ID · {uid}\n{fmt(n)} {what}", [
                    [("Выдать", "mg:ok:" + k), ("Отмена", "mg:no:" + k)]
                ]
            if op == "unlock":
                payload = take(c, actor, "unban", args[0])
                if not payload:
                    return "Кнопка истекла или уже использована.", back
                uid, version = payload
                result = change_status(c, actor, uid, "разбан", version)
                return result, [[("‹ Игрок", f"mg:find:{uid}")]] + back
            if op == "ok":
                return award(c, actor, args[0], owner(actor)), back
            if op == "no":
                take(c, actor, "grant", args[0])
                return "Выдача отменена.", back
            if op == "health":
                c.execute("""SELECT count(*),count(*) FILTER(WHERE state='active'),count(*) FILTER(WHERE wait_event_type='Lock')
                    FROM pg_stat_activity WHERE datname=current_database()""")
                total, active, waiting = c.fetchone()
                import load_guard
                q = load_guard.stats()
                p = monitor.performance()
                stats = monitor.snapshot()
                avg = p["latency"]["bot"]["avg"]
                lines = [
                    "📡 FLIPE • ЗА 5 МИНУТ",
                    f"CPU {q['cpu']}% · память {q['ram']} МиБ · {q['rps']} запр./с",
                    f"БД · занято {q['active']}/{q['limit']} · очередь {q['waiting']}",
                    f"Отказы очереди с запуска · {q['rejected']}",
                    f"Онлайн в боте · {stats['bot_5m']}",
                    f"Среднее время · {avg if avg is not None else '—'} мс",
                    f"БД · {p['database']['ms'] or '—'} мс · {active}/{total} активных · {waiting} ждут блокировки",
                    "\nМедленные команды · среднее",
                ]
                names = {
                    "msg_profile": "Профиль",
                    "text_bank": "Баланс",
                    "transfer_money": "Перевод",
                    "inv": "Инвентарь",
                    "pass_menu": "Флипи-пасс",
                    "market_callback": "Маркет",
                    "winter:open": "Открытие с анимацией",
                }
                lines.extend(f"{names.get(k, k)} · {v} мс × {n}" for v, k, n in slow())
                lines.append("\nОшибки")
                hints = {
                    "OperationalError": "Соединение с БД",
                    "QueryCanceled": "Таймаут запроса",
                    "TelegramBadRequest": "Сообщение или кнопка устарели",
                    "TelegramNetworkError": "Сеть Telegram",
                    "PoolError": "Пул соединений занят",
                }
                lines.extend(
                    f"{e['source']} · {hints.get(e['kind'], e['kind'])}"
                    for e in stats["recent_errors"][:5]
                )
                if not stats["recent_errors"]:
                    lines.append("Ошибок не зафиксировано.")
                return "\n".join(lines), [[("↻ Обновить", "mg:health")]] + back
        raise ValueError("Откройте админ-панель заново.")

    @router.callback_query(F.data.startswith("mg:"), F.message.chat.type == "private")
    async def manage(q,state):
        try:
            await manage_action(q,state)
        except ValueError as exc:
            await state.clear()
            await q.message.answer(str(exc) or "Откройте панель заново.",reply_markup=kb(back),parse_mode=None)

    async def manage_action(q, state):
        actor = q.from_user.id
        if actor not in admins:
            return await q.answer("Нет доступа", show_alert=True)
        await q.answer()
        await state.clear()
        _, op, *args = q.data.split(":")
        if op in ("staff","promote","demote","access","cancelaccess","tickets"):
            if not owner(actor) or len(args)!=1:
                return
            if op=="tickets":
                rows=[[(label,f"mg:key:{int(args[0])}:{t}")] for t,label in season.NAMES.items()]
                text="🎟 Выберите кейс"
                rows+=[[("‹ Игрок",f"mg:find:{int(args[0])}")]]
            else:
                text,rows=await run(admin_access.manage,db,admins,owner,actor,op,args[0])
        elif op == "search":
            await state.set_state(Flow.player)
            text, rows = "🔎 Отправьте #FlipeID, Telegram ID или @username.", back
        elif op in ("balance", "coins", "key"):
            if op=="key" and (len(args)!=2 or args[1] not in season.COSTS or not owner(actor)):
                return
            await state.set_state(Flow.amount)
            await state.update_data(uid=int(args[0]), kind=op, tier=args[1] if len(args) > 1 else "")
            text, rows = f"Игрок · {args[0]}\nВведите сумму или количество для выдачи.", back
            if op=="balance":text+= f"\nДо {compact(MAX_GRANT)} за раз. Пример · 1кк"
            if len(args)==2 and args[1] in season.COSTS:
                text = f"🎟 {season.NAMES[args[1]]} · игрок {args[0]}\nВведите число бесплатных открытий от 1 до 10 000."
        elif op in ("features", "set"):
            if op == "set":
                key, v = args
                kind = "maintenance" if key == "maintenance" else "feature"
                await run(operations.set, actor, kind, dict(key=key, enabled=v == "1"))
            current = await run(operations.refresh)
            rows = []
            for key, name in dict(maintenance="Техработы", **FEATURES).items():
                on = current["maintenance"] if key == "maintenance" else current["features"][key]
                icon = "🧪" if current["testing"].get(key) else "🟢" if on else "⚪"
                rows.append([(icon + " " + name, f"mg:set:{key}:{int(not on)}")])
            rows += back
            text = "⚙️ FLIPE • ФУНКЦИИ\n\n🟢 Включено   ⚪ Выключено   🧪 Тест\nОбщие настройки бота и Web App."
        else:
            if op == "pass":
                if not owner(actor):
                    return
                op, args = "prepare", [int(args[0]), "pass", 1, ""]
            if op not in ("unlock", "prepare", "ok", "no", "audit", "health", "logs", "find", "keys"):
                return
            text, rows = await run(read, actor, op, *args)
        await q.message.edit_text(text, reply_markup=kb(rows))

    @router.message(Flow.player, F.chat.type == "private")
    @router.message(Flow.amount, F.chat.type == "private")
    async def manage_input(m, state):
        if m.from_user.id not in admins:
            return
        raw = (m.text or "").strip()
        if raw.lower() in ("/cancel", "отмена", "/start"):
            await state.clear()
            return await m.answer("Отменено.", reply_markup=kb(back))
        try:
            if await state.get_state() == Flow.player.state:
                text, rows = await run(read, m.from_user.id, "find", raw)
            else:
                d = await state.get_data()
                cap = MAX_GRANT if d["kind"] == "balance" else MAX_COINS_GRANT
                n = parse_amount(raw,cap) if d["kind"] in ("balance","coins") else parse_price(raw)
                if not n and d["kind"] in ("balance","coins"):
                    raise ValueError(f"Укажите от 1 до {compact(cap)}. Например, 1кк.")
                if not n or d["kind"] == "key" and n > 10000:
                    raise ValueError("Проверьте сумму. Максимум 10 000 открытий.")
                text, rows = await run(
                    read, m.from_user.id, "prepare", d["uid"], d["kind"], n, d["tier"]
                )
        except ValueError as exc:
            return await m.answer(str(exc), reply_markup=kb(back))
        await state.clear()
        await m.answer(text, reply_markup=kb(rows))

"""Private Telegram preferences and staff tools for the shared game database."""

import asyncio, logging, os, re, time, difflib
from aiogram import F
from aiogram.types import CallbackQuery, KeyboardButton, ReplyKeyboardMarkup
from admin_operations import FEATURES
import tg_core as tg
import district as d
from flippy_pass_admin import resolve_player

SCHEMA = """
CREATE TABLE IF NOT EXISTS user_options(uid bigint,key text, PRIMARY KEY(uid,key));
CREATE TABLE IF NOT EXISTS feature_hold(uid bigint,key text,ends timestamptz,PRIMARY KEY(uid,key));
CREATE INDEX IF NOT EXISTS feature_hold_ends ON feature_hold(ends);
CREATE TABLE IF NOT EXISTS nick_log(uid bigint,old_name text,name text,at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS game_admin_access(uid bigint PRIMARY KEY, enabled boolean NOT NULL, revision bigint NOT NULL);
ALTER TABLE game_admin_access ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON game_admin_access FROM PUBLIC;
DO $acl$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN
        REVOKE ALL ON game_admin_access FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN
        REVOKE ALL ON game_admin_access FROM authenticated;
    END IF;
END $acl$;
CREATE TABLE IF NOT EXISTS team_roles(role text PRIMARY KEY,rights text);
CREATE TABLE IF NOT EXISTS team_duties(uid bigint PRIMARY KEY,role text);
CREATE TABLE IF NOT EXISTS staff_grants(id bigserial PRIMARY KEY,actor bigint,uid bigint,kind text,n bigint,tier text,version text,revoked boolean DEFAULT false,at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS service_window(id serial PRIMARY KEY,actor bigint,ends timestamptz,amount bigint,done boolean DEFAULT false);
CREATE TABLE IF NOT EXISTS daily_report(day date PRIMARY KEY);
CREATE TABLE IF NOT EXISTS incidents(id bigserial PRIMARY KEY,uid bigint,description text,at timestamptz DEFAULT now());
"""
options = {}
holds = {}
deadline = 0
extra = {
    "work": "Работа",
    "bank": "Банк",
    "company": "Компания",
    "property": "Недвижимость",
    "stash": "Нычка",
    "bonus": "Бонус",
}
categories = {"income": "Переводы", "sale": "Продажи", "friend": "Рефералы"}
buttons = [
    "👤 Профиль",
    "🏆 Топ",
    "🥷 Нычка",
    "⭐ Донат",
    "❄️ Флипи-пасс",
    "🎒 Инвентарь",
    "📅 Календарь",
    "🎟 Кейсы",
    "🛒 NFT-маркет",
    "📚 Коллекции",
    "👷 Работа",
    "🏦 Банк",
    "🎁 Бонус",
    "🏠 Квартиры",
    "📱 SIM",
    "🏢 Компания по флипингу 💸",
]


def enabled(u, k):
    return k not in options.get(u, ())


def visible(u, i):
    return enabled(u, str(i)) == (i < 10)


def keyboard(u):
    items = [KeyboardButton(text=t) for i, t in enumerate(buttons) if visible(u, i)]
    rows = (
        [[KeyboardButton(text="Капуста💸")]]
        + [items[i : i + 2] for i in range(0, len(items), 2)]
        + [[KeyboardButton(text="Прочее")]]
    )
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def config(u):
    rows = [
        [
            (
                "💵 Суммы · " + ("полные" if enabled(u, "short") else "короткие"),
                "opt:short",
            )
        ]
    ]
    rows += [
        [(("🔔 " if enabled(u, k) else "🔕 ") + v, "opt:" + k)]
        for k, v in categories.items()
    ]
    for i in range(0, len(buttons), 2):
        rows.append(
            [
                (("✓ " if visible(u, j) else "· ") + buttons[j], "opt:" + str(j))
                for j in [i, i + 1]
            ]
        )
    return tg.kb(
        rows + [[("Применить меню", "opt:done"), ("‹ Профиль", "profile_open")]]
    )


def blocked(u, key):
    return holds.get((u, key), 0) > time.time()


def remaining():
    return (
        (" До окончания · " + tg.clock(int(deadline - time.time())))
        if deadline > time.time()
        else ""
    )


def refresh(c):
    global holds, deadline
    c.execute(
        "SELECT uid,key,extract(epoch FROM ends)::bigint FROM feature_hold WHERE ends>now()"
    )
    holds = {(u, k): int(t) for u, k, t in c.fetchall()}
    c.execute(
        "SELECT extract(epoch FROM ends)::bigint FROM service_window WHERE NOT done ORDER BY id DESC LIMIT 1"
    )
    deadline = int((c.fetchone() or (0,))[0])


def init(db):
    with tg.transaction(db) as c:
        import auctions, mines
        c.execute(d.SCHEMA + SCHEMA + ";" + auctions.SCHEMA + mines.SCHEMA)
        c.execute("SELECT uid,key FROM user_options")
        options.clear()
        for u, k in c.fetchall():
            options.setdefault(u, set()).add(k)
        refresh(c)


def tick(db, ops, owner):
    import winter_plus
    with tg.transaction(db) as c:
        winter_plus.tick(c)

    with tg.transaction(db) as c:
        refresh(c)
        if deadline:
            c.execute("SELECT maintenance FROM game_ops_settings WHERE id=1 FOR UPDATE")
            active = c.fetchone()[0]
            c.execute(
                "UPDATE service_window SET done=true WHERE NOT done AND (ends<=now() OR NOT %s) RETURNING actor,amount",
                (active,),
            )
            for actor, value in c.fetchall():
                if not 0 <= value <= tg.MAX_PAYOUT:
                    raise ValueError("Превышен лимит компенсации")
                if value:
                    c.execute(
                        "UPDATE users SET balance=balance+%s WHERE coalesce(banned,0)=0",
                        (value,),
                    )
                ops._apply(
                    c, actor, "maintenance", {"enabled": False}, "Автозавершение"
                )
        if owner:
            c.execute("""INSERT INTO daily_report SELECT (now() AT TIME ZONE 'Asia/Bishkek')::date
            WHERE extract(hour from now() AT TIME ZONE 'Asia/Bishkek')>=9 ON CONFLICT DO NOTHING RETURNING day""")
            if c.fetchone():
                c.execute("""SELECT count(*),sum(balance),sum(bank_balance),sum(coins),
                (SELECT sum(amount) FROM savings),(SELECT sum(amount) FROM game_transfer_log WHERE at>now()-interval '24 hours'),
                (SELECT count(*) FROM game_transfer_log WHERE at>now()-interval '24 hours' AND cardinality(flags)>0)
                FROM users""")
                labels = [
                    "Игроки",
                    "Баланс",
                    "Банк",
                    "Коины",
                    "Срочные вклады",
                    "Переводы за сутки",
                    "С флагами",
                ]
                tg.mail(
                    c,
                    owner,
                    "📊 FLIPE • ЭКОНОМИКА\n"
                    + "\n".join(
                        f"{k} · {tg.fmt(n or 0)}" for k, n in zip(labels, c.fetchone())
                    ),
                )
    if deadline:
        ops.refresh()


async def monitor(db, ops, admins):
    owner = int(os.getenv("FLIPPY_OWNER_ID") or 0)
    while True:
        try:
            await asyncio.to_thread(tick, db, ops, owner if owner in admins else 0)
        except Exception:
            logging.exception("Ошибка планировщика экономики")
        await asyncio.sleep(5 if deadline else 30)


def stamp(c, u, kind, tier):
    if kind == "key":
        c.execute(
            "SELECT xmin::text FROM fp_chat_keys WHERE uid=%s AND tier=%s FOR UPDATE",
            (u, tier),
        )
    elif kind == "pass":
        c.execute(
            "SELECT xmin::text FROM fp_chat_players WHERE uid=%s AND premium FOR UPDATE",
            (u,),
        )
    else:
        c.execute("SELECT xmin::text FROM users WHERE user_id=%s FOR UPDATE", (u,))
    return (c.fetchone() or (None,))[0]


def record(c, actor, u, kind, n, tier):
    c.execute(
        "INSERT INTO staff_grants(actor,uid,kind,n,tier,version) VALUES(%s,%s,%s,%s,%s,%s) RETURNING id",
        (actor, u, kind, n, tier, stamp(c, u, kind, tier)),
    )
    return c.fetchone()[0]


def revoke(c, i, actor):
    c.execute(
        "SELECT uid,kind,n,tier,version FROM staff_grants WHERE id=%s AND NOT revoked FOR UPDATE",
        (i,),
    )
    row = c.fetchone()
    if not row:
        raise ValueError("Выдача не найдена или уже отменена.")
    u, k, n, t, v = row
    if not v or stamp(c, u, k, t) != v:
        raise ValueError("Состояние изменилось. Автоотмена запрещена.")
    if k == "pass":
        c.execute(
            "UPDATE fp_chat_players SET premium=false WHERE uid=%s AND NOT EXISTS(SELECT 1 FROM fp_chat_claims WHERE uid=%s AND premium)",
            (u, u),
        )
    elif k == "key":
        c.execute(
            "UPDATE fp_chat_keys SET n=n-%s WHERE uid=%s AND tier=%s AND n>=%s",
            (n, u, t, n),
        )
    elif k in ("coins", "balance"):
        c.execute(
            f"UPDATE users SET {k}={k}-%s WHERE user_id=%s AND {k}>=%s", (n, u, n)
        )
    else:
        raise ValueError()
    if c.rowcount != 1:
        raise ValueError("Награда уже использована.")
    c.execute("UPDATE staff_grants SET revoked=true WHERE id=%s", (i,))
    tg.mail(c, u, f"↩️ Исправлена ошибочная выдача №{i} · {k} {t} ×{n}")
    return f"✅ Выдача №{i} отменена владельцем {actor}."


HELP = """🛡 FLIPE • КОМАНДА
ники #FlipeID · предметы @ник 1
инциденты · выдачи
лимит @ник cases 60 (0 снимает)
техработы 30 1кк (минуты, компенсация)
отозвать 15 (номер выдачи)
роль ID аналитик / модератор / нет
должность куратор ники предметы инциденты
роль ID куратор
Функции · """ + ", ".join({**FEATURES, **extra})


def staff(c, u, parts, admin, owner, ops):
    command = parts[0].lower()
    c.execute("SELECT role FROM team_duties WHERE uid=%s", (u,))
    role = (c.fetchone() or ("",))[0]
    rights = {"ники", "предметы", "инциденты", "выдачи", "лимит"}
    if owner and command == "должность":
        name = parts[1].lower()
        flags = set(parts[2:])
        if (
            not re.fullmatch("[а-яa-z]{2,20}", name)
            or name in ("нет", "аналитик", "модератор")
            or not flags
            or not flags <= rights
        ):
            raise ValueError("Доступно · ники предметы инциденты выдачи лимит")
        c.execute(
            "INSERT INTO team_roles VALUES(%s,%s) ON CONFLICT(role) DO UPDATE SET rights=excluded.rights",
            (name, " ".join(sorted(flags))),
        )
        ops.audit(c, u, "team:role", " ".join(parts))
        return "✅ Должность сохранена · " + name, []
    if not admin:
        if role == "аналитик":
            rights.discard("лимит")
        elif role != "модератор":
            c.execute("SELECT rights FROM team_roles WHERE role=%s", (role,))
            rights = set((c.fetchone() or ("",))[0].split())
        if not rights:
            raise ValueError("Нет доступа.")
        if command in ("команда", "/team"):
            return "🛡 " + role + " · " + ", ".join(sorted(rights)), []
        if command not in rights:
            raise ValueError("Действие недоступно для вашей должности.")
    if command in ("команда", "/team"):
        return HELP, []
    if command in ("предметы", "ники"):
        target = resolve_player(c, parts[1])[0]
        page = max(1, int(parts[2])) if len(parts) > 2 else 1
        if command == "ники":
            c.execute(
                "SELECT at::date,coalesce(old_name,'—'),name FROM nick_log WHERE uid=%s ORDER BY at DESC LIMIT 16 OFFSET %s",
                (target, 15 * (page - 1)),
            )
        else:
            c.execute(
                "SELECT name,serial,background,price FROM fp_chat_items WHERE uid=%s AND NOT sold ORDER BY id DESC LIMIT 16 OFFSET %s",
                (target, 15 * (page - 1)),
            )
        data = c.fetchall()
        more = (
            [[("Дальше ›", f"team:{command}:{target}:{page + 1}")]]
            if len(data) > 15
            else []
        )
        return f"Игрок {target} · {command} · {page}\n" + (
            "\n".join(" · ".join(map(str, r))[:190] for r in data[:15])
            or "Нет записей."
        ), more
    if command == "инциденты":
        c.execute("""SELECT at,uid,description FROM incidents UNION ALL
          SELECT at,sender,concat('Перевод → ',recipient,' · ',amount,' · ',flags::text)
          FROM game_transfer_log WHERE cardinality(flags)>0 ORDER BY at DESC LIMIT 20""")
        return "🚨 Подозрительные действия\n" + "\n".join(
            f"{str(at)[:16]} · {uid} · {s}" for at, uid, s in c.fetchall()
        ), []
    if command == "выдачи":
        c.execute(
            "SELECT id,actor,uid,kind,n,tier,revoked FROM staff_grants ORDER BY id DESC LIMIT 20"
        )
        return "📋 Последние выдачи\n" + "\n".join(
            f"№{i} · {a} → {v} · {k} {t} ×{n} " + ("↩" if rev else "")
            for i, a, v, k, n, t, rev in c.fetchall()
        ), []
    if command == "лимит":
        target = resolve_player(c, parts[1])[0]
        key = parts[2]
        minutes = int(parts[3])
        if key not in {**FEATURES, **extra} or not 0 <= minutes <= 43200 or target == u:
            raise ValueError("Проверьте функцию и время.")
        c.execute(
            """INSERT INTO feature_hold VALUES(%s,%s,now()+%s*interval '1 minute')
            ON CONFLICT(uid,key) DO UPDATE SET ends=excluded.ends""",
            (target, key, minutes),
        )
        result = f"ID {target} · {key} · {minutes} мин."
    elif owner and command == "роль":
        target = resolve_player(c, parts[1])[0]
        name = parts[2].lower()
        if name not in ("аналитик", "модератор", "нет"):
            c.execute("SELECT 1 FROM team_roles WHERE role=%s", (name,))
            if not c.fetchone():
                raise ValueError("Сначала создайте должность.")
        c.execute(
            "INSERT INTO team_duties VALUES(%s,%s) ON CONFLICT(uid) DO UPDATE SET role=excluded.role",
            (target, name),
        )
        result = f"ID {target} · {name}"
    elif owner and command in ("техработы", "отозвать"):
        if command == "техработы":
            minutes = int(parts[1])
            amount = parse_amount(parts[2])
            if not 1 <= minutes <= 10080 or type(amount) is not int or not 0 <= amount <= tg.MAX_PAYOUT:
                raise ValueError("От 1 до 10080 минут, компенсация до 1 млрд.")
            payload = [command, minutes, amount]
            text = f"Пауза {minutes} мин. Каждому активному аккаунту без бана · {tg.fmt(amount)} ¢."
        else:
            i = int(parts[1])
            c.execute(
                "SELECT uid,kind,n,tier FROM staff_grants WHERE id=%s AND NOT revoked",
                (i,),
            )
            row = c.fetchone()
            if not row:
                raise ValueError("Нет выдачи.")
            payload = [command, i]
            text = f"Отозвать №{i} · игрок {row[0]} · {row[1]} {row[3]} ×{row[2]}?"
        return text, [
            [("Подтвердить", "team:confirm:" + tg.intent(c, u, "staff", payload))]
        ]
    elif owner and command == "confirm":
        data = tg.take(c, u, "staff", parts[1])
        if not data:
            raise ValueError("Запрос устарел.")
        if data[0] == "отозвать":
            result = revoke(c, data[1], u)
        else:
            ops._settings(c, True)
            c.execute("SELECT id FROM service_window WHERE NOT done")
            if c.fetchone():
                raise ValueError("Таймер уже запущен.")
            ops._apply(c, u, "maintenance", {"enabled": True}, "Таймер")
            c.execute(
                "INSERT INTO service_window(actor,ends,amount) VALUES(%s,now()+%s*interval '1 minute',%s)",
                (u, *data[1:]),
            )
            result = f"🛠 Пауза {data[1]} мин. Компенсация · {data[2]} ¢."
    else:
        raise ValueError("Нет прав на это действие.")
    ops.audit(c, u, "team:" + command, result)
    return result, []


def parse_amount(s):
    return 0 if s == "0" else d.parse_price(s)


SIMPLE = "профиль баланс банк инвентарь работа компания квартиры флипинг кейсы календарь пасс нычка рефералы коллекции помощь настройки".split()
COMMANDS = set(
    SIMPLE
    + [
        "я",
        "пер",
        "вл",
        "обранить",
        "промокод",
        "промо",
        "баскет",
        "мины",
        "дартс",
        "рул",
        "креатор",
        "альбом",
        "+ник",
        "помочь",
        "поддержка",
        "новости",
        "сводка",
        "рекорды",
        "история",
        "повторить",
        "флипи",
        "флипи-пасс",
        "мои",
        "нфт",
        "nft-маркет",
        "бесплатный",
        "голосования",
        "бонус",
        "вклады",
        "вклад",
        "вложить",
        "снять",
        "перевести",
        "передать",
        "дать",
        "топ",
        "админ",
        "донат",
        "команда",
        "помощь",
        "казино",
        "обмен",
        "обменять",
        "сим",
        "аренда",
        "ремонт",
        "нанять",
        "выставить",
        "убрать",
        "отмена",
        "отменить",
        "стоп",
        "маркет",
        "капуста💸",
        "прочее",
        "подарить",
        "квесты",
    ]
)
TEAM = r"(?i)^(команда|/team|ники|предметы|инциденты|выдачи|лимит|должность|роль|техработы|отозвать)(?:\s|$)"
ECON = r"(?i)^(вклады|вклад|нанять|сим|📱 sim|обмен|обменять(?=\s+[A-Za-z0-9_-]{16}$)|рынок квартир|нычка улучшить|аренда|ремонт|выставить|убрать)(?:\s|$)"


def feature(op):
    if op in ("вклад", "вклады"):
        return "bank"
    if op == "нанять":
        return "company"
    if op in ("сим", "обмен", "обменять", "swap"):
        return "sim"
    if op == "нычка":
        return "stash"
    return "property"


def check(u, key, ops):
    if blocked(u, key) or not ops.allowed(key):
        raise ValueError("Механика временно недоступна.")


def install_maintenance(dp, admins, active):
    # Use the real command filters. Ignore free-form FSM replies and keep the
    # stored state intact for when the game reopens.
    notices = {}
    next_cleanup = 0.0

    @dp.message.outer_middleware()
    async def paused_message(handler, event, data):
        if not active():
            notices.clear()
        elif not event.from_user or event.from_user.id not in admins:
            if not event.text or not event.from_user or event.from_user.is_bot:
                return
            data["game_paused"] = True
            data["raw_state"] = None
        return await handler(event, data)

    @dp.message.middleware()
    async def matched_command(handler, event, data):
        nonlocal next_cleanup
        if not data.get("game_paused"):
            return await handler(event, data)
        now = time.monotonic()
        if now >= next_cleanup:
            for chat_id in [k for k, end in notices.items() if end <= now]:
                del notices[chat_id]
            next_cleanup = now + 60
        chat_id = event.chat.id
        if notices.get(chat_id, 0) <= now:
            notices[chat_id] = now + (10 if event.chat.type == "private" else 30)
            await event.answer("🛠 Ведутся технические работы." + remaining())
        return

    @dp.callback_query.outer_middleware()
    async def paused_button(handler, event, data):
        if active() and event.from_user.id not in admins:
            return await event.answer("Ведутся технические работы." + remaining(), show_alert=True)
        return await handler(event, data)


def install(dp, db, run, admins, owner, ops):
    issue_id = r"(?i)^\s*выдать\s+(?:айди|ид|id)(?:\s|$)"

    @dp.message(F.text.regexp(issue_id), F.chat.type == "private")
    async def assign_flipe_id(message):
        import flipe_identity
        from psycopg2.errors import UniqueViolation
        actor = message.from_user.id
        if not owner(actor):
            return await message.answer("Выдавать Flipe ID может только владелец.")
        parts = message.text.split()
        if (len(parts) != 4 or not re.fullmatch(r"@?[A-Za-z0-9_]{1,32}",parts[2])
                or not re.fullmatch(r"#?[1-9][0-9]{0,11}",parts[3])):
            return await message.answer("Пример: выдать айди @username 7777777\nОт 1 до 12 цифр без нуля в начале.")
        target = "@" + parts[2].lstrip("@")
        number = int(parts[3].lstrip("#"))

        def save():
            with tg.transaction(db) as c:
                if not tg.once(c,actor,f"assign_id:{message.chat.id}:{message.message_id}"):
                    return "Эта команда уже обработана."
                return flipe_identity.assign(c,actor,target,number)
        try:
            reply = await run(save)
        except ValueError as exc:
            reply = str(exc)
        except UniqueViolation:
            reply = "Flipe ID уже занят. Выберите другой."
        except Exception:
            logging.exception("Flipe ID assignment failed")
            reply = "Не удалось подтвердить выдачу. Проверьте карточку игрока."
        await message.answer(reply,parse_mode=None)

    async def correct(handler, event, data):
        if data.get("game_paused"):
            return await handler(event, data)
        text = (event.text or "").strip().casefold()
        if not text:
            return await handler(event, data)
        current = data.get("state")
        active = data.get("raw_state")
        if event.from_user and event.from_user.id in admins and re.match(
            r"^(?:выдать\s+(?:айди|ид|id)|разбан|бан|история|действия|промокод|промо|обнулить|/ban|/unban|выдавать\s+креатора|забрать\s+креатора|админ|помочь\s+админу|/admin|/admin_help|/transfer_\w+|/test_\w+|/tech_\w+|/monitor|/fpkeys|/keydrop|/flippypass_\w+)(?:\s|$)", text
        ):
            if active and current:
                await current.clear()
                data["raw_state"] = None
            return await handler(event, data)
        if text in ("отмена", "стоп", "отменить", "/cancel"):
            import progress_reset
            if event.from_user:progress_reset.cancel(event.from_user.id)
            if current:
                await current.clear()
            return await event.answer(
                "Ввод отменён.",
                reply_markup=keyboard(event.from_user.id)
                if event.chat.type == "private"
                else None,
            )
        if (
            event.chat.type == "private"
            and len(text) >= 4
            and text.isalpha()
            and text not in COMMANDS
            and not active
        ):
            guess = difflib.get_close_matches(text, SIMPLE, 1, 0.8)
            if guess:
                await event.answer("🔎 Открываю «" + guess[0] + "».")
                event = event.model_copy(update={"text": guess[0]}).as_(event.bot)
                text = guess[0]
        if active and (
            text.startswith("/")
            or text.split()[0] in COMMANDS
            or text in COMMANDS
            or re.match(TEAM, text)
            or re.match(ECON, text)
            or any(text == v.casefold() for v in buttons)
            or text
            in {
                "🔙 назад",
                "🪙 обменять койны на баланс",
                "📖 помощь",
                "🎰 казино",
                "💸 флипинг",
                "👥 рефералы",
                "🛟 поддержка",
                "📰 новости",
                "🗳 голосования",
                "🏅 рекорды",
                "📅 сводка",
            }
        ):
            await current.clear()
            data["raw_state"] = None
        return await handler(event, data)

    dp.message.outer_middleware(correct)

    @dp.message(
        F.text.casefold().in_(["настройки", "/menu", "⚙️ настройки"]),
        F.chat.type == "private",
    )
    async def settings(m):
        await m.answer(
            "⚙️ Меню, суммы и уведомления\nВыберите кнопки главного меню.",
            reply_markup=config(m.from_user.id),
        )

    @dp.callback_query(F.data.startswith("opt:"), F.message.chat.type == "private")
    async def configure(q):
        u = q.from_user.id
        k = q.data.split(":")[1]
        await q.answer()
        if k == "done":
            return await q.message.answer(
                "💎 FLIPE • ГЛАВНАЯ", reply_markup=keyboard(u)
            )
        if k != "open":
            if k not in [*categories, "short", *map(str, range(len(buttons)))]:
                return

            def toggle():
                with tg.transaction(db) as c:
                    c.execute(
                        "DELETE FROM user_options WHERE uid=%s AND key=%s RETURNING uid",
                        (u, k),
                    )
                    if not c.fetchone():
                        c.execute(
                            "INSERT INTO user_options VALUES(%s,%s) ON CONFLICT DO NOTHING",
                            (u, k),
                        )
                    c.execute("SELECT key FROM user_options WHERE uid=%s", (u,))
                    return {r[0] for r in c.fetchall()}

            options[u] = await run(toggle)
        await q.message.edit_text(
            "⚙️ Меню, суммы и уведомления\nВыберите кнопки главного меню.",
            reply_markup=config(u),
        )

    @dp.message(F.text.regexp(TEAM), F.chat.type == "private")
    @dp.message(F.text.regexp(ECON), F.chat.type == "private")
    @dp.callback_query(F.data.startswith("eco:"), F.message.chat.type == "private")
    @dp.callback_query(F.data.startswith("team:"), F.message.chat.type == "private")
    async def district_action(event):
        q = isinstance(event, CallbackQuery)
        m = event.message if q else event
        u = event.from_user.id
        if q:
            await event.answer()
        team = event.data.startswith("team:") if q else bool(re.match(TEAM, m.text))
        parts = (
            event.data.split(":")[1:] if q else m.text.replace("📱 SIM", "сим").split()
        )
        op = parts[0].lower()

        def handle():
            with tg.transaction(db) as c:
                if team:
                    c.execute("SELECT 1 FROM users WHERE user_id=%s AND banned=1", (u,))
                    if c.fetchone():
                        raise ValueError("Доступ ограничен.")
                    reply = staff(c, u, parts, u in admins, owner(u), ops)
                else:
                    c.execute(
                        "SELECT 1 FROM users WHERE user_id=%s AND coalesce(banned,0)=0",
                        (u,),
                    )
                    if not c.fetchone():
                        raise ValueError("Проверьте доступ или нажмите /start.")
                    if q and op == "lot":
                        check(u, "property", ops)
                        i = int(parts[1])
                        c.execute(
                            "SELECT ask,user_id FROM property_detail d JOIN user_apartments a ON a.id=d.id WHERE d.id=%s AND d.offer=%s",
                            (i, parts[2]),
                        )
                        lot = c.fetchone()
                        if not lot or not lot[0]:
                            raise ValueError("Лот недоступен.")
                        token = tg.intent(c, u, "eco", ["купить", i, None, parts[2]])
                        return (
                            f"Квартира №{i} за {tg.fmt(lot[0])} ¢ · продавец {lot[1]}",
                            [[("Купить", "eco:ok:" + token)]],
                        )
                    if q:
                        payload = tg.take(c, u, "eco", parts[1])
                        if not payload:
                            return "Подтверждение истекло или уже использовано.", []
                        check(u, feature(payload[0]), ops)
                        if payload[0] == "swap":
                            check(payload[1], "sim", ops)
                        if payload[0] == "купить":
                            c.execute(
                                "SELECT user_id FROM user_apartments WHERE id=%s",
                                (payload[1],),
                            )
                            check((c.fetchone() or (0,))[0], "property", ops)
                        return d.execute(c, u, payload), []
                    check(u, feature(op), ops)
                    return d.preview(c, u, op, parts)
            if op in ("лимит", "confirm"):
                with tg.transaction(db) as c:
                    refresh(c)
                ops.refresh()
            return reply

        try:
            text, rows = await run(handle)
        except (ValueError, TypeError, IndexError, OverflowError) as e:
            text = (
                str(e)
                if isinstance(e, ValueError)
                and str(e)
                and not str(e).startswith("invalid")
                else "Проверьте формат команды."
            )
            rows = []
        if not team:
            rows.append([("👤 Профиль", "profile_open"), ("‹ Меню", "go:main")])
        if q:
            return await m.edit_text(text, reply_markup=tg.kb(rows) if rows else None)
        await m.answer(text, reply_markup=tg.kb(rows) if rows else None)


def allow_notice(u, text):
    for k, prefixes in {
        "friend": ("🎉 Новый игрок", "🌟 Активный друг"),
        "income": ("💵 FLIPE • ВХОДЯЩИЙ",),
        "sale": (
            "🛒 FLIPE • NFT ПРОДАН",
            "🏠 Квартира №",
            "✅ Вы успешно продали сим-карту",
        ),
    }.items():
        if text.startswith(prefixes):
            return enabled(u, k)
    return True


async def display(make_request, bot, method):
    u = getattr(method, "chat_id", None)
    if u and not enabled(u, "short"):
        changes = {}
        for k in ("text", "caption"):
            s = getattr(method, k, None)
            if isinstance(s, str) and "¢" in s:
                changes[k] = re.sub(
                    r"(?<![\d.,])\d+(?:[ ,]\d{3})*(?= ¢)",
                    lambda m: tg.compact(int(re.sub("[ ,]", "", m[0]))),
                    s,
                )
        if changes:
            method = method.model_copy(update=changes)
    return await make_request(bot, method)


handlers = {
    name: category
    for category, group in {
        "bank": "bank_deposit bank_withdraw",
        "company": "text_company_menu callback_buy_company callback_claim_company callback_upgrade_company",
        "property": "text_flipping refresh_flipping buy_apartment sell_apartment",
        "work": "text_work work_bottles work_metal work_steal sell_resources",
        "stash": "nyachka_actions",
        "bonus": "text_bonus",
    }.items()
    for name in group.split()
}

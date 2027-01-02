"""Telegram-only transaction boundaries and short-lived interaction state."""

import asyncio
import json
import logging
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from secrets import token_urlsafe

from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from admin_operations import restricted_transfer
from collectibles import MAX_BALANCE
from economy_limits import MAX_CASINO_PAYOUT, MAX_PAYOUT
from game_dashboard import operation_context, record_transfer

SCHEMA = """
CREATE TABLE IF NOT EXISTS tg_intents(
 token text PRIMARY KEY, uid bigint NOT NULL, kind text NOT NULL, payload jsonb NOT NULL,
 expires timestamptz NOT NULL DEFAULT now()+interval '5 minutes', used boolean DEFAULT false);
CREATE INDEX IF NOT EXISTS tg_intent_expiry ON tg_intents(expires);
CREATE TABLE IF NOT EXISTS tg_history(uid bigint PRIMARY KEY, joined date NOT NULL, exact boolean NOT NULL, card boolean DEFAULT true);
CREATE TABLE IF NOT EXISTS tg_files(bot bigint, key text, file_id text NOT NULL, PRIMARY KEY(bot,key));
CREATE TABLE IF NOT EXISTS tg_once(uid bigint, ref text, at timestamptz DEFAULT now(), PRIMARY KEY(uid,ref));
CREATE INDEX IF NOT EXISTS tg_once_at ON tg_once(at);
CREATE TABLE IF NOT EXISTS tg_season(id int PRIMARY KEY, ends timestamptz NOT NULL);
INSERT INTO tg_season VALUES(1,now()+interval '20 days') ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS tg_mail(
 id bigserial PRIMARY KEY, uid bigint NOT NULL, body text NOT NULL, tries int DEFAULT 0,
 due timestamptz DEFAULT now());
CREATE INDEX IF NOT EXISTS tg_mail_due ON tg_mail(due);
CREATE INDEX IF NOT EXISTS tg_market_floor ON fp_chat_items(tier,market_price,id)
 WHERE NOT sold AND market_price IS NOT NULL;
"""


def kb(rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows]
    )


def fmt(n):
    return f"{int(n):,}".replace(",", " ")


def compact(n):
    for scale, label in [(10**21, "секст"), (10**18, "квин"), (10**15, "квд"), (10**12, "трлн"), (10**9, "млрд"), (10**6, "млн")]:
        if abs(n) >= scale:
            return f"{Decimal(n) / scale:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " " + label
    return fmt(n)


def clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}"


def reset_in():
    return clock(86400 - int(time.time()) % 86400)


def local_time(stamp):
    return stamp.astimezone(timezone(timedelta(hours=6))).strftime("%d.%m.%Y · %H:%M")


@contextmanager
def transaction(get_db):
    with get_db() as db:
        try:
            yield db.cursor()
            db.commit()
        except Exception:
            db.rollback()
            raise


def intent(c, uid, kind, payload):
    token = token_urlsafe(12)
    c.execute(
        "INSERT INTO tg_intents(token,uid,kind,payload) VALUES(%s,%s,%s,%s)",
        (token, uid, kind, json.dumps(payload)),
    )
    return token


def take(c, uid, kind, token):
    c.execute(
        """UPDATE tg_intents SET used=true WHERE token=%s AND uid=%s AND kind=%s
        AND NOT used AND expires>clock_timestamp() RETURNING payload""",
        (token, uid, kind),
    )
    row = c.fetchone()
    return row[0] if row else None


def once(c, uid, ref):
    c.execute(
        "INSERT INTO tg_once(uid,ref) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING uid", (uid, ref)
    )
    return bool(c.fetchone())


def claim_delivery(get_db,uid,ref):
    with transaction(get_db) as c:
        return once(c,uid,"delivery:"+ref)


def mail(c, uid, body):
    c.execute("INSERT INTO tg_mail(uid,body) VALUES(%s,%s)", (uid, body))


def reserve_mail(get_db):
    with transaction(get_db) as c:
        c.execute("""UPDATE tg_mail SET due=now()+interval '2 minutes',tries=tries+1
          WHERE id IN (SELECT id FROM tg_mail WHERE due<=now() AND tries<12
          ORDER BY due LIMIT 8 FOR UPDATE SKIP LOCKED) RETURNING id,uid,body""")
        return c.fetchall()


async def delivery(get_db, bot):
    def finish(ids, clean):
        with transaction(get_db) as c:
            if ids:
                c.execute("DELETE FROM tg_mail WHERE id=ANY(%s)", (ids,))
            if clean:
                c.execute("""DELETE FROM tg_once WHERE at<now()-interval '2 days';
                    DELETE FROM tg_intents WHERE expires<now()-interval '1 hour';
                    DELETE FROM tg_mail WHERE tries>=12 AND due<now()-interval '1 day'""")

    n = 0
    while True:
        try:
            if n % 5 == 0:
                await asyncio.to_thread(recover, get_db)
            ids = []
            for i, uid, body in await asyncio.to_thread(reserve_mail, get_db):
                try:
                    await bot.send_message(uid, body)
                except TelegramForbiddenError:
                    pass
                except TelegramAPIError:
                    continue
                ids.append(i)
            if ids or not n:
                await asyncio.to_thread(finish, ids, not n)
            n = (n + 1) % 300
        except Exception:
            logging.exception("Telegram notification queue")
        await asyncio.sleep(6)


class Restricted(Exception):
    pass


def transfer(*args, **kwargs):
    try:
        return _transfer(*args, **kwargs)
    except Restricted as e:
        return str(e), None


def _transfer(
    get_db, uid, ref, target=None, amount=None, token=None, repeat=False, threshold=10**12, reply=None
):
    from flippy_chat import record_progress
    from flippy_pass_admin import resolve_player

    with transaction(get_db) as c:
        if token:
            payload = take(c, uid, "pay", token)
            if not payload:
                return "Подтверждение уже использовано или истекло.", None
            target, amount, quoted = payload
        elif repeat:
            c.execute(
                "SELECT recipient,amount FROM game_transfer_log WHERE sender=%s ORDER BY id DESC LIMIT 1",
                (uid,),
            )
            row = c.fetchone()
            if not row:
                return "Вы ещё не отправляли переводы.", None
            target, amount = row
        elif isinstance(target, str):
            try:
                target, _ = resolve_player(c, target)
            except ValueError as exc:
                return str(exc), None
        if target == uid:
            return "Нельзя перевести деньги себе.", None
        c.execute(
            """SELECT user_id,COALESCE(balance,0),username,custom_name,COALESCE(banned,0)
          FROM users WHERE user_id IN (%s,%s) ORDER BY user_id FOR UPDATE""",
            (uid, target),
        )
        users = {i: (b, n, d, ban) for i, b, n, d, ban in c.fetchall()}
        if len(users) != 2 or any(x[3] for x in users.values()):
            return "Игрок недоступен.", None
        error = restricted_transfer(c, uid, target)
        if error:
            raise Restricted(error)
        bal = users[uid][0]
        if token and quoted != bal:
            return "Баланс изменился. Проверьте перевод заново.", None
        if amount == "all":
            amount = bal
        if not isinstance(amount, int) or amount < 1 or amount > bal:
            return "Недостаточно средств или неверная сумма.", None
        if users[target][0] > MAX_BALANCE - amount:
            return "Превышен лимит баланса получателя.", None
        if not once(c, uid, "pay:" + ref):
            return "Запрос уже обработан. Проверьте историю переводов.", None
        _, name, custom, _ = users[target]
        if reply and not token and reply.id == target:
            name, custom = reply.username, reply.full_name
        label = "@" + name.lstrip("@") if name else "Игрок"
        if custom and custom != name:
            label = f"{custom} ({label})" if name else custom
        label += f" · ID {target}"
        if not token and (repeat or amount >= threshold):
            k = intent(c, uid, "pay", [target, amount, bal])
            return (
                f"💸 FLIPE • ПЕРЕВОД\n\n👤 {label}\nСумма · {fmt(amount)} ¢\nОстанется · {fmt(bal - amount)} ¢\n\nПодтвердите в течение 5 минут.",
                kb([[("Перевести", "pay:yes:" + k), ("Отмена", "pay:no:" + k)]]),
            )
        c.execute(
            """SELECT id FROM game_transfer_log WHERE sender=%s AND recipient=%s AND amount=%s
            AND at>clock_timestamp()-interval '3 seconds' ORDER BY id DESC LIMIT 1""",
            (uid, target, amount),
        )
        if c.fetchone():
            return "Такой перевод уже отправлен. Проверьте историю.", None
        c.execute(
            "UPDATE users SET balance=balance-%s WHERE user_id=%s AND balance>=%s RETURNING balance",
            (amount, uid, amount),
        )
        after = c.fetchone()[0]
        c.execute("UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s", (amount, target))
        record_progress(c, uid, "transfer", amount)
        record_transfer(c, uid, target, amount, bal)
        c.execute("SELECT id,at FROM game_transfer_log WHERE sender=%s ORDER BY id DESC LIMIT 1", (uid,))
        i, at = c.fetchone()
        who = "@" + users[uid][1] if users[uid][1] else str(uid)
        c.execute(
            "INSERT INTO user_logs(user_id,username,action_type,action_details) VALUES(%s,%s,'Перевод',%s),(%s,%s,'Перевод',%s)",
            (uid, users[uid][1], f"−{amount} → {label} №{i}", target, name, f"+{amount} от {who} №{i}"),
        )
        mail(c, target, f"💵 FLIPE • ВХОДЯЩИЙ ПЕРЕВОД\n\nОт {who} · {fmt(amount)} ¢\nОперация №{i}")
        if amount >= ALERT_LIMIT:
            for admin in ALERT_ADMINS:
                mail(c, admin, f"🚨 БОЛЬШОЙ ПЕРЕВОД №{i}\n{who} ({uid}) → {label}\n{fmt(amount)} ¢")
        return (
            f"✅ ПЕРЕВОД ВЫПОЛНЕН\n\n👤 Получатель · {label}\n💵 Сумма · {fmt(amount)} ¢\n💰 Остаток · {fmt(after)} ¢\n\n🧾 Операция №{i}\n📅 {local_time(at)} UTC+6",
            history_buttons(),
        )


ALERT_LIMIT = 10**7
ALERT_ADMINS = ()


def history_buttons():
    return kb(
        [
            [("История", "pay:history"), ("Повторить последний", "pay:repeat")],
            [("‹ Профиль", "profile_open")],
        ]
    )


def history(get_db, uid):
    with transaction(get_db) as c:
        c.execute(
            """SELECT h.id,h.sender,h.recipient,h.amount,h.at,u.username FROM game_transfer_log h
            LEFT JOIN users u ON u.user_id=CASE WHEN h.sender=%s THEN h.recipient ELSE h.sender END
            WHERE h.sender=%s OR h.recipient=%s ORDER BY h.id DESC LIMIT 20""",
            (uid, uid, uid),
        )
        rows = c.fetchall()
    lines = ["🧾 FLIPE • ПЕРЕВОДЫ\n"]
    for i, s, r, a, t, n in rows:
        peer = "@" + n if n else str(r if s == uid else s)
        lines.append(f"№{i} · {local_time(t)}\n{'−' if s == uid else '+'}{fmt(a)} ¢ · {peer}")
    return "\n".join(lines) if rows else "Переводов пока нет."


from contextvars import ContextVar

from aiogram.methods import AnswerCallbackQuery
from aiogram.types import CallbackQuery, Message
from psycopg2 import DataError, IntegrityError, InterfaceError, OperationalError
from psycopg2.pool import PoolError

session_actor = ContextVar("telegram_actor", default=None)
command_times = deque(maxlen=5000)


def slow():
    from collections import defaultdict

    stats = defaultdict(list)
    now = time.monotonic()
    for at, name, ms in list(command_times):
        if now - at < 300:
            stats[name].append(ms)
    return sorted(((round(sum(v) / len(v)), k, len(v)) for k, v in stats.items()), reverse=True)[:6]


def button_name(key):
    if not key:return None
    if key=="admin_back":return "admin_back"
    if key.startswith(("fp:quest","fp:milestone")):return "quest"
    if key.startswith("fp:sell_all"):return "bulk_sale"
    if key.startswith("fp:"):return "collectibles"
    return "other"


def report_button_error(op,exc):
    # Only the action class and code location. Never include tokens, chat IDs or payloads.
    import traceback
    frames=traceback.extract_tb(exc.__traceback__)
    locations=" ".join(f"{f.name}:{f.lineno}" for f in frames[-5:])
    print("button",op,"failed",type(exc).__name__,locations,flush=True)


class InputGate:
    def __init__(self):
        self.busy = set()
        self.busy_notice = {}
        self.recent = {}
        self.groups = {}
        self.acks = set()
        self.last_clean = 0

    async def capture(self, make_request, bot, method):
        if session_actor.get() and isinstance(method, AnswerCallbackQuery):
            key = method.callback_query_id
            if key in self.acks:
                if method.text:
                    await bot.send_message(session_actor.get(), method.text)
                return True
            self.acks.add(key)
        op = operation_context.get()
        if (
            op
            and getattr(method, "chat_id", None) == op[0]
            and op[1]
            in {
                "text_work",
                "work_bottles",
                "work_metal",
                "work_steal",
                "sell_resources",
                "text_company_menu",
                "callback_buy_company",
                "callback_claim_company",
                "callback_upgrade_company",
                "text_casino",
                "text_flipping",
                "buy_apartment",
                "refresh_flipping",
                "text_my_apartments",
                "sell_apartment",
                "text_nyachka_menu",
                "text_quests",
                "text_donate",
                "text_referral",
                "text_bonus",
                "text_top_coins",
            }
            and getattr(method, "text", None)
            and hasattr(method, "reply_markup")
        ):
            markup = method.reply_markup
            if markup is None or isinstance(markup, InlineKeyboardMarkup):
                rows = list(markup.inline_keyboard) if markup else []
                if not any(b.callback_data == "go:main" for row in rows for b in row):
                    rows.append([InlineKeyboardButton(text="‹ Главное меню", callback_data="go:main")])
                    method = method.model_copy(
                        update={"reply_markup": InlineKeyboardMarkup(inline_keyboard=rows)}
                    )
        try:
            result = await make_request(bot, method)
        except TelegramRetryAfter as exc:
            # Retry only an explicitly rejected Telegram request. Never repeat the game action.
            if not session_actor.get() or exc.retry_after>5:
                raise
            await asyncio.sleep(exc.retry_after+0.1)
            result = await make_request(bot, method)
        actor = session_actor.get()
        if actor and isinstance(result, Message) and result.reply_markup and result.chat.id < 0:
            self.groups[result.chat.id, result.message_id] = (actor, time.monotonic())
        return result

    async def __call__(self, handler, event, data):
        u = event.from_user
        if not u:
            return await handler(event, data)
        q = isinstance(event, CallbackQuery)
        msg = event.message if q else event
        now = time.monotonic()
        uid = u.id
        if now - self.last_clean > 60:
            self.busy_notice = {k:v for k,v in self.busy_notice.items() if now-v<60}
            self.recent = {k: v for k, v in self.recent.items() if now - v[0] < 60}
            self.groups = {k: v for k, v in self.groups.items() if now - v[1] < 86400}
            self.last_clean = now
        if q:
            key = event.data or ""
            op=button_name(key)
            if not isinstance(msg, Message):
                return await event.answer("Откройте меню заново.")
            public = key.startswith(("keydrop:", "claim_", "drop_done"))
            if msg.chat.type == "private":
                if msg.chat.id != uid:
                    return await event.answer("Это чужое меню.")
            elif (
                not public
                and not key.startswith(("pay:yes:", "pay:no:"))
                and self.groups.get((msg.chat.id, msg.message_id), (None,))[0] != uid
            ):
                return await event.answer("Откройте своё меню.", show_alert=True)
            # aiogram can expose edit_date as Unix seconds and date as datetime.
            stamp = msg.edit_date if msg.edit_date is not None else msg.date
            touched = stamp.timestamp() if isinstance(stamp, datetime) else float(stamp)
            if not public and time.time() - touched > 86400:
                return await event.answer("Меню устарело. Откройте раздел заново.", show_alert=True)
            if not msg.reply_markup or not any(
                b.callback_data == key for row in msg.reply_markup.inline_keyboard for b in row
            ):
                print("button",op,"missing keyboard",flush=True)
                return await event.answer("Кнопка устарела. Откройте меню заново.",show_alert=True)
        else:
            key = (event.text or "")[:256]
            if event.chat.type != "private" and not key:
                return await handler(event, data)
        at, prev, burst = self.recent.get(uid, (-10, None, 0))
        burst = burst + 1 if now - at < 0.25 else 1
        if uid in self.busy or (now - at < (0.4 if key == prev else (0.09 if q else 0))) or burst > 6:
            if q:
                print("button",op,"busy" if uid in self.busy else "rapid",flush=True)
                try:
                    await event.answer("Подождите завершения действия.")
                finally:
                    self.acks.discard(event.id)
            elif uid in self.busy and msg.chat.type == "private" and now - self.busy_notice.get(uid,-10) > 2:
                self.busy_notice[uid]=now
                await msg.answer("Предыдущее действие ещё выполняется.")
            return
        self.recent[uid] = (now, key, burst)
        self.busy.add(uid)
        token = session_actor.set(uid)
        async def acknowledge():
            if event.id not in self.acks:
                try:
                    await asyncio.wait_for(event.answer(),timeout=2)
                except (TelegramAPIError,TimeoutError) as exc:
                    report_button_error(op,exc)
                    # Do not let a failed Telegram acknowledgement abort a valid action.
                    self.acks.add(event.id)

        wake_ack=asyncio.Event()
        async def delayed_ack():
            try:await asyncio.wait_for(wake_ack.wait(),timeout=.25)
            except TimeoutError:pass
            await acknowledge()

        pending=None
        try:
            if q:
                print("button",op,"accepted",flush=True)
                if key.startswith(("fp:", "me:", "mg:", "pay:", "profile_open", "admin_stats", "admin_back", "go:main")):
                    pending=asyncio.create_task(acknowledge())
                    await asyncio.sleep(0)
                else:
                    pending=asyncio.create_task(delayed_ack())
            result=await handler(event, data)
            return result
        except TimeoutError:
            await msg.answer("Сервер занят. Откройте раздел заново и проверьте результат.")
        except (OperationalError, InterfaceError, IntegrityError, DataError, PoolError) as exc:
            if q:report_button_error(op,exc)
            logging.exception("Temporary database failure in Telegram")
            await msg.answer(
                "Не удалось подтвердить операцию. Проверьте баланс и историю перед повтором."
            )
        except TelegramAPIError as exc:
            if "message is not modified" in str(exc).lower():return
            if q:report_button_error(op,exc)
            if "message is not modified" not in str(exc).lower():
                logging.exception("Telegram request failed")
        finally:
            if pending:
                wake_ack.set()
                await asyncio.gather(pending,return_exceptions=True)
            self.busy.discard(uid)
            session_actor.reset(token)
            if q:
                self.acks.discard(event.id)


async def startup(fn):
    delay = 1
    while True:
        try:
            return await asyncio.to_thread(fn)
        except (OperationalError, InterfaceError, PoolError):
            logging.exception("Database not ready, retrying %s", fn.__name__)
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)


def retired_promo(c, code):
    c.execute("SELECT 1 FROM app_settings WHERE key=%s", ("retired_promo:" + code.strip().upper(),))
    return c.fetchone() is not None


def drop_create(db, uid, chat, mid, count, per):
    if not 0 < per <= MAX_PAYOUT: return None
    with transaction(db) as c:
        if not once(c, uid, f"drop:{chat}:{mid}"):
            return None
        c.execute(
            "UPDATE users SET balance=balance-%s WHERE user_id=%s AND balance>=%s RETURNING user_id",
            (per * count, uid, per * count),
        )
        if not c.fetchone():
            return None
        c.execute(
            "INSERT INTO tg_drops(owner,chat,slots,amount) VALUES(%s,%s,%s,%s) RETURNING id",
            (uid, chat, count, per),
        )
        i = c.fetchone()[0]
        c.execute(
            "INSERT INTO tg_holds(uid,ref,amount) VALUES(%s,%s,%s)", (uid, f"publish:{i}", per * count)
        )
        return i


def drop_claim(db, uid, chat, i):
    with transaction(db) as c:
        # A tap on the published message proves it reached the chat.
        c.execute(
            "DELETE FROM tg_holds WHERE ref=%s AND uid=(SELECT owner FROM tg_drops WHERE id=%s AND chat=%s)",
            (f"publish:{i}", i, chat),
        )
        c.execute("SELECT slots,amount FROM tg_drops WHERE id=%s AND chat=%s FOR UPDATE", (i, chat))
        row = c.fetchone()
        if not row or not row[0]:
            return "Все места заняты.", False
        c.execute("SELECT 1 FROM users WHERE user_id=%s AND coalesce(banned,0)=0 FOR UPDATE", (uid,))
        if not c.fetchone():
            return "Откройте /start в личке.", False
        c.execute(
            "INSERT INTO tg_drop_claims VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING uid", (i, uid)
        )
        if not c.fetchone():
            return "Вы уже получили награду.", False
        c.execute("UPDATE users SET balance=coalesce(balance,0)+%s WHERE user_id=%s", (row[1], uid))
        c.execute("UPDATE tg_drops SET slots=slots-1 WHERE id=%s", (i,))
        return f"🎁 Получено · {fmt(row[1])} ¢", row[0] == 1


SCHEMA += """
CREATE TABLE IF NOT EXISTS tg_drops(id bigserial PRIMARY KEY,owner bigint,chat bigint,slots bigint CHECK(slots>=0),amount bigint CHECK(amount>0));
CREATE TABLE IF NOT EXISTS tg_drop_claims(drop_id bigint,uid bigint, PRIMARY KEY(drop_id,uid));
CREATE INDEX IF NOT EXISTS tg_logs_player ON user_logs(user_id,id);
"""


SCHEMA += """
CREATE TABLE IF NOT EXISTS tg_holds(
 uid bigint NOT NULL,ref text NOT NULL,amount bigint NOT NULL CHECK(amount>0),
 started timestamptz NOT NULL DEFAULT clock_timestamp(),PRIMARY KEY(uid,ref));
CREATE INDEX IF NOT EXISTS tg_holds_time ON tg_holds(started);
"""


def wager_error(balance, amount, multiplier):
    if type(amount) is not int or amount<1 or amount>balance:
        return "Неверная ставка или недостаточно средств."
    limit=min(balance,MAX_CASINO_PAYOUT//multiplier,(MAX_BALANCE-balance)//(multiplier-1))
    if amount>limit:
        return f"Лимит выплаты — {compact(MAX_CASINO_PAYOUT)} ¢ с учётом ставки и свободного места на балансе. Максимальная ставка · {fmt(limit)} ¢."
    return None


def instant_game(db,uid,ref,amount,multiplier,draw):
    with transaction(db) as c:
        c.execute("SELECT balance FROM users WHERE user_id=%s AND coalesce(banned,0)=0 FOR UPDATE",(uid,))
        row=c.fetchone()
        if not row:return "Игра недоступна."
        bal=row[0] or 0
        if amount=="all":amount=bal
        error=wager_error(bal,amount,multiplier)
        if error:return error
        if not once(c,uid,ref):return "Ставка уже обработана."
        payout,details=draw(amount)
        if payout not in (0,amount*multiplier):raise ValueError("Unexpected game payout")
        after=bal-amount+payout
        c.execute("UPDATE users SET balance=%s WHERE user_id=%s",(after,uid))
        return amount,details,after


def reserve_roll(db,uid,ref,amount,multiplier):
    with transaction(db) as c:
        c.execute("SELECT balance FROM users WHERE user_id=%s AND coalesce(banned,0)=0 FOR UPDATE",(uid,))
        row=c.fetchone()
        if not row:return "Игра недоступна."
        error=wager_error(row[0] or 0,amount,multiplier)
        if error:return error
        if not once(c,uid,ref):return "Ставка уже принята."
        c.execute("UPDATE users SET balance=balance-%s WHERE user_id=%s",(amount,uid))
        c.execute("INSERT INTO tg_holds(uid,ref,amount) VALUES(%s,%s,%s)",(uid,ref,amount))
        return None


def reserve(db,uid,ref,amount):
    return reserve_roll(db,uid,ref,amount,3) is None


def finish_hold(c, uid, ref, multiplier):
    c.execute("DELETE FROM tg_holds WHERE uid=%s AND ref=%s RETURNING amount", (uid, ref))
    row = c.fetchone()
    if not row:
        return None
    amount = row[0]
    credit = amount if multiplier is None else amount * multiplier
    if multiplier is not None and credit > MAX_CASINO_PAYOUT:
        raise ValueError("Превышен лимит выигрыша")
    c.execute(
        "UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s AND coalesce(balance,0)<=%s RETURNING balance",
        (credit,uid,MAX_BALANCE-credit),
    )
    credited=c.fetchone()
    if not credited:
        # A concurrent credit can fill the wallet while Telegram rolls the dice.
        pending=ref if ref.startswith("credit:") else "credit:"+ref
        c.execute("INSERT INTO tg_holds(uid,ref,amount) VALUES(%s,%s,%s)",(uid,pending,credit))
        if pending!=ref:
            mail(c,uid,f"Выплата {fmt(credit)} ¢ сохранена. Освободите место на балансе. Бот повторит зачисление автоматически.")
        return None
    balance=credited[0]
    if ref.startswith("credit:"):
        mail(c,uid,f"✅ Отложенная выплата · {fmt(credit)} ¢ зачислена.")
    elif multiplier is None:
        mail(c, uid, f"↩️ FLIPE • ВОЗВРАТ\n\nОперация не завершилась. Возвращено {fmt(amount)} ¢.")
    return balance


def settle_roll(db, uid, ref, multiplier):
    if multiplier not in (0, 2, 3, None):
        raise ValueError("Invalid result")
    with transaction(db) as c:
        return finish_hold(c, uid, ref, multiplier)


def recover(db):
    with transaction(db) as c:
        c.execute("""SELECT uid,ref FROM tg_holds WHERE started<now()-interval '3 minutes'
                     ORDER BY started LIMIT 25 FOR UPDATE SKIP LOCKED""")
        pending = c.fetchall()
        for uid, ref in pending:
            if ref.startswith("publish:"):
                c.execute("DELETE FROM tg_drops WHERE id=%s RETURNING slots", (int(ref.split(":")[1]),))
                if not c.fetchone():
                    raise RuntimeError("Missing unpublished drop")
            finish_hold(c, uid, ref, None)
        return len(pending)


def published(db, uid, i):
    with transaction(db) as c:
        c.execute("DELETE FROM tg_holds WHERE uid=%s AND ref=%s", (uid, f"publish:{i}"))

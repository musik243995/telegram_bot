import random
import tg_core as tg
import load_guard
import district
import control
import tg_profile
import tg_admin
import progress_reset
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from collectibles import MAX_BALANCE, parse_amount, parse_price
import re
import time
import os
import hmac
import hashlib
import json
import asyncio
import threading
import logging
import flippy_pass_admin as pass_admin
from ops_monitor import OpsMonitor, ErrorMonitorHandler
from admin_operations import Operations, FEATURES, WEB_FEATURES, FP_FEATURES, bot_feature, restricted_transfer
from game_dashboard import Dashboard, operation_context, USER_WRITE, record_transfer, MAX_UID
from community_hub import CommunityHub, valid_id
from hub_telegram import install_hub, summary_text
from cosmetic_style import refresh_rarity_distribution

ops_monitor=OpsMonitor()
import psycopg2
from psycopg2 import extensions as pg_ext
from psycopg2.pool import ThreadedConnectionPool
from psycopg2.extras import RealDictCursor
from datetime import datetime
from urllib.parse import quote, parse_qsl
from aiogram import F, Bot, Dispatcher, Router
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove, FSInputFile, WebAppInfo
from aiogram.filters import Command, CommandObject
from aiohttp import web
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

def web_origin():
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if not domain and os.getenv("RAILWAY_SERVICE_ID"):
        raise RuntimeError("Generate a public Railway domain before starting Flipe")
    if domain and not re.fullmatch(r"[a-zA-Z0-9.-]+", domain):
        raise RuntimeError("Invalid Railway public domain")
    return "https://" + (domain or "telegram-bot-tg9i.onrender.com")


WEB_ORIGIN = web_origin()
API_TOKEN = os.getenv("BOT_TOKEN")
if not API_TOKEN:
    raise RuntimeError("BOT_TOKEN не задан в переменных окружения")

bot = Bot(token=API_TOKEN)
router = Router()
dp = Dispatcher()


# --- ЗАЩИТА ОТ ДВОЙНОГО ОТКРЫТИЯ КЕЙСА ---
# Минимальный интервал между открытиями кейсов одного пользователя (сек).
# Проверяется в БД по users.last_case_open_ts, поэтому работает при любом кеше клиента.
CASE_OPEN_COOLDOWN = 5.0

class AdminStates(StatesGroup):
    waiting_for_broadcast = State()
    waiting_for_balance_change = State()
    waiting_for_coin_exchange = State()
    waiting_for_donate_pass = State()
    waiting_for_legacy_pass = State()
    waiting_for_creator_promo = State()
    waiting_for_admin_creator_promo = State()

# --- АНТИСПАМ ФИЛЬТРЫ ---
original_send_message = bot.send_message
original_send_photo = bot.send_photo

STOP_WORDS = [
    "special premium offers", "premium videos", "fresihbot_bot", 
    "video club", "strawberries", "referral reward levels", 
    "age confirmation", "terms of use", "100 stars =", "250 stars =", "500 stars =", "1000 stars ="
]

async def filtered_send_message(chat_id, text, *args, **kwargs):
    if text:
        text_lower = str(text).lower()
        if any(word in text_lower for word in STOP_WORDS):
            return None
    if not control.allow_notice(chat_id,str(text)):return None
    return await original_send_message(chat_id, text, *args, **kwargs)

async def filtered_send_photo(chat_id, photo, caption=None, *args, **kwargs):
    if caption:
        caption_lower = str(caption).lower()
        if any(word in caption_lower for word in STOP_WORDS):
            return None
    return await original_send_photo(chat_id, photo, caption=caption, *args, **kwargs)

bot.send_message = filtered_send_message
bot.send_photo = filtered_send_photo

work_cooldowns = {}
game_cooldowns = {}
gang_rob_cooldowns = {}
BIG_TRANSFER_THRESHOLD = 10_000_000

ADMIN_IDS = list(dict.fromkeys(
    int(value)
    for key in ("FLIPE_ADMIN_IDS", "FLIPE_EXTRA_ADMIN_IDS", "FLIPE_ADDITIONAL_ADMIN_IDS")
    for value in os.getenv(key, "").split(",")
    if value.strip().isascii() and value.strip().isdigit() and int(value) > 0
))
tg.ALERT_ADMINS=ADMIN_IDS
tg.ALERT_LIMIT=BIG_TRANSFER_THRESHOLD
RED_NUMBERS = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}

# --- РЕЖИМ ТЕХНИЧЕСКИХ РАБОТ ---
def maintenance_active():
    return operations.cached["maintenance"]

@router.message(Command("tech_on"))
async def enable_maintenance(message: Message):
    if message.from_user.id not in ADMIN_IDS: return
    await asyncio.to_thread(dashboard.initialize)
    await asyncio.to_thread(operations.set,message.from_user.id,"maintenance",{"enabled":True})
    await message.answer("🚨 **Режим тех. работ ВКЛЮЧЕН.** Теперь бот отвечает только администраторам.", parse_mode="MARKDOWN")

@router.message(Command("tech_off"))
async def disable_maintenance(message: Message):
    if message.from_user.id not in ADMIN_IDS: return
    await asyncio.to_thread(dashboard.initialize)
    await asyncio.to_thread(operations.set,message.from_user.id,"maintenance",{"enabled":False})
    await message.answer("✅ **Режим тех. работ ВЫКЛЮЧЕН.** Бот доступен всем.", parse_mode="MARKDOWN")

@router.message(Command("monitor"),F.chat.type=="private")
async def monitor_command(message: Message):
    if not message.from_user or message.from_user.id not in ADMIN_IDS:return
    s=ops_monitor.performance()
    db=s["database"]
    status={"ok":"🟢 Работает","unavailable":"🔴 Недоступна","pending":"⚪ Ожидается проверка"}.get(db["status"],"—")
    if db["at"] and time.time()-db["at"]>90:status="🟠 Данные устарели"
    fmt=lambda v:"—" if v is None else f"{v:g} мс"
    lines=["📊 МОНИТОРИНГ","",f"PostgreSQL: {status}",f"Задержка проверки: {fmt(db['ms'])}"]
    for key,label in (("bot","Telegram"),("web","Web App")):
        m=s["latency"][key]
        lines.extend(["",label+" · последние 5 минут",f"Запросов: {m['count']} · ошибок: {m['errors']}",f"Среднее: {fmt(m['avg'])}",f"P95: {fmt(m['p95'])}"])
    q=load_guard.stats()
    lines.extend(["",f"CPU {q['cpu']}% · память {q['ram']} МиБ",f"Запросов/с {q['rps']} · очередь {q['waiting']} · занято {q['active']}/{q['limit']}",f"Отказов до запуска {q['rejected']}"])
    lines.extend(["","Замер обработки событий, включая анимации. База проверяется каждые 30 секунд."])
    await message.answer("\n".join(lines))


@router.message(Command("transfer_block", "transfer_unblock", "transfer_blocks"),F.chat.type=="private")
async def admin_transfer_control(message: Message):
    if not message.from_user or message.from_user.id not in ADMIN_IDS:return
    parts=message.text.split()
    command=parts[0].split("@",1)[0].lower()
    try:
        if command=="/transfer_blocks":
            if len(parts)!=1:raise ValueError("Формат: /transfer_blocks")
            rows=await asyncio.to_thread(operations.transfer_blocks)
            if not rows:
                await message.answer("Активных блокировок переводов нет.");return
            lines=["🔒 Активные блокировки переводов (до 100)",""]
            for row in rows:
                minutes=max(1,int((row["until"]-time.time()+59)//60))
                name=" ".join(str(row["username"] or row["name"]).split())[:40]
                lines.append(f'{name} · ID {row["uid"]} · {minutes} мин.')
            # Telegram message limit; paginate long lists across messages.
            for start in range(0,len(lines),35):await message.answer("\n".join(lines[start:start+35]),parse_mode=None)
            return
        block=command=="/transfer_block"
        if len(parts)!=(3 if block else 2):
            raise ValueError("Формат: /transfer_block @username 60 или /transfer_unblock @username")
        minutes=int(parts[2]) if block else 0
        if block and minutes<=0:raise ValueError("Срок должен быть больше нуля; для снятия используйте /transfer_unblock")
        await asyncio.to_thread(dashboard.initialize)
        result=await asyncio.to_thread(operations.set_transfer_block,message.from_user.id,parts[1],minutes)
        name=f'{result["username"] or "Игрок"} (ID {result["uid"]})'
        await message.answer(f"🔒 Переводы игрока {name} заблокированы на {minutes} мин." if block else f"✅ Блокировка переводов игрока {name} снята.",parse_mode=None)
    except (ValueError,TypeError,OverflowError) as exc:
        await message.answer(str(exc)[:160] or "Некорректный запрос")


@router.message(Command("test_on", "test_off", "test_status"),F.chat.type=="private")
async def admin_test_mode(message: Message):
    if not message.from_user or message.from_user.id not in ADMIN_IDS:return
    parts=message.text.split();command=parts[0].split("@",1)[0].lower()
    try:
        if command=="/test_status":
            if len(parts)!=1:raise ValueError("Формат: /test_status")
            state=await asyncio.to_thread(operations.refresh)
            lines=["🧪 Режимы функций",""]
            for key,name in FEATURES.items():
                status="🧪 Только админы" if state["testing"].get(key) else ("🟢 Всем" if state["features"][key] else "⏸ Отключено")
                lines.append(f"{name} ({key}): {status}")
            lines.append("\n/test_on код — тест; /test_off код — открыть всем.")
            await message.answer("\n".join(lines));return
        if len(parts)!=2 or parts[1].lower() not in FEATURES:raise ValueError("Укажите код функции. Список: /test_status")
        key=parts[1].lower();enabled=command=="/test_on"
        await asyncio.to_thread(dashboard.initialize)
        await asyncio.to_thread(operations.set,message.from_user.id,"test",{"key":key,"enabled":enabled})
        await message.answer(f"🧪 {FEATURES[key]}: доступно только админам. Используются реальные игровые данные." if enabled else f"✅ {FEATURES[key]}: тестирование завершено, доступно всем (если нет техработ).")
    except (ValueError,TypeError) as exc:
        await message.answer(str(exc)[:160] or "Некорректный запрос")

def admin_help_text(is_owner=False):
    """A read-only guide to real admin commands; no access changes or DB queries."""
    sections=[
        ("🛠 <b>Управление и мониторинг</b>", [
            ("/team","ограничения, история ников, NFT и журнал"),
            ("/admin", "поиск игрока, выдачи, функции и скорость команд"),
            ("/tech_on", "включить техработы — играть смогут только админы"),
            ("/tech_off", "выключить техработы"),
            ("/monitor", "скорость Telegram и Web App, ошибки, состояние БД"),
            ("/daily_admin", "общая суточная сводка игры"),
            ("/test_on cases", "тестирование функции только админами"),
            ("/test_off cases", "завершить тест и открыть функцию всем"),
            ("/test_status", "режимы и коды функций"),
        ]),
        ("🎁 <b>NFT и пасс</b>", [
        ]),
        ("👥 <b>Управление игроками</b>", [
            ("история @username", "история действий игрока (или действия @username)"),
            ("бан @username", "заблокировать игрока"),
            ("разбан @username", "также Telegram ID, #FlipeID или ответ на сообщение. /unban — аналог"),
            ("/transfer_block @username 60", "запретить переводы на 60 минут (в обе стороны)"),
            ("/transfer_unblock @username", "снять запрет переводов"),
            ("/transfer_blocks", "активные блокировки переводов"),
            ("выдавать креатора @username", "назначить креатором"),
            ("забрать креатора @username", "снять статус креатора"),
        ]),
        ("🎟 <b>Промокоды</b>", [
            ("промокод BONUS 1ккк 100", "промокод на 1 млрд, 100 активаций"),
            ("промо BONUS 1ккк 100", "альтернативная команда создания промокода"),
            ("промокод для кр BONUS 1ккк 10", "10 активаций для креаторов"),
        ]),
        ("📣 <b>Поддержка, новости и голосования</b>", [
            ("/support_admin", "список обращений в поддержку"),
            ("/support_reply 123 Текст ответа", "ответ на обращение №123"),
            ("/publish_news Заголовок | Текст", "опубликовать новость"),
            ("/poll Новый кейс? | Да | Нет", "создать голосование (2–6 вариантов)"),
            ("/poll_close 123", "закрыть голосование №123"),
        ]),
        ("⚠️ <b>Сброс прогресса</b>", [
            ("обнулить @username", "без подтверждения сбросить основные денежные ресурсы игрока"),
        ]),
        ("🧭 <b>Дополнительно</b>", [
            ("/myid", "узнать свой Telegram ID"),
            ("/cancel", "отменить ввод в поддерживаемых административных диалогах"),
            ("/admin_help", "открыть этот справочник"),
        ]),
    ]
    if is_owner:
        sections[1][1].extend([
            ("аукцион","выставить NFT из каталога или инвентаря"),
            ("Админ → Администраторы","назначить или снять админа в личном чате"),
            ("/flippypass_grant @username","выдать премиум Флипи-пасса по нику или ID (владелец)"),
            ("/flippypass_status @username","проверить выдачу Флипи-пасса"),
            ("/flippypass_history","последние выдачи и текущий статус"),
            ("/nftpromo КОД 10 winterpepe","создать NFT-промокод"),
            ("/nftme","выдать себе NFT из каталога (только владелец)"),
            ("выдать айди @username 7777777","назначить свободный Flipe ID"),
        ])
    text=["🛡 <b>ПОМОЩЬ АДМИНИСТРАТОРУ</b>","Команды ниже доступны в соответствии с твоими правами. Примеры заменяй на нужного игрока и количество."]
    for title,commands in sections:
        text.append("\n"+title)
        text.extend(f"• <code>{cmd}</code> — {desc}" for cmd,desc in commands)
    text.extend(["\n📲 <b>Кнопки панели «админ»</b>",
        "Статистика, рассылка, баланс, баны, креаторы, промокоды, история, поддержка, новости и опросы. Выдача Флипи-пасса — отдельная кнопка владельца.",
        "В расширенной панели Web App: поиск игроков, экономика, журнал, антиабуз, редактор кейсов, временные коллекции, мониторинг, планировщик, резервные копии и настройки функций.",
        "\n💡 Управляй ботом в личном чате. Команды поддержки, новостей и мониторинга требуют личного чата."])
    return "\n".join(text)


def admin_help_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🛠 Админ-панель",callback_data="admin_back")
    ],[
        InlineKeyboardButton(text="🌐 Расширенная панель",web_app=WebAppInfo(url=WEB_ORIGIN + "/?admin=1"))
    ]])


# Register at dispatcher level so an active support/gift/admin input state cannot
# accidentally consume the help phrase as a ticket reply or payment-related input.
@dp.message(F.from_user.id.in_(ADMIN_IDS), F.text.regexp(r"(?i)^\s*(?:помочь\s+админу|помощь\s+админу)\s*$"))
@dp.message(F.from_user.id.in_(ADMIN_IDS), Command("admin_help","adminhelp"))
async def admin_help_command(message: Message):
    if not message.from_user or message.from_user.id not in ADMIN_IDS:return
    if message.chat.type!="private":
        await message.answer("🛡 Открой личный чат с ботом и напиши «помочь админу».")
        return
    owner=str(message.from_user.id)==os.getenv("FLIPPY_OWNER_ID","")
    await message.answer(admin_help_text(owner),parse_mode="HTML",reply_markup=admin_help_keyboard())


@dp.callback_query(F.data=="admin_help")
async def admin_help_callback(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Только для админов",show_alert=True)
        return
    if not callback.message or callback.message.chat.type!="private":
        await callback.answer("Открой личный чат с ботом",show_alert=True)
        return
    await callback.answer()
    owner=str(callback.from_user.id)==os.getenv("FLIPPY_OWNER_ID","")
    await callback.message.answer(admin_help_text(owner),parse_mode="HTML",reply_markup=admin_help_keyboard())


APARTMENT_NAMES = [
    "Убитая хрущевка на окраине", "Сталинка в центре под ремонт", 
    "Студия в новостройке с черновой отделкой", "Элитный пентхаус с видом на парк", 
    "Бабушатник со старыми коврами", "Апартаменты в бизнес-центре", 
    "Малосемейка с общим балконом", "Просторная евротрешка", 
    "Аварийная квартира в старом фонде", "Люксовая вилла на закрытой территории"
]

def get_private_keyboard(is_creator_flag=False):
    kb = [
        [KeyboardButton(text="Капуста💸")],
        [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="🏆 Топ")],
        [KeyboardButton(text="🥷 Нычка"), KeyboardButton(text="⭐ Донат")],
        [KeyboardButton(text="❄️ Флипи-пасс"), KeyboardButton(text="🎒 Инвентарь")],
        [KeyboardButton(text="📅 Календарь"), KeyboardButton(text="🎟 Кейсы")],
        [KeyboardButton(text="🛒 NFT-маркет"), KeyboardButton(text="📚 Коллекции")],
        [KeyboardButton(text="Прочее")]
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)

def get_cabbage_keyboard():
    kb = [
        [KeyboardButton(text="👷 Работа"), KeyboardButton(text="🎰 Казино")],
        [KeyboardButton(text="💸 Флипинг"), KeyboardButton(text="🏠 Квартиры")],
        [KeyboardButton(text="🏢 Компания по флипингу 💸"), KeyboardButton(text="🏦 Банк")],
        [KeyboardButton(text="🔙 Назад")]
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)

def get_other_keyboard():
    kb = [
        [KeyboardButton(text="🎁 Бонус"), KeyboardButton(text="👥 Рефералы")],
        [KeyboardButton(text="📖 Помощь"), KeyboardButton(text="🪙 Обменять койны на баланс")],
        [KeyboardButton(text="🛟 Поддержка"), KeyboardButton(text="📰 Новости")],
        [KeyboardButton(text="🗳 Голосования"), KeyboardButton(text="🏅 Рекорды")],
        [KeyboardButton(text="📅 Сводка")],
        [KeyboardButton(text="🔙 Назад")]
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)

def get_admin_keyboard(private=False,owner=False):
    return InlineKeyboardMarkup(
        inline_keyboard=([[
            InlineKeyboardButton(text="🌐 Расширенная панель",web_app=WebAppInfo(url=WEB_ORIGIN + "/?admin=1"))
        ],[InlineKeyboardButton(text="🔍 Игрок",callback_data="mg:search"),InlineKeyboardButton(text="🎁 Выдачи",callback_data="mg:audit")],
        *([[InlineKeyboardButton(text="🛡 Администраторы",callback_data="mg:staff:0")]] if owner else []),
        [InlineKeyboardButton(text="📡 Скорость и БД",callback_data="mg:health"),InlineKeyboardButton(text="⚙️ Функции",callback_data="mg:features")],
        [InlineKeyboardButton(text="📖 Помощь админу",callback_data="admin_help")],
        [InlineKeyboardButton(text="🛟 Поддержка",callback_data="hub:admin"),
            InlineKeyboardButton(text="📰 Новости и опросы",callback_data="hub:manage")]] if private else [])+[
            [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
            [InlineKeyboardButton(text="📢 Сделать рассылку", callback_data="admin_broadcast")],
            [InlineKeyboardButton(text="💰 Изменить баланс", callback_data="admin_balance")],
            *([[InlineKeyboardButton(text="👑 Выдать Флипи-пасс", callback_data="admin_flippy_pass")]] if private and owner else []),
            *([[InlineKeyboardButton(text="🎁 Выдать NFT себе", callback_data="onft:menu")]] if private and owner else []),
            *([[InlineKeyboardButton(text="🖤 Создать промокод с лимитным NFT",callback_data="lim:menu")]] if private and owner else []),
            *([[InlineKeyboardButton(text="🔨 Аукционы", callback_data="auc:list:0")]] if private and owner else []),
            [InlineKeyboardButton(text="🚫 Баны / Креаторы", callback_data="admin_ban_menu")],
            [InlineKeyboardButton(text="🎟 Промо для кр", callback_data="admin_creator_promo")],
            [InlineKeyboardButton(text="📋 История игрока", callback_data="admin_history_help")]
        ]
    )

# --- БАЗА ДАННЫХ ---
DATABASE_URL = os.getenv("DATABASE_URL")

# Пул соединений: переиспользуем TCP/TLS/аутентификацию вместо
# установки нового соединения на каждый запрос (это давало задержку 1-2 c)
_db_pool = None
_pool_lock = threading.Lock()
_idle_ts = {}  # id(conn) -> момент возврата в пул

def _init_pool():
    global _db_pool
    if _db_pool is None:
        with _pool_lock:
            if _db_pool is None:
                _db_pool = ThreadedConnectionPool(
                    5, 12,
                    dsn=DATABASE_URL,
                    connect_timeout=5, tcp_user_timeout=15000,
                    keepalives=1, keepalives_idle=30,
                    keepalives_interval=10, keepalives_count=3,
                )
    return _db_pool

class OperationCursor(pg_ext.cursor):
    """Attach trusted operation tags only to wallet-writing statements."""
    def execute(self, query, vars=None):
        op=operation_context.get()
        if op and isinstance(query,str) and USER_WRITE.search(query):
            super().execute("SELECT set_config('flippy.actor',%s,true),set_config('flippy.source',%s,true)",(str(op[0]),op[1][:100]))
        return super().execute(query,vars)

class PooledConnection:
    """Обёртка над соединением из пула.
    close() возвращает соединение в пул, а не закрывает его;
    __del__ подстраховывается, если соединение «забыли» закрыть."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def cursor(self,*args,**kwargs):
        if not args and "cursor_factory" not in kwargs:kwargs["cursor_factory"]=OperationCursor
        return self._conn.cursor(*args,**kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def close(self):
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            p = _init_pool()
            if conn.closed:
                p.putconn(conn, close=True)
                return
            if conn.get_transaction_status() != pg_ext.TRANSACTION_STATUS_IDLE:
                conn.rollback()  # сбрасываем незакрытую транзакцию чтения
            _idle_ts[id(conn)] = time.time()
            p.putconn(conn)
            if conn.closed: _idle_ts.pop(id(conn),None)
        except Exception:
            try:
                if _db_pool is not None:
                    _db_pool.putconn(conn, close=True)
            except Exception:
                pass

def get_db():
    # Подключение к Supabase (PostgreSQL) через пул
    p = _init_pool()
    conn = p.getconn()
    ts = _idle_ts.pop(id(conn), None)
    if conn.closed or (ts is not None and time.time() - ts > 30):
        # Пул мог сохранить отвалившееся соединение — проверяем живость
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.close()
            conn.rollback()
        except Exception:
            p.putconn(conn, close=True)
            conn = p.getconn()
    return PooledConnection(conn)

dashboard=Dashboard(get_db)
hub=CommunityHub(get_db)
operations=Operations(get_db)

def admin_tx_audit(c,actor,action,detail):
    if dashboard.ready and actor in ADMIN_IDS:
        c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",(actor,action,detail[:240]))


def init_db():
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SET LOCAL lock_timeout = '2500ms'")
        cursor.execute("SELECT to_regclass('tg_boot')")
        if cursor.fetchone()[0]:
            cursor.execute("SELECT 1 FROM tg_boot WHERE version=1")
            if cursor.fetchone():return
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                custom_name TEXT DEFAULT NULL,
                balance BIGINT DEFAULT 10000,
                bank_balance BIGINT DEFAULT 0,
                nyachka BIGINT DEFAULT 0,
                invested BIGINT DEFAULT 0,
                bottles INTEGER DEFAULT 0,
                metal INTEGER DEFAULT 0,
                banned INTEGER DEFAULT 0,
                is_creator INTEGER DEFAULT 0,
                gang_name TEXT DEFAULT NULL,
                last_bank_calc REAL,
                last_bonus REAL DEFAULT 0,
                last_salary REAL DEFAULT 0,
                referrer_id BIGINT DEFAULT 0,
                ref_count INTEGER DEFAULT 0,
                stolen INTEGER DEFAULT 0,
                has_pet INTEGER DEFAULT 0,
                has_connections INTEGER DEFAULT 0,
                has_phone INTEGER DEFAULT 0,
                coins BIGINT DEFAULT 0
            )
        """)
        cursor.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='users' AND column_name='cases_opened'")
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS cases_opened INTEGER DEFAULT 0")
        cursor.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='users' AND column_name='last_case_open_ts'")
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_case_open_ts DOUBLE PRECISION DEFAULT 0")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_achievements (
                user_id BIGINT,
                code TEXT,
                claimed INTEGER DEFAULT 0,
                achieved_at REAL,
                PRIMARY KEY (user_id, code)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_sims (
                id SERIAL PRIMARY KEY,
                user_id BIGINT,
                number TEXT,
                price BIGINT,
                category TEXT
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pending_sims (
                user_id BIGINT PRIMARY KEY,
                number TEXT,
                category TEXT,
                price BIGINT,
                created_at REAL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS market_sims (
                id SERIAL PRIMARY KEY,
                seller_id BIGINT,
                seller_name TEXT,
                sim_id INTEGER,
                number TEXT,
                price BIGINT,
                original_price BIGINT,
                category TEXT
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_apartments (
                id SERIAL PRIMARY KEY,
                user_id BIGINT,
                apartment_name TEXT,
                price BIGINT,
                buy_time REAL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_companies (
                user_id BIGINT PRIMARY KEY,
                level INTEGER DEFAULT 1,
                last_claim REAL,
                earned_balance BIGINT DEFAULT 0
            )
        """)
        # REAL (float32) на эпохе ~1.8e9 округляет с шагом 128 секунд — из-за этого
        # прибыль компании «прыгала» вместо посекундного начисления. Переводим на double.
        cursor.execute("""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'user_companies'
                      AND column_name = 'last_claim' AND data_type <> 'double precision'
                ) THEN
                    ALTER TABLE user_companies ALTER COLUMN last_claim TYPE DOUBLE PRECISION USING last_claim::DOUBLE PRECISION;
                END IF;
            END $$;
        """)
        # Остаток от посекундного начисления (в миллионных долях ¢), чтобы за час
        # набегало ровно income, без накопления ошибки округления.
        cursor.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='user_companies' AND column_name='accrual_remainder'")
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE user_companies ADD COLUMN IF NOT EXISTS accrual_remainder BIGINT DEFAULT 0")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                reward BIGINT,
                activations_left INTEGER
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_promo (
                user_id BIGINT,
                code TEXT,
                PRIMARY KEY (user_id, code)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS creator_promo_codes (
                code TEXT PRIMARY KEY,
                reward BIGINT,
                activations_left INTEGER
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS creator_promo_used (
                user_id BIGINT,
                code TEXT,
                PRIMARY KEY (user_id, code)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS update_ideas (
                id SERIAL PRIMARY KEY,
                creator_id BIGINT,
                creator_name TEXT,
                title TEXT,
                body TEXT,
                status TEXT DEFAULT 'pending',
                created_at REAL
            )
        """)
        # --- Битвы кейсов (WebApp) ---
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS case_battles (
                id SERIAL PRIMARY KEY,
                creator_id BIGINT,
                creator_name TEXT,
                opponent_id BIGINT,
                opponent_name TEXT,
                vs_bot INTEGER DEFAULT 0,
                cases TEXT,
                status TEXT DEFAULT 'open',
                creator_items TEXT,
                opp_items TEXT,
                creator_total BIGINT DEFAULT 0,
                opp_total BIGINT DEFAULT 0,
                winner_id BIGINT,
                created_at REAL,
                finished_at REAL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_quests (
                user_id BIGINT,
                day_num INTEGER,
                quest_id INTEGER,
                progress BIGINT DEFAULT 0,
                completed INTEGER DEFAULT 0,
                last_reset_date TEXT,
                PRIMARY KEY (user_id, day_num, quest_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_logs (
                id SERIAL PRIMARY KEY,
                user_id BIGINT,
                username TEXT,
                action_type TEXT,
                action_details TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_inventory (
                id SERIAL PRIMARY KEY,
                user_id BIGINT,
                item_name TEXT,
                price BIGINT,
                sold INTEGER DEFAULT 0,
                item_type TEXT DEFAULT 'normal'
            )
        """)
        # --- Батл-пасс ---
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS battle_pass (
                user_id BIGINT PRIMARY KEY,
                xp BIGINT DEFAULT 0,
                free_cases INTEGER DEFAULT 0,
                donate_pass INTEGER DEFAULT 0,
                claimed_normal TEXT DEFAULT '',
                claimed_donate TEXT DEFAULT ''
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS battle_pass_boosts (
                user_id BIGINT PRIMARY KEY,
                boost INTEGER DEFAULT 0,
                until_ts DOUBLE PRECISION DEFAULT 0
            )
        """)
        # Миграция старых таблиц: REAL (float32) на эпохе ~1.8e9 округляет с шагом
        # 128 секунд — таймер буста «врал». Идемпотентно переводим на точный double.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS battle_pass_daily (
                user_id BIGINT,
                day TEXT,
                track TEXT,
                code TEXT,
                progress BIGINT DEFAULT 0,
                claimed INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, day, track, code)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS battle_pass_settings (
                id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
                started_at DOUBLE PRECISION NOT NULL
            )
        """)
        for table,column in (("battle_pass_boosts","until_ts"),("battle_pass_settings","started_at")):
            cursor.execute("SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s AND column_name=%s",(table,column))
            row=cursor.fetchone()
            if row and row[0]!="double precision":
                cursor.execute(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE DOUBLE PRECISION USING {column}::DOUBLE PRECISION")
        # Глобальные настройки WebApp (состояние музыки и т.п.)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        # Номера сим-карт должны быть уникальны во всей игре:
        # убираем старые дубликаты (оставляем самый ранний) и ставим индексы
        for table,index in (("user_sims","user_sims_number_uniq"),("market_sims","market_sims_number_uniq")):
            cursor.execute("SELECT to_regclass(%s)",(index,))
            if cursor.fetchone()[0] is None:
                cursor.execute(f"DELETE FROM {table} a USING {table} b WHERE a.number = b.number AND a.id > b.id")
                cursor.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {index} ON {table} (number)")

        # Удаляем промокоды 10 и 01, чтобы они не появлялись на сайте
        cursor.execute("DELETE FROM creator_promo_codes WHERE code IN ('10', '01')")

        cursor.execute("UPDATE users SET balance=0 WHERE balance IS NULL")
        cursor.execute("""CREATE TABLE IF NOT EXISTS tg_boot(version int PRIMARY KEY);
            INSERT INTO tg_boot VALUES(1) ON CONFLICT DO NOTHING;""")
        cursor.execute("""DO $$ BEGIN
          IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='users'::regclass AND conname='tg_balance_floor') THEN
            ALTER TABLE users ADD CONSTRAINT tg_balance_floor CHECK(balance>=0) NOT VALID;
          END IF;
        END $$""")
        conn.commit()

def log_user_action(user_id, username, action_type, details):
    try:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO user_logs (user_id, username, action_type, action_details) VALUES (%s, %s, %s, %s)", (user_id, username, action_type, details))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Ошибка логирования: {e}")

def get_current_quest_day():
    epoch_days = int(time.time() // 86400)
    return (epoch_days % 3) + 1

def update_quest_progress(user_id, quest_type, amount=1):
    day_num = get_current_quest_day()
    today_str = datetime.now().strftime("%Y-%m-%d")
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT progress, completed FROM user_quests WHERE user_id = %s AND day_num = %s AND quest_id = %s", (user_id, day_num, quest_type))
    row = cursor.fetchone()
    
    if not row:
        cursor.execute("INSERT INTO user_quests (user_id, day_num, quest_id, progress, completed, last_reset_date) VALUES (%s, %s, %s, 0, 0, %s)", (user_id, day_num, quest_type, today_str))
        progress, completed = 0, 0
    else:
        progress, completed = row

    if completed == 1:
        conn.close()
        return

    new_progress = progress + amount
    reward, is_done = 0, 0

    if day_num == 1:
        if quest_type == 1 and new_progress >= 1_000_000: reward, is_done = 1_500_000, 1
        elif quest_type == 2 and new_progress >= 2_000_000: reward, is_done = 3_000_000, 1
        elif quest_type == 3 and new_progress >= 1: reward, is_done = 1_000_000, 1
    elif day_num == 2:
        if quest_type == 1 and new_progress >= 1: reward, is_done = 1_000_000, 1
        elif quest_type == 2 and new_progress >= 2_000_000: reward, is_done = 3_000_000, 1
        elif quest_type == 3 and new_progress >= 1: reward, is_done = 1_000_000, 1
    elif day_num == 3:
        if quest_type == 1 and new_progress >= 5: reward, is_done = 1_000_000, 1
        elif quest_type == 2 and new_progress >= 5: reward, is_done = 1_000_000, 1
        elif quest_type == 3 and new_progress >= 1_000_000: reward, is_done = 1_500_000, 1

    if is_done == 1 and completed == 0:
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (reward, user_id))
        cursor.execute("UPDATE user_quests SET progress = %s, completed = 1 WHERE user_id = %s AND day_num = %s AND quest_id = %s", (new_progress, user_id, day_num, quest_type))
    else:
        cursor.execute("UPDATE user_quests SET progress = %s WHERE user_id = %s AND day_num = %s AND quest_id = %s", (new_progress, user_id, day_num, quest_type))
    conn.commit()
    conn.close()

async def check_ban_and_register(message: Message, command: CommandObject = None,wallet=False):
    user = message.from_user
    user_id, username = user.id, user.username or user.first_name
    
    if maintenance_active() and user_id not in ADMIN_IDS:
        await message.answer("🛠 **В боте ведутся технические работы!**\nПопробуйте зайти позже.", parse_mode="MARKDOWN")
        return False

    def register():
        with tg.transaction(get_db) as cursor:
            cursor.execute("SELECT banned,username,balance,bank_balance FROM users WHERE user_id=%s",(user_id,))
            row=cursor.fetchone()
            ref=0
            if row is None:
                raw=command.args if command else ""
                if raw and re.fullmatch(r"ref_[0-9]{1,18}",raw) and int(raw[4:])!=user_id:
                    cursor.execute("SELECT user_id FROM users WHERE user_id=%s",(int(raw[4:]),))
                    if cursor.fetchone():ref=int(raw[4:])
                cursor.execute("""INSERT INTO users(user_id,username,balance,last_bank_calc,referrer_id)
                      VALUES(%s,%s,10000,%s,%s) ON CONFLICT DO NOTHING RETURNING banned,username,balance,bank_balance""",
                      (user_id,username,time.time(),ref))
                row=cursor.fetchone()
                if row:
                    cursor.execute("INSERT INTO tg_history(uid,joined,exact) VALUES(%s,(now() AT TIME ZONE 'UTC')::date,true) ON CONFLICT DO NOTHING",(user_id,))
                    if ref:
                        district.reward_ref(cursor,ref,10**9)
                else:
                    cursor.execute("SELECT banned,username,balance,bank_balance FROM users WHERE user_id=%s",(user_id,))
                    row=cursor.fetchone()
            if not row:return None
            if row[1]!=username:cursor.execute("UPDATE users SET username=%s WHERE user_id=%s",(username,user_id))
            if row[0]:return None
            return row[2] or 0,row[3] or 0
    result=await winter_router.winter_run_db(register)
    if result is None:
        await message.answer("🔒 Доступ к игре ограничен.")
        return False
    return result if wallet else True

async def is_creator(user_id: int) -> bool:
    if user_id in ADMIN_IDS: return True
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT is_creator FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        conn.close()
        return row and row[0] == 1
    return await winter_router.winter_run_db(execute_db)

async def smart_answer(message: Message, text: str, reply_markup=None, parse_mode="MARKDOWN"):
    user_id = message.from_user.id
    if message.chat.type == "private":
        kb = reply_markup if reply_markup else control.keyboard(message.from_user.id)
        await message.answer(text, reply_markup=kb, parse_mode=parse_mode)
    else:
        await message.answer(text, reply_markup=ReplyKeyboardRemove(), parse_mode=parse_mode)

async def send_result_media(message: Message, is_win: bool, text: str):
    folder = "win" if is_win else "lose"
    files = [f for f in os.listdir(folder) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.mp4', '.gif'))] if os.path.exists(folder) else []
    if files:
        chosen_file = random.choice(files)
        path = os.path.join(folder, chosen_file)
        input_file = FSInputFile(path)
        try:
            if chosen_file.lower().endswith(('.mp4', '.gif')): await message.answer_animation(input_file, caption=text, parse_mode="MARKDOWN")
            else: await message.answer_photo(input_file, caption=text, parse_mode="MARKDOWN")
            return
        except: pass
    await message.answer(text, parse_mode="MARKDOWN")

def parse_sum(text_val):
    return parse_amount(text_val)

@router.message(Command("myid"))
async def show_my_id(message: Message, state: FSMContext):
    await state.clear()
    uid=message.from_user.id
    number=await winter_router.winter_run_db(winter_router.identity_number,uid)
    await message.answer(f"Flipe ID: {number}\nTelegram ID: {uid}")

@router.message(Command("start"))
async def cmd_start(message: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    if not await check_ban_and_register(message, command): return
    await smart_answer(message, "💎 FLIPE • ГЛАВНАЯ\n\nДобро пожаловать! Нажмите «Профиль» или напишите «помощь».")

@router.message(F.text.casefold().in_(["главное меню", "меню", "🔙 назад", "назад"]))
async def text_main_menu(message: Message, state: FSMContext):
    await state.clear()
    if not await check_ban_and_register(message): return
    await smart_answer(message, "💎 FLIPE • ГЛАВНАЯ")

@router.callback_query(F.data=="go:main",F.message.chat.type=="private")
async def go_main(q:CallbackQuery,state:FSMContext):
    await state.clear()
    await q.answer()
    await q.message.answer("💎 FLIPE • ГЛАВНАЯ",reply_markup=control.keyboard(q.from_user.id))
    try:await q.message.delete()
    except TelegramAPIError:pass

@router.message(F.text.casefold().in_(["капуста💸", "капуста"]))
async def text_cabbage_menu(message: Message):
    if not await check_ban_and_register(message): return
    await message.answer("💸 FLIPE • КАПУСТА\n\nВыберите занятие.", reply_markup=get_cabbage_keyboard())

@router.message(F.text.casefold().in_(["прочее"]))
async def text_other_menu(message: Message):
    if not await check_ban_and_register(message): return
    await message.answer("⚙️ FLIPE • ПРОЧЕЕ\n\nВыберите раздел.", reply_markup=get_other_keyboard())

@router.message(F.text.casefold().in_(["🏅 достижения", "достижения"]))
async def msg_achievements(message: Message):
    if not await check_ban_and_register(message): return
    text, kb = build_achievements_menu(message.from_user.id)
    await message.answer(text, reply_markup=kb)

# --- ОБМЕН КОИНОВ НА БАЛАНС ЧЕРЕЗ БОТА ---
@router.message(F.text.casefold().in_(["🪙 обменять койны на баланс", "обменять койны на баланс", "обменять коины на баланс"]))
async def start_coin_exchange(message: Message, state: FSMContext):
    if not await check_ban_and_register(message): return
    await message.answer(
        "Сколько вы хотите поменять койнов на баланс?\n(1койн-500000¢)\n\n(Введите число или /cancel для отмены)",
        reply_markup=ReplyKeyboardRemove()
    )
    await state.set_state(AdminStates.waiting_for_coin_exchange)

@router.message(F.text.func(lambda t: isinstance(t,str) and (t.strip().casefold() in ("я","профиль","👤 профиль","/cancel") or t.strip().casefold().startswith("пер "))))
async def recover_game_command(message: Message, state: FSMContext):
    await state.clear()
    text=message.text.strip().casefold()
    if text=="/cancel":
        await smart_answer(message,"✅ Режим ввода сброшен.")
    elif text in ("я","профиль","👤 профиль"):
        try:
            await msg_profile(message)
        except Exception:
            import logging
            logging.exception("Profile failed uid=%s",message.from_user.id)
            await message.answer("⚠️ Ошибка загрузки профиля. Код P01.")
    else:
        try:
            await transfer_money(message)
        except Exception:
            import logging
            logging.exception("Transfer failed uid=%s",message.from_user.id)
            await message.answer("⚠️ Ошибка перевода. Проверьте баланс перед повтором. Код T01.")

@router.message(AdminStates.waiting_for_coin_exchange)
async def process_coin_exchange(message: Message, state: FSMContext):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    
    if message.text.casefold() == "/cancel":
        await state.clear()
        await smart_answer(message, "❌ Отменено.")
        return

    try:
        coins_to_exchange = int(message.text.strip().replace(" ", ""))
    except ValueError:
        await message.answer("❌ Пожалуйста, введите корректное число койнов!")
        return

    if coins_to_exchange <= 0:
        await message.answer("❌ Количество должно быть больше нуля!")
        return

    def exchange():
        added_balance = coins_to_exchange * 500_000
        with tg.transaction(get_db) as cursor:
            cursor.execute("""UPDATE users SET coins=coalesce(coins,0)-%s,balance=balance+%s
                WHERE user_id=%s AND coalesce(coins,0)>=%s RETURNING coins""",
                (coins_to_exchange,added_balance,user_id,coins_to_exchange))
            if cursor.fetchone() is None:
                cursor.execute("SELECT coalesce(coins,0) FROM users WHERE user_id=%s",(user_id,))
                return None,(cursor.fetchone() or (0,))[0]
            return added_balance,None
    added_balance,current_coins=await load_guard.db.run(exchange)
    if added_balance is None:
        return await message.answer(f"❌ У вас недостаточно койнов! У вас в наличии: {current_coins} койнов.")
    await state.clear()
    await message.answer(f"Вам начислено {added_balance:,}¢ за {coins_to_exchange} койнов".replace(",", " "))
    await smart_answer(message, "💎 FLIPE • ГЛАВНАЯ")

HELP_TEXT = (
    "📖 FLIPE • ПОМОЩЬ\n\n💎 Профиль и коллекция\n• я · баланс · инвентарь · нфт маркет\n• флипи-пасс · календарь · коллекции\n• история переводов · повторить перевод\n• 1к · 1кк · 1ккк · 1т = 1кккк\n• 1ккккк = 1 квд · 1кккккк = 1 квин\n\n"
    "⚙️ настройки · отмена · сим · обмен @ник мой_ID его_ID\n"
    "🏦 вклады · вклад 1ккк 3 · нычка улучшить\n"
    "🏢 компания · нанять · квартиры · рынок квартир\n"
    "🏠 ремонт 7 · аренда 7 · выставить 7 5ккк · убрать 7\n"
    "❄️ пасс → Мои открытия · уровни 60, 70 и 80\n\n"
    "🎰 Казино (пишите строго по шаблонам):\n"
    "• рул кра [ставка] (или чер, чет, нечет, мал, бол, ряд 1-3, число 0-36)\n"
    "• мины 1ккк 4 · от 3 до 24 мин\n"
        "• покер [ставка]\n"
    "• дартс [ставка] центр (или мимо)\n"
    "• баскет [ставка]\n\n"
    "💰 Переводы и Банк:\n"
    "• пер @юз сумма (или пер вб)\n"
    "• вложить [сумма] / снять [сумма]\n\n"
    "🏆 Рейтинги:\n"
    "• топ — богатейшие игроки\n"
    "• топ койн — игроки с наибольшим количеством койнов\n\n"
    "🥷 Нычка:\n"
    "• нычка положить [сумма]\n"
    "• нычка взять [сумма]\n\n"
    "💸 Раздача:\n"
    "• обранить [сумма] [кол-во людей]\n\n"
    "👷 Работа · 25 действий на уровень, до 500 млн за сдачу"
)

@router.message(F.text.casefold().in_(["помощь", "📖 помощь"]))
async def cmd_help(message: Message):
    if not await check_ban_and_register(message): return
    await message.answer(HELP_TEXT,reply_markup=tg.kb([[("‹ Главное меню","go:main")]]) if message.chat.type=="private" else None)

@router.message(F.text.casefold().in_(["донат", "⭐ донат"]))
async def text_donate(message: Message):
    if not await check_ban_and_register(message): return
    text = (
        "⭐ FLIPE • ДОНАТ\n\n"
        "Привет! Если хочешь задонатить, вот цена:\n"
        "• **1 ⭐ = 3 000 000 000 ¢**\n\n"
        "🛒 *Покупка от 15 зв*\n"
        "✍️ Писать в ЛС к @shaptes"
    )
    await message.answer(text, parse_mode="MARKDOWN")

@router.message(F.text.casefold().in_(["магазин", "🏪 магазин"]))
async def text_shop(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT has_pet, has_connections FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        conn.close()
        return row
    row = await load_guard.db.run(db_action)
    
    has_pet = row[0] if row else 0
    has_conn = row[1] if row else 0

    pet_btn_text = "✅ Куплено" if has_pet else "Купить питомца (35 млн)"
    conn_btn_text = "✅ Куплено" if has_conn else "Купить связи (50 млн)"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=pet_btn_text, callback_data="shop_buy_pet")],
        [InlineKeyboardButton(text=conn_btn_text, callback_data="shop_buy_conn")]
    ])
    text = (
        "🏪 **Магазин улучшений**\n\n"
        "🐾 **Питомца** (+10% к удаче на симку)\n"
        "Стоимость: 35 000 000 ¢\n\n"
        "📞 **Связи** (+15% к удаче на симку)\n"
        "Стоимость: 50 000 000 ¢"
    )
    await message.answer(text, reply_markup=kb, parse_mode="MARKDOWN")

@router.callback_query(F.data.in_(["shop_buy_pet", "shop_buy_conn"]))
async def shop_buy_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    is_pet = (callback.data == "shop_buy_pet")
    cost = 35_000_000 if is_pet else 50_000_000
    field_name = "has_pet" if is_pet else "has_connections"

    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(f"SELECT balance, {field_name} FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        row = cursor.fetchone()
        if not row:
            conn.close()
            return "❌ Пользователь не найден"

        balance, already_bought = row[0], row[1]
        if already_bought == 1:
            conn.close()
            return "⚠️ У вас это уже куплено!"

        if balance < cost:
            conn.close()
            return "У тя денег нет, ты шо 🤡"

        cursor.execute(f"UPDATE users SET balance = balance - %s, {field_name} = 1 WHERE user_id = %s", (cost, user_id))
        conn.commit()

        cursor.execute(f"SELECT has_pet, has_connections FROM users WHERE user_id = %s", (user_id,))
        r_new = cursor.fetchone()
        conn.close()
        return r_new
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)
    r_new = result


    hp, hc = r_new[0], r_new[1]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Куплено" if hp else "Купить питомца (35 млн)", callback_data="shop_buy_pet")],
        [InlineKeyboardButton(text="✅ Куплено" if hc else "Купить связи (50 млн)", callback_data="shop_buy_conn")]
    ])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except:
        pass
    await callback.answer("🎉 Успешная покупка!", show_alert=True)



@router.message(F.text.regexp(r"(?i)^/?обранить(?:@\w+)?\s+(\d+[ккмилн]*)\s+(\d+)$"))
async def cmd_obran(message: Message):
    if not await check_ban_and_register(message): return
    parts = message.text.split()
    if len(parts) < 3:
        return await message.answer("❌ Формат: обранить [сумма] [кол-во людей]\nПример: обранить 10кк 10")
    
    raw_sum, count_str = parts[1], parts[2]
    amount = parse_price(raw_sum)
    try:
        count = int(count_str)
    except:
        count = 0

    if not amount or amount <= 0 or count <= 0:
        return await message.answer("❌ Неверная сумма или количество людей!")

    per_person = amount // count
    remainder = amount - per_person * count  # остаток вернём тому, кто обранил
    if per_person <= 0:
        return await message.answer("❌ Сумма слишком мала для такого количества людей!")

    if amount > 99_999_999_999:
        return await message.answer("❌ Слишком большая сумма!")

    effective=per_person*count
    drop_id=await load_guard.db.run(tg.drop_create,get_db,message.from_user.id,message.chat.id,message.message_id,count,per_person)
    if not drop_id:return await message.answer("Недостаточно средств или запрос уже обработан.")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤲 Подобрать", callback_data=f"claim_{drop_id}")]
    ])

    uname = message.from_user.username or message.from_user.first_name
    await message.answer(f"🎁 FLIPE • РАЗДАЧА\n\nОрганизатор · {uname}\nВсего · {tg.fmt(effective)} ¢\nМест · {count}\nКаждому · {tg.fmt(per_person)} ¢",reply_markup=kb)
    await load_guard.db.run(tg.published,get_db,message.from_user.id,drop_id)

@router.callback_query(F.data.startswith("claim_"))
async def callback_claim_drop(callback: CallbackQuery):
    drop_id = callback.data.split("_", 1)[1]
    if not drop_id.isdigit() or len(drop_id)>18:return await callback.answer("Устаревшая раздача.")
    text,done=await load_guard.db.run(tg.drop_claim,get_db,callback.from_user.id,callback.message.chat.id,int(drop_id))
    await callback.answer(text,show_alert=True)
    if done:await callback.message.edit_text("🎁 FLIPE • Раздача завершена. Все места заняты.")

@router.callback_query(F.data == "drop_done")
async def callback_drop_done(callback: CallbackQuery):
    await callback.answer("❌ Все разобрали:( ", show_alert=True)

@dp.message(F.text.casefold().in_(["📜 квесты","квесты","задания","забрать xp","забрать хп","забрать все xp","забрать все хп","/quests","/claimxp"]))
async def text_quests(message: Message):
    if message.chat.type!="private":
        return await message.answer("Откройте задания в личных сообщениях бота командой /quests.")
    if not await check_ban_and_register(message): return
    if message.text.casefold().startswith(("забрать ","/claimxp")):
        return await winter_router.take_xp(message,message.from_user.id,"all",False)
    await winter_router.quest_menu(message,message.from_user.id,edit=False)

@router.message(F.text.casefold().in_(["🥷 нычка", "нычка", "заначка"]))
async def text_nyachka_menu(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT nyachka FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        level,cap=district.capacity(cursor,user_id)
        nyachka = row[0] if row and row[0] is not None else 0
        conn.close()
        return level,cap,nyachka
    level,cap,nyachka = await load_guard.db.run(db_action)
    text = f"🥷 FLIPE • НЫЧКА\n\nУр. {level}/10 · нычка улучшить\n💰 В нычке: {nyachka:,} / {cap:,} ¢ (скрыто от топа)\n\nКоманды:\n• нычка положить [сумма]\n• нычка взять [сумма]".replace(",", " ")
    await message.answer(text, parse_mode="MARKDOWN")

@router.message(F.text.regexp(r"(?i)^нычка\s+(положить|взять|снять)\s+(.+)"))
async def nyachka_actions(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    parts = message.text.split()
    action, amount = parts[1].lower(), parse_price(parts[2])
    if not amount or amount <= 0:
        await message.answer("❌ Неверная сумма!")
        return
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT balance, nyachka FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        u_row = cursor.fetchone()
        bal, nyach = u_row[0], (u_row[1] or 0)
    
        if action == "положить":
            if nyach+amount>district.capacity(cursor,user_id)[1]:
                conn.close()
                return "Лимит нычки. Команда «нычка улучшить»."
            if bal < amount:
                conn.close()
                return "❌ Недостаточно наличных!"
            cursor.execute("UPDATE users SET balance = balance - %s, nyachka = coalesce(nyachka,0) + %s WHERE user_id = %s", (amount, amount, user_id))
            conn.commit()
            conn.close()
            update_quest_progress(user_id, 3, amount if get_current_quest_day() == 2 else 1)
            return f"🥷 Спрятано в нычку: {amount:,} ¢".replace(",", " ")
        else:
            if nyach < amount:
                conn.close()
                return "❌ В нычке нет столько!"
            cursor.execute("UPDATE users SET nyachka = nyachka - %s, balance = balance + %s WHERE user_id = %s", (amount, amount, user_id))
            conn.commit()
            conn.close()
            return f"🥷 Забрано из нычки: {amount:,} ¢".replace(",", " ")
    text=await load_guard.db.run(db_action)
    await message.answer(text)

@router.message(F.text.casefold().in_(["🔫 банда", "банда"]))
async def text_gang_menu(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT gang_name FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        gang = row[0] if row else None
        conn.close()
        return gang
    gang = await load_guard.db.run(db_action)
    
    gang_text = f"Ваша банда: {gang}" if gang else "Вы не состоите в банде."
    
    if not gang:
        kb_rows = [[InlineKeyboardButton(text="🔫 Вступить в банду", callback_data="join_gang")]]
    else:
        kb_rows = [[InlineKeyboardButton(text="👥 Братья", callback_data="gang_brothers")]]
    
    kb_rows.append([InlineKeyboardButton(text="🏦 Ограбить банк (КД 1ч)", callback_data="gang_rob_bank")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await message.answer(f"🔫 Бандитская система:\n\n{gang_text}\n\nОграбление банка доступно раз в час. Шанс успеха 80% (награда 1.5 млн ¢).", reply_markup=kb)

@router.callback_query(F.data == "join_gang")
async def callback_join_gang(callback: CallbackQuery):
    user_id = callback.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET gang_name = 'Уличные волки' WHERE user_id = %s", (user_id,))
        conn.commit()
        conn.close()
    await load_guard.db.run(db_action)
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Братья", callback_data="gang_brothers")],
        [InlineKeyboardButton(text="🏦 Ограбить банк (КД 1ч)", callback_data="gang_rob_bank")]
    ])
    try:
        await callback.message.edit_text("🔫 Бандитская система:\n\nВаша банда: Уличные волки\n\nОграбление банка доступно раз в час. Шанс успеха 80% (награда 1.5 млн ¢).", reply_markup=kb)
    except: pass
    await callback.answer("🔫 Вы вступили в банду 'Уличные волки'!", show_alert=True)

@router.callback_query(F.data == "gang_brothers")
async def callback_gang_brothers(callback: CallbackQuery):
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT custom_name, username FROM users WHERE gang_name = 'Уличные волки'")
        members = cursor.fetchall()
        conn.close()
        return members
    members = await load_guard.db.run(db_action)
    
    text = "👥 Братья по банде 'Уличные волки':\n\n"
    for idx, (c_name, uname) in enumerate(members, 1):
        name = c_name if c_name else (uname if uname else "Брат")
        text += f"{idx}. {name}\n"
        
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Назад", callback_data="gang_back")]
    ])
    try:
        await callback.message.edit_text(text, reply_markup=kb)
    except: pass
    await callback.answer()

@router.callback_query(F.data == "gang_back")
async def callback_gang_back(callback: CallbackQuery):
    user_id = callback.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT gang_name FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        conn.close()
        return row
    row = await load_guard.db.run(db_action)
    gang = row[0] if row else None
    
    gang_text = f"Ваша банда: {gang}" if gang else "Вы не состоите в банде."
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Братья", callback_data="gang_brothers")],
        [InlineKeyboardButton(text="🏦 Ограбить банк (КД 1ч)", callback_data="gang_rob_bank")]
    ])
    try:
        await callback.message.edit_text(f"🔫 Бандитская система:\n\n{gang_text}\n\nОграбление банка доступно раз в час. Шанс успеха 80% (награда 1.5 млн ¢).", reply_markup=kb)
    except: pass
    await callback.answer()

@router.callback_query(F.data == "gang_rob_bank")
async def callback_gang_rob(callback: CallbackQuery):
    user_id = callback.from_user.id
    now = time.time()
    if now - gang_rob_cooldowns.get(user_id, 0) < 3600:
        await callback.answer("⏳ Банк можно грабить раз в час!", show_alert=True)
        return
    gang_rob_cooldowns[user_id] = now
    success = random.random() < 0.8
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        if success:
            payout = 1_500_000
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (payout, user_id))
            conn.commit()
            conn.close()
            update_quest_progress(user_id, 1, 1)
            return f"🎉 Успех! Украдено {payout:,} ¢!".replace(",", " ")
        else:
            conn.close()
            return "🚨 Вас поймала полиция!"
    text=await load_guard.db.run(db_action)
    await callback.answer(text,show_alert=True)

# --- ПРОФИЛЬ (ВКЛЮЧАЯ КОИНЫ) ---
def format_profile(user_data):
    user_id,display_name,balance,ref_count,is_creat,coins=user_data
    badge=" 🎬" if is_creat==1 else ""
    return (f"👤 Профиль игрока: {display_name}{badge}\n\n"
            f"💵 Баланс наличными: {balance or 0:,} ¢ ({coins} койнов)\n"
            f"👥 Приглашено друзей: {ref_count} шт.").replace(","," ")

# --- ДОСТИЖЕНИЯ ---
ACHIEVEMENTS = {
    "first_case":  {"emoji": "🥉", "name": "Первый кейс",     "desc": "Открыть первый кейс",          "reward": 500_000},
    "cases_10":    {"emoji": "🥈", "name": "Кейсоман",         "desc": "Открыть 10 кейсов",            "reward": 2_000_000},
    "cases_100":   {"emoji": "🥇", "name": "Кейсный магнат",   "desc": "Открыть 100 кейсов",           "reward": 15_000_000},
    "rich_1m":     {"emoji": "💵", "name": "Миллионер",        "desc": "Накопить 1 000 000 ¢",         "reward": 1_000_000},
    "rich_100m":   {"emoji": "💰", "name": "Олигарх",          "desc": "Накопить 100 000 000 ¢",       "reward": 10_000_000},
    "first_sim":   {"emoji": "📱", "name": "Сим-владелец",     "desc": "Сохранить первую сим-карту",   "reward": 2_000_000},
    "sim_legend":  {"emoji": "🌟", "name": "Легенда связи",    "desc": "Выбить легендарную сим-карту", "reward": 25_000_000},
    "market_buy":  {"emoji": "🛒", "name": "Покупатель рынка", "desc": "Купить сим-карту на рынке",    "reward": 5_000_000},
    "upgrade_win": {"emoji": "🎯", "name": "Апгрейдер",        "desc": "Победить в апгрейдере",        "reward": 5_000_000},
    "case_legend": {"emoji": "💎", "name": "Везунчик",         "desc": "Выбить предмет с шансом 5%",   "reward": 30_000_000},
}


def achievement_codes(opened,balance,sim):
    return {code for code,ready in (("first_case",opened>=1),("cases_10",opened>=10),
        ("cases_100",opened>=100),("rich_1m",balance>=10**6),("rich_100m",balance>=10**8),
        ("first_sim",sim)) if ready}


def grant_achievements(cursor,user_id,codes):
    if not codes:return
    rows=",".join(["(%s,%s,0,%s)"]*len(codes))
    now=time.time()
    cursor.execute("INSERT INTO user_achievements (user_id,code,claimed,achieved_at) VALUES "+rows+
                   " ON CONFLICT (user_id,code) DO NOTHING",
                   tuple(v for code in sorted(codes) for v in (user_id,code,now)))


def check_achievements(cursor,user_id,extra=()):
    cursor.execute("""SELECT COALESCE(cases_opened,0),COALESCE(balance,0),
                   EXISTS(SELECT 1 FROM user_sims WHERE user_id=%s) FROM users WHERE user_id=%s""",(user_id,user_id))
    row=cursor.fetchone()
    if row:grant_achievements(cursor,user_id,achievement_codes(*row)|set(extra).intersection(ACHIEVEMENTS))


def get_user_medals(cursor, user_id, limit=3):
    cursor.execute(
        "SELECT code FROM user_achievements WHERE user_id = %s AND claimed = 1 ORDER BY achieved_at LIMIT %s",
        (user_id, limit))
    return " ".join(ACHIEVEMENTS[r[0]]["emoji"] for r in cursor.fetchall() if r[0] in ACHIEVEMENTS)

async def get_card(uid,fallback,toggle=False):
    return await winter_router.winter_run_db(tg_profile.profile,get_db,uid,fallback,toggle)

async def new_profile_text(user_id,fallback,private=True):
    return tg_profile.caption(await get_card(user_id,fallback),private)

async def replace_screen(m,text,markup,mode=None):
    try:
        if m.photo:return await m.edit_caption(caption=text,reply_markup=markup,parse_mode=mode)
        return await m.edit_text(text,reply_markup=markup,parse_mode=mode)
    except TelegramAPIError as exc:
        if "not modified" in str(exc).lower():return
        return await m.answer(text,reply_markup=markup,parse_mode=mode)

@router.callback_query(F.data=="profile_open",F.message.chat.type=="private")
async def cb_profile_open(q:CallbackQuery):
    await q.answer()
    p=await get_card(q.from_user.id,q.from_user.first_name)
    if p and bool(p["card"])!=bool(q.message.photo):
        if await tg_profile.send(q.message,p):
            try:await q.message.delete()
            except TelegramAPIError:pass
    else:
        text,markup=tg_profile.caption(p)
        await replace_screen(q.message,text,markup,"HTML")

@router.callback_query(F.data.in_(["me:stats","me:settings","me:card"]),F.message.chat.type=="private")
async def profile_details(q:CallbackQuery):
    await q.answer()
    p=await get_card(q.from_user.id,q.from_user.first_name,q.data=="me:card")
    if not p:return
    if q.data=="me:stats":
        text=f"📊 FLIPE • СТАТИСТИКА\n\nБаланс · {tg.fmt(p['bal'])} ¢\nКоллекция · {tg.fmt(p['value'])} ¢\nПриглашено · {p['refs']}\n\nСобрано · {p['unique']}/{p['total']}"
        rows=[[("🧾 История переводов","pay:history"),("🏅 Достижения","achievements_menu")]]
    else:
        text="⚙️ FLIPE • НАСТРОЙКИ\n\nПерсональная обложка показывается в личном профиле."
        rows=[[("⚙️ Меню и уведомления","opt:open")],[("Обложка · "+("вкл" if p['card'] else "выкл"),"me:card")],[("🎨 Тема и рамка","fp:style")]]
        if p['fav']!="не выбран":rows.append([("Убрать любимый NFT","fp:favorite:0")])
    await replace_screen(q.message,text,tg.kb(rows+[[("‹ Профиль","profile_open")]]))

@router.message(F.text.casefold().in_(["👤 профиль","профиль","я"]))
async def msg_profile(message: Message):
    if not await check_ban_and_register(message):return
    p=await get_card(message.from_user.id,message.from_user.first_name)
    if message.chat.type=="private":return await tg_profile.send(message,p)
    await message.answer(tg_profile.caption(p,False)[0],parse_mode="HTML")

def build_achievements_menu(user_id):
    conn = get_db()
    cursor = conn.cursor()
    check_achievements(cursor, user_id)  # обновить статусы по текущим данным
    cursor.execute("SELECT code, claimed FROM user_achievements WHERE user_id = %s", (user_id,))
    state = {r[0]: r[1] for r in cursor.fetchall()}
    conn.commit()
    conn.close()
    lines = ["🏅 Достижения — выполняйте цели и забирайте награды!\n"]
    buttons = []
    for code, a in ACHIEVEMENTS.items():
        st = state.get(code, -1)
        if st == 1:
            lines.append(f"{a['emoji']} {a['name']} — ✅ получено")
        elif st == 0:
            lines.append(f"{a['emoji']} {a['name']} — 🎁 награда готова!")
            buttons.append([InlineKeyboardButton(text=f"🎁 Забрать «{a['name']}» (+{a['reward']:,} ¢)".replace(",", " "), callback_data=f"ach_claim_{code}")])
        else:
            lines.append(f"{a['emoji']} {a['name']} — 🔒 {a['desc']}")
    buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="ach_back")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data == "achievements_menu")
async def cb_achievements_menu(callback: CallbackQuery):
    text, kb = await load_guard.db.run(build_achievements_menu,callback.from_user.id)
    try:
        await replace_screen(callback.message,text,kb)
    except Exception:
        try:
            await callback.message.answer(text, reply_markup=kb)
        except Exception:
            pass
    await callback.answer()


@router.callback_query(F.data.startswith("ach_claim_"))
async def cb_ach_claim(callback: CallbackQuery):
    code = callback.data[len("ach_claim_"):]
    if code not in ACHIEVEMENTS:
        await callback.answer("❌ Достижение не найдено", show_alert=True)
        return
    user_id = callback.from_user.id
    a = ACHIEVEMENTS[code]
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE user_achievements SET claimed = 1 WHERE user_id = %s AND code = %s AND claimed = 0",
                       (user_id, code))
        if cursor.rowcount == 0:
            conn.close()
            return "❌ Это достижение уже забрано или ещё не выполнено"
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (a["reward"], user_id))
        check_achievements(cursor, user_id)  # новые достижения могли разблокироваться
        conn.commit()
        conn.close()
        return True
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)

    await callback.answer(f"🎉 «{a['name']}» получено! +{a['reward']:,} ¢".replace(",", " "), show_alert=True)
    text, kb = await load_guard.db.run(build_achievements_menu,user_id)
    try:
        await replace_screen(callback.message,text,kb)
    except Exception:
        pass


@router.callback_query(F.data == "ach_back")
async def cb_ach_back(callback: CallbackQuery):
    text,kb=await new_profile_text(callback.from_user.id,callback.from_user.first_name,callback.message.chat.type=="private")
    try:
        await replace_screen(callback.message,text,kb,"HTML")
    except TelegramAPIError:
        pass
    await callback.answer()

@router.message(F.text.casefold() == "чекнуть")
async def msg_check_profile(message: Message):
    if not await check_ban_and_register(message): return
    if not message.reply_to_message:
        await message.answer("❌ Ответьте этой командой на сообщение игрока.")
        return
    target_id = message.reply_to_message.from_user.id
    text,_=await new_profile_text(target_id,message.reply_to_message.from_user.first_name,False)
    await message.answer(text,parse_mode="HTML")

@router.message(F.text.regexp(r"(?i)^\+ник\s+.+$"))
async def set_custom_nickname(message: Message):
    if not await check_ban_and_register(message): return
    new_name = message.text.split(maxsplit=1)[1].strip()
    if len(new_name) > 20:
        await message.answer("❌ Ник должен быть не длиннее 20 символов.")
        return
    if len(new_name) < 1:
        await message.answer("❌ Укажи ник. Пример: +ник чапа")
        return
    user_id = message.from_user.id
    def db_action():
        conn = get_db(); cursor = conn.cursor()
        cursor.execute("INSERT INTO nick_log(uid,old_name,name) SELECT user_id,custom_name,%s FROM users WHERE user_id=%s AND custom_name IS DISTINCT FROM %s FOR UPDATE",(new_name,user_id,new_name))
        cursor.execute("UPDATE users SET custom_name = %s WHERE user_id = %s", (new_name, user_id))
        conn.commit(); conn.close()
        return None
    await winter_router.winter_run_db(db_action)
    await load_guard.db.run(log_user_action,user_id, message.from_user.username or message.from_user.first_name, "Профиль", f"Установил ник: {new_name}")
    await message.answer(f"✅ Твой ник теперь: {new_name}\n🏆 В топе будет показываться именно он.")

@router.message(F.text.casefold().in_(["🏆 топ", "топ", "топ игроков"]))
async def text_top(message: Message):
    if not await check_ban_and_register(message): return
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        placeholders = ','.join(['%s'] * len(ADMIN_IDS)) if ADMIN_IDS else '0'
        cursor.execute(
            f"SELECT custom_name, username, (balance + bank_balance + invested) as total, is_creator "
            f"FROM users WHERE user_id NOT IN ({placeholders}) ORDER BY total DESC LIMIT 10", 
            tuple(ADMIN_IDS)
        )
        top_list = cursor.fetchall()
        conn.close()
        return top_list
    top_list = await winter_router.winter_run_db(db_action)
    
    text = "🏆 FLIPE • ТОП ИГРОКОВ\n\n"
    if not top_list:
        text += "Пока нет игроков для отображения."
    for idx, (custom_name, uname, total, is_creat) in enumerate(top_list, 1):
        display_name = custom_name if custom_name else (uname if uname else "Игрок")
        safe_name = display_name.replace("_", "\\_").replace("*", "\\*").replace("`", "\\`").replace("[", "\\[")
        badge = " 🎬" if is_creat == 1 else ""
        text += f"{idx}. {safe_name}{badge} — {total:,} ¢\n".replace(",", " ")
        
    await smart_answer(message, text)

def coin_leaderboard():
    # Like the main leaderboard, keep administrators out of the player ranking.
    placeholders = ",".join(["%s"] * len(ADMIN_IDS)) if ADMIN_IDS else "0"
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT custom_name, username, coins FROM users "
            f"WHERE user_id NOT IN ({placeholders}) AND COALESCE(banned, 0) = 0 "
            "AND coins > 0 ORDER BY coins DESC, user_id ASC LIMIT 10",
            tuple(ADMIN_IDS),
        )
        return cursor.fetchall()


@router.message(F.text.regexp(r"(?i)^\s*топ\s+ко[ий]н(?:ы|ов|а)?\s*$"))
async def text_top_coins(message: Message):
    import load_guard
    if not await check_ban_and_register(message): return
    rows = await load_guard.db.run(coin_leaderboard)
    lines = ["🪙 Топ-10 игроков по койнам", ""]
    if not rows:
        lines.append("Пока ни у кого из игроков нет койнов.")
    for idx, (custom_name, username, coins) in enumerate(rows, 1):
        name = " ".join(str(custom_name or username or "Игрок").split()) or "Игрок"
        position = ("🥇", "🥈", "🥉")[idx - 1] if idx <= 3 else f"{idx}."
        lines.append(f"{position} {name} — {coins:,} 🪙".replace(",", " "))
    await message.answer("\n".join(lines), parse_mode=None)


@router.message(F.text.casefold().in_(["👷 работа", "работа", "ферма"]))
async def text_work(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    title,u=await winter_router.winter_run_db(work_snapshot,user_id)
    balance, bottles, metal, stolen = (u[0], u[1], u[2], u[3] or 0) if u else (10000, 0, 0, 0)

    text = (f"👷 FLIPE • РАБОТА\n{title}\nДо 500 млн ¢ за сдачу · остаток сохраняется\n\n"
            f"🍾 Бутылок: {bottles} шт.\n"
            f"⚙️ Металла: {metal} шт.\n"
            f"🥷 Украдено: {stolen} шт.\n"
            f"💰 Наличные: {balance:,} ¢").replace(",", " ")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍾 Собирать бутылки", callback_data="work_bottles")],
        [InlineKeyboardButton(text="⚙ Собирать металл", callback_data="work_metal")],
        [InlineKeyboardButton(text="🥷 Воровать (КД 6с)", callback_data="work_steal")],
        [InlineKeyboardButton(text="💰 Продать ресурсы", callback_data="sell_resources")]
    ])
    await message.answer(text, reply_markup=keyboard, parse_mode="MARKDOWN")

def work_snapshot(user_id,work=None,username=None):
    with tg.transaction(get_db) as cursor:
        if work:
            column,points,quest,detail={
                "bottles":("bottles",1,2,"Собрал 1 бутылку"),
                "metal":("metal",2,1,"Собрал 1 металл"),
                "steal":("stolen",3,None,"Украл 1 предмет стоимостью 10 000 ¢")
            }[work]
            cursor.execute(f"UPDATE users SET {column}=COALESCE({column},0)+1 WHERE user_id=%s",(user_id,))
        title,_=district.career(cursor,user_id,points if work else None)
        cursor.execute("SELECT balance,bottles,metal,COALESCE(stolen,0) FROM users WHERE user_id=%s",(user_id,))
        row=cursor.fetchone()
    if work:
        if quest:update_quest_progress(user_id,quest,1)
        log_user_action(user_id,username,"Работа",detail)
    return title,row


def sell_work_resources(user_id,username):
    with tg.transaction(get_db) as cursor:
        cursor.execute("SELECT bottles,metal,COALESCE(stolen,0) FROM users WHERE user_id=%s FOR UPDATE",(user_id,))
        row=cursor.fetchone()
        if not row:return "❌ Игрок не найден!"
        if not any(row):return "❌ Нет ресурсов для продажи!"
        payout,title=district.sell(cursor,user_id,row)
        cursor.execute("SELECT balance,bottles,metal,stolen FROM users WHERE user_id=%s",(user_id,))
        after=cursor.fetchone()
    log_user_action(user_id,username,"Работа",f"Продал ресурсы на {payout} ¢")
    return payout,title,after


@router.callback_query(F.data == "work_bottles")
async def work_bottles(callback: CallbackQuery):
    user_id = callback.from_user.id
    now = time.time()
    last = work_cooldowns.get(f"b_{user_id}", 0)
    if now - last < 2:
        await callback.answer(f"⏳ Подождите еще {round(2 - (now - last), 1)} сек.!", show_alert=True)
        return
    work_cooldowns[f"b_{user_id}"] = now
    title,(bal,b,m,st)=await winter_router.winter_run_db(work_snapshot,user_id,"bottles",callback.from_user.username or callback.from_user.first_name)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍾 Собирать бутылки", callback_data="work_bottles")],
        [InlineKeyboardButton(text="⚙ Собирать металл", callback_data="work_metal")],
        [InlineKeyboardButton(text="🥷 Воровать (КД 6с)", callback_data="work_steal")],
        [InlineKeyboardButton(text="💰 Продать ресурсы", callback_data="sell_resources")]
    ])
    try: await callback.message.edit_text(f"👷 FLIPE • РАБОТА\n{title}\nДо 500 млн ¢ за сдачу · остаток сохраняется\n\n🍾 Бутылок: {b} шт.\n⚙️ Металла: {m} шт.\n🥷 Украдено: {st} шт.\n💰 Наличные: {bal:,} ¢".replace(",", " "), reply_markup=keyboard)
    except: pass
    await callback.answer("🍾 Вы нашли бутылку!")

@router.callback_query(F.data == "work_metal")
async def work_metal(callback: CallbackQuery):
    user_id = callback.from_user.id
    now = time.time()
    last = work_cooldowns.get(f"m_{user_id}", 0)
    if now - last < 4:
        await callback.answer(f"⏳ Подождите еще {round(4 - (now - last), 1)} сек.!", show_alert=True)
        return
    work_cooldowns[f"m_{user_id}"] = now
    title,(bal,b,m,st)=await winter_router.winter_run_db(work_snapshot,user_id,"metal",callback.from_user.username or callback.from_user.first_name)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍾 Собирать бутылки", callback_data="work_bottles")],
        [InlineKeyboardButton(text="⚙ Собирать металл", callback_data="work_metal")],
        [InlineKeyboardButton(text="🥷 Воровать (КД 6с)", callback_data="work_steal")],
        [InlineKeyboardButton(text="💰 Продать ресурсы", callback_data="sell_resources")]
    ])
    try: await callback.message.edit_text(f"👷 FLIPE • РАБОТА\n{title}\nДо 500 млн ¢ за сдачу · остаток сохраняется\n\n🍾 Бутылок: {b} шт.\n⚙️ Металла: {m} шт.\n🥷 Украдено: {st} шт.\n💰 Наличные: {bal:,} ¢".replace(",", " "), reply_markup=keyboard)
    except: pass
    await callback.answer("⚙️ Металл найден!")

@router.callback_query(F.data == "work_steal")
async def work_steal(callback: CallbackQuery):
    user_id = callback.from_user.id
    now = time.time()
    last = work_cooldowns.get(f"s_{user_id}", 0)
    if now - last < 6:
        await callback.answer(f"⏳ Подождите еще {round(6 - (now - last), 1)} сек.!", show_alert=True)
        return
    work_cooldowns[f"s_{user_id}"] = now
    title,(bal,b,m,st)=await winter_router.winter_run_db(work_snapshot,user_id,"steal",callback.from_user.username or callback.from_user.first_name)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍾 Собирать бутылки", callback_data="work_bottles")],
        [InlineKeyboardButton(text="⚙ Собирать металл", callback_data="work_metal")],
        [InlineKeyboardButton(text="🥷 Воровать (КД 6с)", callback_data="work_steal")],
        [InlineKeyboardButton(text="💰 Продать ресурсы", callback_data="sell_resources")]
    ])
    try: await callback.message.edit_text(f"👷 FLIPE • РАБОТА\n{title}\nДо 500 млн ¢ за сдачу · остаток сохраняется\n\n🍾 Бутылок: {b} шт.\n⚙️ Металла: {m} шт.\n🥷 Украдено: {st} шт.\n💰 Наличные: {bal:,} ¢", reply_markup=keyboard)
    except: pass
    await callback.answer("🥷 Вы украли 1 предмет! Его стоимость: 10 000 ¢")

@router.callback_query(F.data == "sell_resources")
async def sell_resources(callback: CallbackQuery):
    user_id = callback.from_user.id
    sale=await winter_router.winter_run_db(sell_work_resources,user_id,callback.from_user.username or callback.from_user.first_name)
    if isinstance(sale,str):return await callback.answer(sale,show_alert=True)
    payout,title,(new_bal,nb,nm,ns)=sale
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍾 Собирать бутылки", callback_data="work_bottles")],
        [InlineKeyboardButton(text="⚙ Собирать металл", callback_data="work_metal")],
        [InlineKeyboardButton(text="🥷 Воровать (КД 6с)", callback_data="work_steal")],
        [InlineKeyboardButton(text="💰 Продать ресурсы", callback_data="sell_resources")]
    ])
    try: await callback.message.edit_text(f"👷 FLIPE • РАБОТА\n{title}\nДо 500 млн ¢ за сдачу · остаток сохраняется\n\n🍾 Бутылок: {nb} шт.\n⚙️ Металла: {nm} шт.\n🥷 Украдено: {ns} шт.\n💰 Наличные: {new_bal:,} ¢".replace(",", " "), reply_markup=keyboard)
    except: pass
    await callback.answer(f"💰 Продано на {payout:,} ¢!".replace(",", " "), show_alert=True)

COMPANY_LEVELS = {1: {'cost': 5000000000,
     'income': 100000000,
     'name': 'Стартовое агентство',
     'next_cost': 10000000000,
     'next_income': 300000000},
 2: {'cost': 10000000000,
     'income': 300000000,
     'name': 'Районная сеть филиалов',
     'next_cost': 25000000000,
     'next_income': 800000000},
 3: {'cost': 25000000000,
     'income': 800000000,
     'name': 'Корпорация недвижимости',
     'next_cost': 50000000000,
     'next_income': 2000000000},
 4: {'cost': 50000000000,
     'income': 2000000000,
     'name': 'Империя застройки города',
     'next_cost': 100000000000,
     'next_income': 5000000000},
 5: {'cost': 100000000000,
     'income': 5000000000,
     'name': 'Международный холдинг',
     'next_cost': 0,
     'next_income': 0}}

def get_company_data_and_keyboard(user_id):
    """Показывает накопления с посекундным расчётом без потери остатка времени."""
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT level, last_claim, earned_balance "
            "FROM user_companies WHERE user_id = %s",
            (user_id,)
        )
        comp = cursor.fetchone()
        if not comp:
            text = (
                "🏢 FLIPE • КОМПАНИЯ\n\n"
                "У вас еще нет собственной компании.\n"
                "💰 Стоимость покупки: 5 000 000 000 ¢\n"
                "📈 Начальный доход: 100 000 000 ¢ в час (до 24 часов накопительно)."
            )
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🛒 Купить компанию (5 млрд)", callback_data="buy_company")]
            ])
            return text, keyboard

        level, last_claim, earned_bal = comp
        cursor.execute("SELECT staff,collected FROM district WHERE uid=%s",(user_id,))
        staff,collected=cursor.fetchone() or (0,0)
        hourly_income = COMPANY_LEVELS[level]["income"]*(100+5*staff)//100
        total_available = int(earned_bal or 0)

        lvl_info = COMPANY_LEVELS[level]
        upgrade_btn = None
        if level < 5:
            next_lvl_data = COMPANY_LEVELS[level + 1]
            upgrade_cost_str = f"{next_lvl_data['cost']:,}".replace(",", " ")
            next_upgrade_text = f"📈 Прокачать до {level+1} ур. за {upgrade_cost_str} ¢ (будет давать {next_lvl_data['income']*(100+5*staff)//100:,} ¢/ч)".replace(",", " ")
            upgrade_btn = InlineKeyboardButton(text=f"📈 Прокачать компанию (нужно {upgrade_cost_str} ¢)", callback_data="upgrade_company")
        else:
            next_upgrade_text = "⭐️ У вас максимальный 5 уровень компании!"

        per_second_text = f"{hourly_income / 3600:.2f}"
        text = (
            f"🏢 FLIPE • КОМПАНИЯ\n\n"
            f"• Сотрудники {staff}/5 · +{staff*5}% · нанять\n• Собрано {collected:,} ¢\n• Статус: {lvl_info['name']} (Уровень {level}/5)\n"
            f"• Доход: {hourly_income:,} ¢ в час (~{per_second_text} ¢/сек)\n"
            f"• Накоплено прибыли: {total_available:,} ¢ (начисляется каждую секунду, лимит 24ч)\n"
            f"После сбора прибыль снова копится с нуля.\n\n"
            f"{next_upgrade_text}"
        ).replace(",", " ")
        kb_rows = [[InlineKeyboardButton(text=f"💶 Забрать: {total_available:,} ¢".replace(",", " "), callback_data="company_get_profit")]]
        if upgrade_btn:
            kb_rows.append([upgrade_btn])
        return text, InlineKeyboardMarkup(inline_keyboard=kb_rows)
    finally:
        conn.close()

async def refresh_company_view(callback: CallbackQuery, user_id: int):
    """Обновляет сообщение компании ТОЛЬКО правкой текста.
    Никаких повторных отправок: если правка не удалась (устаревшее сообщение и т.п.) —
    просто молча пропускаем, чтобы не спамить новыми сообщениями."""
    text, keyboard = await load_guard.db.run(get_company_data_and_keyboard,user_id)
    try:
        await callback.message.edit_text(text, reply_markup=keyboard)
    except Exception:
        pass  # молча: сообщение не перезасылаем

@router.message(F.text.casefold().in_(["компания", "компания по флипингу", "🏢 компания по флипингу 💸"]))
async def text_company_menu(message: Message):
    if not await check_ban_and_register(message): return
    text, keyboard = await load_guard.db.run(get_company_data_and_keyboard,message.from_user.id)
    await message.answer(text, reply_markup=keyboard, parse_mode="MARKDOWN")

@router.callback_query(F.data == "buy_company")
async def callback_buy_company(callback: CallbackQuery):
    user_id = callback.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        try:
            # Блокируем строку пользователя до конца транзакции
            cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
            row = cursor.fetchone()
            if not row:
                conn.rollback()
                return "❌ Пользователь не найден"
            bal = row[0]
            cursor.execute("SELECT 1 FROM user_companies WHERE user_id = %s", (user_id,))
            if cursor.fetchone():
                conn.rollback()
                return "⚠️ У вас уже есть компания!"
            cost = COMPANY_LEVELS[1]["cost"]
            if bal < cost:
                conn.rollback()
                return "❌ У вас недостаточно наличных для покупки компании (нужно 5 млрд ¢)!"
            cursor.execute("UPDATE users SET balance = balance - %s WHERE user_id = %s AND balance >= %s", (cost, user_id, cost))
            if cursor.rowcount == 0:
                conn.rollback()
                return "❌ Недостаточно средств"
            cursor.execute("INSERT INTO user_companies (user_id, level, last_claim, earned_balance) VALUES (%s, 1, %s, 0)", (user_id, time.time()))
            conn.commit()
        except Exception as e:
            conn.rollback()
            return "❌ Ошибка при покупке компании"
        finally:
            conn.close()
        return True
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)
    await callback.answer("🎉 Вы успешно купили компанию по флипингу 1 уровня!", show_alert=True)
    await refresh_company_view(callback, user_id)


@router.callback_query(F.data == "company_get_profit")
async def callback_claim_company(callback: CallbackQuery):
    user_id = callback.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT earned_balance FROM user_companies WHERE user_id = %s FOR UPDATE",
                (user_id,)
            )
            row = cursor.fetchone()
            if not row:
                conn.rollback()
                return "❌ У вас нет компании."
            earned_bal = row[0]
            if earned_bal <= 0:
                conn.rollback()
                return "❌ Пока еще ничего не накопилось!"

            # Забираем накопленную прибыль
            cursor.execute(
                "UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s",
                (int(earned_bal), user_id)
            )
            if cursor.rowcount == 0:
                conn.rollback()
                return "❌ Не удалось найти ваш баланс."
            district.row(cursor,user_id)
            cursor.execute("UPDATE district SET collected=collected+%s WHERE uid=%s",(earned_bal,user_id))
            # Сбрасываем накопления и ставим отметку времени, чтобы посекундный счет шел с нуля
            cursor.execute(
                "UPDATE user_companies SET last_claim = %s, earned_balance = 0 WHERE user_id = %s",
                (time.time(), user_id)
            )
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"[company] Ошибка клейма для {user_id}: {e!r}")
            return "❌ Не удалось забрать прибыль. Попробуйте ещё раз."
        finally:
            conn.close()
        return earned_bal
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)
    earned_bal = result


    await callback.answer(
        f"💶 Вы успешно забрали прибыль: +{int(earned_bal):,} ¢!".replace(",", " ")
    )
    await refresh_company_view(callback, user_id)


@router.callback_query(F.data == "upgrade_company")
async def callback_upgrade_company(callback: CallbackQuery):
    user_id = callback.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT level, last_claim, earned_balance FROM user_companies WHERE user_id = %s FOR UPDATE", (user_id,))
            comp = cursor.fetchone()
            if not comp:
                conn.rollback()
                return "❌ У вас нет компании."
            level, last_claim, earned_bal = comp
            if level >= 5:
                conn.rollback()
                return "⭐️ У вас уже максимальный уровень компании!"
            now = time.time()
            next_level = level + 1
            upgrade_cost = COMPANY_LEVELS[next_level]["cost"]
            cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
            bal_row = cursor.fetchone()
            if not bal_row:
                conn.rollback()
                return "❌ Пользователь не найден"
            bal = bal_row[0]
            if bal < upgrade_cost:
                conn.rollback()
                return f"❌ Недостаточно средств для прокачки! Нужно {upgrade_cost:,} ¢".replace(",", " ")
            cursor.execute("UPDATE users SET balance = balance - %s WHERE user_id = %s AND balance >= %s", (upgrade_cost, user_id, upgrade_cost))
            if cursor.rowcount == 0:
                conn.rollback()
                return "❌ Недостаточно средств"
            # При прокачке: накопленный баланс остаётся ровно тот же, что был до этого.
            # Ничего не доначисляем — дальше прибыль копится уже по ставке нового уровня, с нуля секунд.
            saved_earned = max(0, int(earned_bal or 0))
            cursor.execute(
                "UPDATE user_companies SET level = %s, last_claim = %s, earned_balance = %s "
                "WHERE user_id = %s RETURNING level, earned_balance",
                (next_level, now, saved_earned, user_id)
            )
            up_row = cursor.fetchone()
            if not up_row or up_row[0] != next_level:
                conn.rollback()
                return "❌ Не удалось прокачать компанию. Попробуйте ещё раз."
            conn.commit()
        except Exception as e:
            conn.rollback()
            return "❌ Ошибка при прокачке компании"
        finally:
            conn.close()
        return next_level
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)
    next_level = result
    await callback.answer(f"📈 Компания успешно прокачана до {next_level} уровня!", show_alert=True)
    await refresh_company_view(callback, user_id)


@router.message(F.text.casefold().in_(["🎰 казино", "казино"]))
async def text_casino(message: Message):
    if not await check_ban_and_register(message): return
    text = (
        "🎰 FLIPE • КАЗИНО\n\n"
        "• рул кра [ставка] (х2)\n"
        "• рул чер [ставка] (х2)\n"
        "• рул чет [ставка] (х2)\n"
        "• рул нечет [ставка] (х2)\n"
        "• рул мал [ставка] (1-18, х2)\n"
        "• рул бол [ставка] (19-36, х2)\n"
        "• рул ряд 1 / ряд 2 / ряд 3 [ставка] (х3)\n"
        "• [число 0-36] [ставка] (х36)\n\n"
        "• мины 1ккк 4 · от 3 до 24 мин\n"
        "• покер [ставка]\n"
        "• дартс [ставка] центр (или мимо)\n"
        "• баскет [ставка]"
    )
    await message.answer(text, parse_mode="MARKDOWN")

@router.message(F.text.regexp(r"(?i)^рул\s+.+"))
async def casino_roulette(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    args = message.text.split()
    if len(args) < 3:
        await message.answer("❌ Ошибка формата! Пример: рул кра 10к")
        return

    target_str = args[1].lower()
    if target_str == "ряд":
        if len(args) < 4 or args[2] not in ["1", "2", "3"]:
            await message.answer("❌ Пример: рул ряд 1 10к")
            return
        row = int(args[2])
        raw_amount_str = args[3].lower()
        target_str = f"ряд {row}"
    else:
        raw_amount_str = args[2].lower()

    valid_exact_targets = ["кра", "чер", "чет", "нечет", "мал", "бол", "1-12", "13-24", "25-36", "ряд 1", "ряд 2", "ряд 3"]
    is_valid = target_str in valid_exact_targets
    if not is_valid:
        try:
            num_val = int(target_str)
            if 0 <= num_val <= 36: is_valid = True
        except: pass

    if not is_valid:
        await message.answer("❌ Неверная ставка! Пишите строго: рул кра, рул чер, рул мал, рул бол, рул 1-12, или число от 0 до 36.")
        return

    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        bal = cursor.fetchone()[0]

        amount = bal if raw_amount_str in ["вб", "все", "all"] else parse_price(raw_amount_str)
        if not amount or amount <= 0 or bal < amount:
            conn.close()
            return "❌ Неверная сумма или недостаточно средств."

        rolled_num = random.randint(0, 36)
        rolled_color = "🟢" if rolled_num == 0 else ("🔴" if rolled_num in RED_NUMBERS else "⚫")

        won, payout = False, 0
        if target_str == "кра" and rolled_num != 0 and rolled_num in RED_NUMBERS: won, payout = True, amount * 2
        elif target_str == "чер" and rolled_num != 0 and rolled_num not in RED_NUMBERS: won, payout = True, amount * 2
        elif target_str == "чет" and rolled_num != 0 and rolled_num % 2 == 0: won, payout = True, amount * 2
        elif target_str == "нечет" and rolled_num != 0 and rolled_num % 2 != 0: won, payout = True, amount * 2
        elif target_str == "мал" and 1 <= rolled_num <= 18: won, payout = True, amount * 2
        elif target_str == "бол" and 19 <= rolled_num <= 36: won, payout = True, amount * 2
        elif target_str == "1-12" and 1 <= rolled_num <= 12: won, payout = True, amount * 3
        elif target_str == "13-24" and 13 <= rolled_num <= 24: won, payout = True, amount * 3
        elif target_str == "25-36" and 25 <= rolled_num <= 36: won, payout = True, amount * 3
        elif target_str == "ряд 1" and rolled_num in [1, 4, 7, 10, 13, 16, 19, 22, 25, 28, 31, 34]: won, payout = True, amount * 3
        elif target_str == "ряд 2" and rolled_num in [2, 5, 8, 11, 14, 17, 20, 23, 26, 29, 32, 35]: won, payout = True, amount * 3
        elif target_str == "ряд 3" and rolled_num in [3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 36]: won, payout = True, amount * 3
        else:
            try:
                if int(target_str) == rolled_num: won, payout = True, amount * 36
            except: pass

        net_profit = payout - amount if won else -amount
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (net_profit, user_id))
        conn.commit()
        cursor.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
        new_bal = cursor.fetchone()[0]
        conn.close()

        update_quest_progress(user_id, 1, amount if get_current_quest_day() == 1 else 0)
        return amount,won,rolled_num,rolled_color,payout,new_bal
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await message.answer(result)
    amount,won,rolled_num,rolled_color,payout,new_bal = result


    if won:
        await send_result_media(message, True, f"🎉 Выпало {rolled_num} {rolled_color}\nВыигрыш: +{payout - amount:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))
    else:
        await send_result_media(message, False, f"🫠 Выпало {rolled_num} {rolled_color}\nПроигрыш: -{amount:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))

@router.message(F.text.regexp(r"(?i)^покер\s+.+"))
async def casino_poker(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    args = message.text.split()
    if len(args) < 2:
        await message.answer("❌ Формат: покер 10к")
        return
    amount = parse_price(args[1])
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        bal = cursor.fetchone()[0]
        if not amount or amount <= 0 or bal < amount:
            conn.close()
            return "❌ Ошибка ставки."

        won = random.choice([True, False])
        net = amount if won else -amount
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (net, user_id))
        conn.commit()
        cursor.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
        new_bal = cursor.fetchone()[0]
        conn.close()

        update_quest_progress(user_id, 3, amount if get_current_quest_day() == 3 else 0)
        return won,new_bal
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await message.answer(result)
    won,new_bal = result

    if won: await message.answer(f"🎉 Победа в покере! +{amount:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))
    else: await message.answer(f"😢 Проигрыш в покере. -{amount:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))

@router.message(F.text.regexp(r"(?i)^дартс\b"))
async def game_darts(message: Message):
    if not await check_ban_and_register(message): return
    args = message.text.split()
    if len(args) < 3 or args[2].lower() not in ["центр", "мимо"]:
        await message.answer("❌ Строгий формат: дартс [ставка] центр ИЛИ дартс [ставка] мимо")
        return

    amount = parse_price(args[1])
    mode = args[2].lower()
    user_id = message.from_user.id
    if not amount or amount <= 0:
        await message.answer("❌ Неверная ставка.")
        return
    ref=f"roll:{message.chat.id}:{message.message_id}"
    if not await asyncio.to_thread(tg.reserve,get_db,user_id,ref,amount):
        return await message.answer("Недостаточно средств или ставка уже принята.")
    try:
        msg_dice=await message.answer_dice(emoji="🎯")
    except Exception:
        await asyncio.to_thread(tg.settle_roll,get_db,user_id,ref,None)
        raise
    dice_val=msg_dice.dice.value
    won=(mode=="центр" and dice_val==6) or (mode=="мимо" and dice_val==1)
    mult=2 if mode=="центр" else 3
    net=amount*(mult-1) if won else -amount
    new_bal=await asyncio.to_thread(tg.settle_roll,get_db,user_id,ref,mult if won else 0)
    if new_bal is None:return
    await asyncio.sleep(3)
    await load_guard.db.run(update_quest_progress,user_id, 2, amount if get_current_quest_day() == 2 else 0)
    if won: await message.answer(f"🎯 Дартс успех! Выигрыш: +{net:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))
    else: await message.answer(f"🎯 Дартс мимо! Потеряно: -{amount:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))

@router.message(F.text.regexp(r"(?i)^баскет\b"))
async def game_basketball(message: Message):
    if not await check_ban_and_register(message): return
    args = message.text.split()
    amount = parse_price(args[1]) if len(args)>1 else None
    if not amount or amount <= 0:
        await message.answer("❌ Формат: баскет [ставка]")
        return
    user_id = message.from_user.id
    ref=f"roll:{message.chat.id}:{message.message_id}"
    if not await asyncio.to_thread(tg.reserve,get_db,user_id,ref,amount):
        return await message.answer("Недостаточно средств или ставка уже принята.")
    try:
        msg_dice=await message.answer_dice(emoji="🏀")
    except Exception:
        await asyncio.to_thread(tg.settle_roll,get_db,user_id,ref,None)
        raise
    won=msg_dice.dice.value in (4,5)
    new_bal=await asyncio.to_thread(tg.settle_roll,get_db,user_id,ref,2 if won else 0)
    if new_bal is None:return
    await asyncio.sleep(3)
    await load_guard.db.run(update_quest_progress,user_id,2,amount if get_current_quest_day()==1 else 0)
    result = "🏀 Гол! +" if won else "🏀 Мимо! -"
    await message.answer(f"{result}{amount:,} ¢\nБаланс: {new_bal:,} ¢".replace(",", " "))


@router.message(F.text.casefold().in_(["🏦 банк", "банк", "баланс"]))
async def text_bank(message: Message):
    wallet=await check_ban_and_register(message,wallet=True)
    if not wallet:return
    balance,bank_balance=wallet
    await message.answer(f"🏦 FLIPE • БАНК\n\n💵 Баланс · {tg.fmt(balance)} ¢\n🏛 В банке · {tg.fmt(bank_balance)} ¢\n\nВложить 1кк  ·  Снять 1кк\nСрочные вклады · «вклады»",
        reply_markup=tg.history_buttons() if message.chat.type=="private" else None)

@router.message(F.text.regexp(r"(?i)^(вложить|вл)\s+.+"))
async def bank_deposit(message: Message):
    if not await check_ban_and_register(message): return
    amount = parse_sum(message.text.split(maxsplit=1)[1])
    if not amount or amount <= 0: return await message.answer("Проверьте сумму. Например, 1кк.")
    user_id = message.from_user.id
    def move_money():
        with tg.transaction(get_db) as cursor:
            cursor.execute("SELECT balance,bank_balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
            cash,bank=cursor.fetchone()
            if cash < amount:
                return ("❌ Недостаточно налички.")
            if bank>MAX_BALANCE-amount:return "Превышен лимит банковского счёта."
            if not tg.once(cursor,user_id,f"bank:{message.chat.id}:{message.message_id}"):
                return ("Вклад уже обработан.")
            cursor.execute("UPDATE users SET balance = balance - %s, bank_balance = bank_balance + %s WHERE user_id = %s", (amount, amount, user_id))
            from flippy_chat import record_progress
            record_progress(cursor,user_id,"bank",amount)
    error = await winter_router.winter_run_db(move_money)
    if error:
        return await message.answer(error)
    await message.answer(f"✅ Вложено в банк: {amount:,} ¢".replace(",", " "),reply_markup=tg.kb([[("📜 Задания","fp:quests"),("👤 Профиль","profile_open")]]) if message.chat.type=="private" else None)

@router.message(F.text.regexp(r"(?i)^снять\s+.+"))
async def bank_withdraw(message: Message):
    if not await check_ban_and_register(message): return
    amount = parse_sum(message.text.split(maxsplit=1)[1])
    if not amount or amount <= 0: return await message.answer("Проверьте сумму. Например, 1кк.")
    user_id = message.from_user.id
    def move_money():
        with tg.transaction(get_db) as cursor:
            cursor.execute("SELECT bank_balance,balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
            bank,cash=cursor.fetchone()
            if bank < amount:
                return ("❌ В банке нет столько.")
            if cash>MAX_BALANCE-amount:return "Превышен лимит баланса."
            if not tg.once(cursor,user_id,f"bank:{message.chat.id}:{message.message_id}"):
                return ("Снятие уже обработано.")
            cursor.execute("UPDATE users SET bank_balance = bank_balance - %s, balance = balance + %s WHERE user_id = %s", (amount, amount, user_id))
    error = await winter_router.winter_run_db(move_money)
    if error:
        return await message.answer(error)
    await message.answer(f"✅ Снято со счета: {amount:,} ¢".replace(",", " "))

def transfer_recipient_label(uid,name,username):
    name=str(name or "").strip()
    username=str(username or "").strip().lstrip("@")
    if username:
        if not name or name.lstrip("@").casefold()==username.casefold():return "@"+username
        return f"{name} (@{username})"
    return f"{name} (ID {uid})" if name else f"ID {uid}"


@router.message(F.text.regexp(r"(?i)^пер\s+.+"))
async def transfer_money(message: Message):
    import load_guard
    if not await check_ban_and_register(message):return
    args=message.text.split()
    reply=message.reply_to_message
    if len(args)==2 and reply and reply.from_user:
        target=reply.from_user.id
    elif len(args)==3 and args[1].startswith("@"):
        target=args[1]
    elif len(args)==3 and not reply:
        target=args[1]
    else:return await message.answer("Пер @username 1кк или «пер 1кк» ответом на сообщение.")
    amount="all" if args[-1].lower() in ("вб","все","all") else parse_sum(args[-1])
    if not amount:return await message.answer("Проверьте сумму. Например, 1кк или 1,5т.")
    ref=f"{message.chat.id}:{message.message_id}"
    text,markup=await load_guard.db.run(tg.transfer,get_db,message.from_user.id,ref,target,amount,reply=reply.from_user if reply and len(args)==2 else None)
    if message.chat.type!="private" and text.startswith("✅"):
        text=text.split("\n💰")[0]+"\n\n🧾"+text.split("🧾")[-1]
        markup=None
    if message.chat.type!="private" and text.startswith("💸"):
        text="\n".join(line for line in text.splitlines() if not line.startswith("Останется"))
    await message.answer(text,reply_markup=markup)

@router.message(F.text.casefold().in_(["история переводов","переводы","повторить перевод"]),F.chat.type=="private")
async def pay_history(message:Message):
    if not await check_ban_and_register(message):return
    uid=message.from_user.id
    if message.text.lower()=="повторить перевод":
        text,markup=await load_guard.db.run(tg.transfer,get_db,uid,f"{uid}:{message.message_id}",None,None,None,True)
    else:text,markup=await load_guard.db.run(tg.history,get_db,uid),tg.history_buttons()
    await message.answer(text,reply_markup=markup)

@router.callback_query(F.data.startswith("pay:"))
async def pay_action(q:CallbackQuery):
    uid=q.from_user.id
    a=q.data.split(":")
    if q.message.chat.type!="private" and a[1] not in ("yes","no"):return await q.answer("Откройте личку.")
    await q.answer()
    if not await winter_router.winter_run_db(winter_allowed,uid):return
    ref=f"{q.message.chat.id}:{q.message.message_id}"
    if a[1]=="history":text,markup=await load_guard.db.run(tg.history,get_db,uid),tg.history_buttons()
    elif a[1]=="no":
        def cancel():
            with tg.transaction(get_db) as c:return tg.take(c,uid,"pay",a[2])
        text,markup=("Перевод отменён." if await asyncio.to_thread(cancel) else "Запрос устарел."),None
    elif a[1] in ("yes","repeat"):
        text,markup=await load_guard.db.run(tg.transfer,get_db,uid,"confirm:"+a[2] if a[1]=="yes" else "repeat:"+q.id,
            None,None,a[2] if a[1]=="yes" else None,a[1]=="repeat")
    else:return
    if q.message.chat.type!="private":
        if text.startswith("Подтверждение"):return await q.bot.send_message(uid,text)
        markup=None
        if text.startswith("✅"):text=text.split("\n💰")[0]+"\n\n🧾"+text.split("🧾")[-1]
    await replace_screen(q.message,text,markup)

# --- ФЛИПИНГ И КВАРТИРЫ ---
def apartment_count(uid):
    with get_db() as db:
        c=db.cursor()
        c.execute("SELECT COUNT(*) FROM user_apartments WHERE user_id=%s",(uid,))
        return c.fetchone()[0]


@router.message(F.text.casefold().in_(["💸 флипинг", "флипинг"]))
async def text_flipping(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    apt_count = await winter_router.winter_run_db(apartment_count,user_id)
    
    price = random.randint(5000,50000)*10**6
    apt_index = random.randint(0, len(APARTMENT_NAMES) - 1)
    apt_name = APARTMENT_NAMES[apt_index]

    text = (
        f"🏢 FLIPE • ФЛИПИНГ\nРынок меняется каждый час · от −3% до +3%\n\n"
        f"• {apt_name}\n"
        f"💰 Цена покупки: {price:,} ¢\n\n"
        f"📊 У вас недвижимости: {apt_count}/10 шт."
    ).replace(",", " ")

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
         [InlineKeyboardButton(text="🛒 Купить квартиру", callback_data=f"buy_apt_{apt_index}_{price}"),
         InlineKeyboardButton(text="⏭ Другой вариант", callback_data="refresh_flip")]
    ])
    await message.answer(text, reply_markup=keyboard, parse_mode="MARKDOWN")

@router.callback_query(F.data == "refresh_flip")
async def refresh_flipping(callback: CallbackQuery):
    price = random.randint(5000,50000)*10**6
    apt_index = random.randint(0, len(APARTMENT_NAMES) - 1)
    apt_name = APARTMENT_NAMES[apt_index]
    
    user_id = callback.from_user.id
    apt_count = await winter_router.winter_run_db(apartment_count,user_id)

    text = (
        f"🏢 FLIPE • ФЛИПИНГ\nРынок меняется каждый час · от −3% до +3%\n\n"
        f"• {apt_name}\n"
        f"💰 Цена покупки: {price:,} ¢\n\n"
        f"📊 У вас недвижимости: {apt_count}/10 шт."
    ).replace(",", " ")

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛒 Купить квартиру", callback_data=f"buy_apt_{apt_index}_{price}"),
         InlineKeyboardButton(text="⏭ Другой вариант", callback_data="refresh_flip")]
    ])
    try: await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="MARKDOWN")
    except: pass

@router.callback_query(F.data.startswith("buy_apt_"))
async def buy_apartment(callback: CallbackQuery):
    user_id = callback.from_user.id
    parts = callback.data.split("_")
    
    # Безопасно достаем индекс и цену из коротких числовых параметров
    apt_index = int(parts[2])
    price = int(parts[3])
    if not 0<=apt_index<len(APARTMENT_NAMES) or not 5*10**9<=price<=50*10**9:return await callback.answer("Предложение устарело.")
    apt_name = APARTMENT_NAMES[apt_index]

    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        res = cursor.fetchone()
        bal = res[0] if res else 0
        if bal < price:
            conn.close()
            return "❌ Недостаточно средств для покупки!"

        cursor.execute("SELECT COUNT(*) FROM user_apartments WHERE user_id = %s", (user_id,))
        apt_count = cursor.fetchone()[0]
        if apt_count >= 10:
            conn.close()
            return "❌ Лимит недвижимости (максимум 10)!"

        if not tg.once(cursor,user_id,f"apt:{callback.message.chat.id}:{callback.message.message_id}:{price}:{apt_index}"):
            conn.close()
            return "Предложение уже использовано."
        cursor.execute("UPDATE users SET balance = balance - %s, invested = invested + %s WHERE user_id = %s", (price, price, user_id))
        cursor.execute("INSERT INTO user_apartments (user_id, apartment_name, price, buy_time) VALUES (%s, %s, %s, %s)", 
                       (user_id, apt_name, price, time.time()))
        conn.commit()

        new_price = random.randint(5000,50000)*10**6
        new_apt_index = random.randint(0, len(APARTMENT_NAMES) - 1)
        new_apt_name = APARTMENT_NAMES[new_apt_index]
    
        cursor.execute("SELECT COUNT(*) FROM user_apartments WHERE user_id = %s", (user_id,))
        new_apt_count = cursor.fetchone()[0]
        conn.close()
        return new_price,new_apt_index,new_apt_name,new_apt_count
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)
    new_price,new_apt_index,new_apt_name,new_apt_count = result


    text = (
        f"🏢 FLIPE • ФЛИПИНГ\nРынок меняется каждый час · от −3% до +3%\n\n"
        f"• {new_apt_name}\n"
        f"💰 Цена покупки: {new_price:,} ¢\n\n"
        f"📊 У вас недвижимости: {new_apt_count}/10 шт."
    ).replace(",", " ")
    
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛒 Купить квартиру", callback_data=f"buy_apt_{new_apt_index}_{new_price}"),
         InlineKeyboardButton(text="⏭ Другой вариант", callback_data="refresh_flip")]
    ])
    try: await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="MARKDOWN")
    except: pass
    await callback.answer("🏠 Квартира успешно куплена!", show_alert=True)

@router.message(F.text.casefold().in_(["🏠 квартиры", "мои квартиры", "квартиры"]))
async def text_my_apartments(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT a.id,a.apartment_name,a.price,coalesce(d.fixed,false),d.ask,d.rent_until FROM user_apartments a LEFT JOIN property_detail d ON d.id=a.id WHERE a.user_id=%s", (user_id,))
        apartments = cursor.fetchall()
        conn.close()
        return apartments
    apartments = await winter_router.winter_run_db(db_action)
    if not apartments:
        await message.answer("📦 У вас пока нет купленной недвижимости.")
        return
    text = f"🏠 FLIPE • КВАРТИРЫ · {len(apartments)}/10\nРемонт № · Аренда № · Выставить № цена · Убрать № · Рынок квартир\n\n"
    keyboard = []
    for apt_id, name, price,fixed,ask,rent in apartments:
        text += f"№{apt_id} {name} · база {price:,} ¢ · оценка {district.quote(apt_id,price,fixed):,} ¢ {district.status(fixed,ask,rent)}\n"
        keyboard.append([InlineKeyboardButton(text=f"💰 Продать «{name[:10]}»", callback_data=f"sell_apt_{apt_id}")])

    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard), parse_mode="MARKDOWN")

@router.callback_query(F.data.startswith("sell_apt_"))
async def sell_apartment(callback: CallbackQuery):
    user_id = callback.from_user.id
    apt_id = int(callback.data.split("_")[2])

    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT price FROM user_apartments WHERE id = %s AND user_id = %s FOR UPDATE", (apt_id, user_id))
        apt = cursor.fetchone()
        if not apt:
            conn.close()
            return "❌ Квартира не найдена."

        price = apt[0]
        cursor.execute("SELECT fixed,ask,rent_until FROM property_detail WHERE id=%s FOR UPDATE",(apt_id,))
        fixed,ask,rent=cursor.fetchone() or (False,None,None)
        if ask or rent:
            conn.close()
            return "Снимите объявление или завершите аренду."
        sell_price=district.quote(apt_id,price,fixed)
        cursor.execute("DELETE FROM property_detail WHERE id=%s",(apt_id,))
        cursor.execute("DELETE FROM user_apartments WHERE id = %s", (apt_id,))
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s, invested = invested - %s WHERE user_id = %s", (sell_price, price, user_id))
        conn.commit()

        cursor.execute("SELECT a.id,a.apartment_name,a.price,coalesce(d.fixed,false),d.ask,d.rent_until FROM user_apartments a LEFT JOIN property_detail d ON d.id=a.id WHERE a.user_id=%s", (user_id,))
        apartments = cursor.fetchall()
        conn.close()
        return sell_price,price,apartments
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await callback.answer(result, show_alert=True)
    sell_price,price,apartments = result


    diff = sell_price - price
    diff_sign = f"+{diff:,}" if diff >= 0 else f"{diff:,}"

    if not apartments:
        await callback.message.edit_text("📦 У вас больше нет купленной недвижимости.", reply_markup=None)
    else:
        text = f"🏠 FLIPE • КВАРТИРЫ · {len(apartments)}/10\nРемонт № · Аренда № · Выставить № цена · Убрать № · Рынок квартир\n\n"
        keyboard = []
        for a_id, name, p,fixed,ask,rent in apartments:
            text += f"№{a_id} {name} · база {p:,} ¢ · оценка {district.quote(a_id,p,fixed):,} ¢ {district.status(fixed,ask,rent)}\n"
            keyboard.append([InlineKeyboardButton(text=f"💰 Продать «{name[:10]}»", callback_data=f"sell_apt_{a_id}")])
        try:
            await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard), parse_mode="MARKDOWN")
        except: pass

    await callback.answer(f"💰 Продано за {sell_price:,} ¢ (Разница: {diff_sign} ¢)".replace(",", " "), show_alert=True)

@router.message(F.text.casefold().in_(["🎁 бонус", "бонус"]))
async def text_bonus(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    def take_bonus():
        with tg.transaction(get_db) as c:return district.bonus(c,user_id)
    await message.answer(await load_guard.db.run(take_bonus),reply_markup=tg.kb([[("📅 Календарь","fp:calendar"),("❄️ Пасс","fp:current")]]))

@router.message(F.text.casefold().in_(["👥 рефералы", "реф", "рефералы"]))
async def text_referral(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT ref_count FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        ref_count = row[0] if row and row[0] is not None else 0
        cursor.execute("SELECT refs,active_refs FROM district WHERE uid=%s",(user_id,))
        ref_earned,active=cursor.fetchone() or (0,0)
        conn.close()
        return ref_count,ref_earned,active
    ref_count,ref_earned,active = await load_guard.db.run(db_action)
    ref_link = f"https://t.me/Flippincv_bot?start=ref_{user_id}"
    share_text = (f"Заходи в крутого бота! Приглашено: {ref_count}. "
                  f"С обновления за рефералов: {ref_earned:,} ¢").replace(",", " ")
    share_url = f"https://t.me/share/url?url={quote(ref_link, safe='')}&text={quote(share_text)}"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📤 Поделиться", url=share_url)]])
    await message.answer(
        f"👥 FLIPE • ПРИГЛАШЕНИЯ\n\n"
        f"🔗 Твоя ссылка:\n{ref_link}\n\n"
        f"👤 Приглашено: {ref_count}\n"
        f"🌟 Активных {active} · ур. {1+int(active>=5)+int(active>=15)}\n💰 С обновления: {ref_earned:,} ¢\n"
        f"🎁 За каждого нового игрока: 1 000 000 000 ¢\n3 бонуса подряд у друга · ещё 100/200/300 млн при 0/5/15 активных".replace(",", " "),
        reply_markup=kb
    )

@router.message(F.text.regexp(r"(?i)^промокод\s+\w+$"))
async def activate_promo_code(message: Message):
    if not await check_ban_and_register(message): return
    user_id = message.from_user.id
    code = message.text.split()[1].upper()
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
    
        cursor.execute("SELECT 1 FROM user_promo WHERE user_id = %s AND code = %s", (user_id, code))
        if cursor.fetchone():
            conn.close()
            return "❌ Вы уже вводили этот промокод."

        cursor.execute("SELECT reward, activations_left FROM promo_codes WHERE code = %s FOR UPDATE", (code,))
        promo = cursor.fetchone()
        if not promo or promo[1] <= 0:
            conn.close()
            return "❌ Промокод не найден или истек."
        
        reward = promo[0]
        cursor.execute("INSERT INTO user_promo (user_id, code) VALUES (%s, %s) ON CONFLICT DO NOTHING", (user_id, code))
        if not cursor.rowcount:
            conn.close()
            return "Этот промокод уже использован."
        cursor.execute("UPDATE promo_codes SET activations_left = activations_left - 1 WHERE code = %s", (code,))
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (reward, user_id))
        conn.commit()
        conn.close()
    
        update_quest_progress(user_id, 3, 1)
        return reward
    result = await load_guard.db.run(db_action)
    if isinstance(result,str):
        return await message.answer(result)
    reward = result

    await message.answer(f"🎉 Промокод активирован! Получено: +{reward:,} ¢".replace(",", " "))

CREATOR_SITE_URL = WEB_ORIGIN + "/creator"

def get_creator_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎟 Промокод", callback_data="creator_new_promo")],
        [InlineKeyboardButton(text="💼 ЗП (15ккк)", callback_data="creator_claim_salary")],
        [InlineKeyboardButton(text="🌐 Сайт", web_app=WebAppInfo(url=f"{CREATOR_SITE_URL}?v={int(time.time())}"))],
        [InlineKeyboardButton(text="🚫 Бан-лист", callback_data="creator_banlist")],
    ])

@router.message(F.text.regexp(r"(?i)^(?:🎬\s*)?/?креатор(?:@\w+)?$"))
async def text_creator_command(message: Message):
    if not await is_creator(message.from_user.id): return
    await message.answer("🎬 Панель креатора:", reply_markup=get_creator_keyboard())

@router.callback_query(F.data == "creator_panel")
async def callback_creator_panel(callback: CallbackQuery):
    if not await is_creator(callback.from_user.id): return
    try:
        await callback.message.edit_text("🎬 Панель креатора:", reply_markup=get_creator_keyboard())
    except Exception:
        await callback.message.answer("🎬 Панель креатора:", reply_markup=get_creator_keyboard())
    await callback.answer()

@router.callback_query(F.data == "creator_new_promo")
async def callback_creator_new_promo(callback: CallbackQuery, state: FSMContext):
    if not await is_creator(callback.from_user.id): return
    await callback.message.answer(
        "🎟 Создание промокода:\n\n"
        "Пример: промокод ASMM 1кк 16\n"
        "• первый арг — сам промокод\n"
        "• второе — сумма (кк / ккк)\n"
        "• третье — количество людей, которые смогут забрать\n\n"
        "🇰 Креаторы: максимум 5ккк · 💪 Админы: безлимит\n"
        "→ Пиши одним сообщением (или /cancel для отмены):"
    )
    await state.set_state(AdminStates.waiting_for_creator_promo)
    await callback.answer()

async def _create_promo_core(message: Message, code: str, reward, activations: int, is_admin: bool) -> bool:
    """Единая проверка+создание обычного промокода. Возвращает True, если промокод создан."""
    if not reward or reward <= 0 or activations <= 0:
        await message.answer("❌ Ошибка суммы или количества людей.")
        return False
    if not is_admin and reward > 5_000_000_000:
        await message.answer("❌ Креаторы могут создавать промокоды максимум на 5ккк.")
        return False
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO promo_codes (code, reward, activations_left) VALUES (%s, %s, %s) "
            "ON CONFLICT (code) DO UPDATE SET reward = EXCLUDED.reward, activations_left = EXCLUDED.activations_left",
            (code, reward, activations)
        )
        conn.commit()
        conn.close()
    await load_guard.db.run(db_action)
    await message.answer(f"✅ Промокод {code} создан на {reward:,} ¢ (активаций: {activations})!".replace(",", " "))
    return True

def _parse_promo_message(text: str):
    """'промокод ASMM 1кк 16' -> (code, reward, activations) или None."""
    parts = text.split()
    if len(parts) != 4 or parts[0].casefold() != "промокод":
        return None
    code = parts[1].upper()
    reward = parse_price(parts[2])
    try:
        activations = int(parts[3])
    except Exception:
        activations = 0
    return (code, reward, activations)

@router.message(F.text.regexp(r"(?i)^промокод\s+для\s+кр\s+\w+\s+.+\s+\d+$"))
async def create_creator_promo_admin_cmd(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS: return
    if not await check_ban_and_register(message): return
    await state.clear()  # если админ был в режиме создания — выходим
    parts = message.text.split()
    # формат: промокод для кр CODE SUM N
    code = parts[3].upper()
    reward = parse_price(parts[4])
    try:
        activations = int(parts[5])
    except Exception:
        activations = 0
    if not reward or reward <= 0 or activations <= 0:
        return await message.answer("❌ Ошибка суммы или количества людей.\nПример: промокод для кр ANAPA 1ккк 13")
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO creator_promo_codes (code, reward, activations_left) VALUES (%s, %s, %s) "
            "ON CONFLICT (code) DO UPDATE SET reward = EXCLUDED.reward, activations_left = EXCLUDED.activations_left",
            (code, reward, activations)
        )
        conn.commit()
        conn.close()
    await load_guard.db.run(db_action)
    await message.answer(f"✅ Промокод для креаторов {code} создан на {reward:,} ¢ (активаций: {activations})!".replace(",", " "))

@router.callback_query(F.data == "admin_creator_promo")
async def admin_creator_promo_callback(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS: return
    await callback.message.answer(
        "🎟 Создание промокода для креаторов:\n\n"
        "Напиши одной строкой:\n"
        "<code>промокод для кр КОД СУММА КОЛ-ВО</code>\n\n"
        "Пример: <code>промокод для кр ANAPA 1ккк 13</code>\n"
        "• КОД — сам промокод\n"
        "• СУММА — сколько получит каждый (кк / ккк)\n"
        "• КОЛ-ВО — сколько всего активаций\n"
        "(каждый креатор может активировать промокод только 1 раз)\n\n"
        "→ Пиши одним сообщением (или /cancel для отмены):",
        parse_mode="HTML"
    )
    await state.set_state(AdminStates.waiting_for_admin_creator_promo)
    await callback.answer()

@router.message(AdminStates.waiting_for_admin_creator_promo)
async def admin_creator_promo_process(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear(); return
    if message.text.casefold() == "/cancel":
        await state.clear()
        await message.answer("❌ Отменено.")
        return
    parts = message.text.split()
    # Поддерживаем оба формата:
    #   «промокод для кр КОД СУММА N»  и короткий  «КОД СУММА N»
    if parts and parts[0].casefold() == "промокод" and len(parts) >= 2 and parts[1].casefold() == "для":
        if len(parts) != 6:
            await message.answer("❌ Неверный формат.\nПример: промокод для кр ANAPA 1ккк 13\n(или /cancel)")
            return
        code, sum_idx, act_idx = parts[3].upper(), parts[4], parts[5]
    elif len(parts) == 3:
        code, sum_idx, act_idx = parts[0].upper(), parts[1], parts[2]
    else:
        await message.answer("❌ Неверный формат.\nПример: промокод для кр ANAPA 1ккк 13\n(или /cancel)")
        return
    reward = parse_price(sum_idx)
    try:
        activations = int(act_idx)
    except Exception:
        activations = 0
    if not reward or reward <= 0 or activations <= 0:
        await message.answer("❌ Ошибка суммы или количества людей.\nПример: промокод для кр ANAPA 1ккк 13")
        return
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO creator_promo_codes (code, reward, activations_left) VALUES (%s, %s, %s) "
            "ON CONFLICT (code) DO UPDATE SET reward = EXCLUDED.reward, activations_left = EXCLUDED.activations_left",
            (code, reward, activations)
        )
        conn.commit()
        conn.close()
    await load_guard.db.run(db_action)
    await state.clear()
    await message.answer(f"✅ Промокод для креаторов {code} создан на {reward:,} ¢ (активаций: {activations})!".replace(",", " "))

@router.message(AdminStates.waiting_for_creator_promo)
async def creator_promo_process(message: Message, state: FSMContext):
    if not await is_creator(message.from_user.id): return
    if message.text.casefold() == "/cancel":
        await state.clear()
        await message.answer("❌ Отменено.")
        return
    parsed = _parse_promo_message(message.text)
    if not parsed:
        await message.answer("❌ Неверный формат. Пример: промокод ASMM 1кк 16\n(или /cancel)")
        return
    await state.clear()
    await _create_promo_core(message, parsed[0], parsed[1], parsed[2], message.from_user.id in ADMIN_IDS)

@router.message(F.text.regexp(r"(?i)^промокод\s+\w+\s+.+\s+\d+$"))
async def create_promo_message_cmd(message: Message):
    user_id = message.from_user.id
    is_adm = user_id in ADMIN_IDS
    creatr = await is_creator(user_id)
    if not is_adm and not creatr: return
    if not await check_ban_and_register(message): return
    if message.text.casefold().startswith("промокод для кр"):
        return  # обрабатывается выше отдельным админским обработчиком
    parsed = _parse_promo_message(message.text)
    if not parsed:
        return
    await _create_promo_core(message, parsed[0], parsed[1], parsed[2], is_adm)

@router.callback_query(F.data == "creator_claim_salary")
async def callback_creator_salary(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_creator(user_id): return
    def pay():
        with tg.transaction(get_db) as c:
            c.execute("""INSERT INTO staff_pay VALUES(%s,now()) ON CONFLICT(uid) DO UPDATE SET paid=now()
            WHERE staff_pay.paid<=now()-interval '24 hours' RETURNING uid""",(user_id,))
            if not c.fetchone():return False
            c.execute("UPDATE users SET balance=coalesce(balance,0)+15000000000 WHERE user_id=%s AND (is_creator=1 OR %s)",(user_id,user_id in ADMIN_IDS))
            if not c.rowcount:raise ValueError()
            return True
    await callback.answer("💼 ЗП получена · +15ккк ¢" if await load_guard.db.run(pay) else "⏳ ЗП доступна раз в сутки!",show_alert=True)

@router.callback_query(F.data == "creator_banlist")
async def callback_creator_banlist(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_creator(user_id): return
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT username, user_id FROM users WHERE banned = 1 ORDER BY user_id DESC LIMIT 50")
        banned = cursor.fetchall()
        conn.close()
        return banned
    banned = await load_guard.db.run(db_action)
    if not banned:
        text = "🚫 Бан-лист пуст — забаненных нет."
    else:
        lines = ["🚫 Забаненные игроки:", ""]
        for i, (uname, uid) in enumerate(banned, 1):
            name = ("@" + uname) if uname else str(uid)
            lines.append(f"{i}. {name} (ID: {uid})")
        text = "\n".join(lines)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Назад к панели", callback_data="creator_panel")]
    ])
    try:
        await callback.message.edit_text(text, reply_markup=kb)
    except Exception:
        await callback.message.answer(text, reply_markup=kb)
    await callback.answer()

@router.message(F.text.regexp(r"(?i)^промо\s+\w+\s+.+\s+\d+$"))
async def create_promo_universal(message: Message):
    user_id = message.from_user.id
    is_adm = user_id in ADMIN_IDS
    creatr = await is_creator(user_id)
    if not is_adm and not creatr: return

    args = message.text.split()
    code, reward, activations = args[1].upper(), parse_price(args[2]), int(args[3])
    if not reward or reward <= 0:
        await message.answer("❌ Ошибка суммы.")
        return

    if not is_adm and creatr and reward > 5_000_000_000:
        await message.answer("❌ Креаторы могут ставить награду максимум 5ккк ¢.")
        return

    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO promo_codes (code, reward, activations_left) VALUES (%s, %s, %s) ON CONFLICT (code) DO UPDATE SET reward = EXCLUDED.reward, activations_left = EXCLUDED.activations_left", (code, reward, activations))
        conn.commit()
        conn.close()
    await load_guard.db.run(db_action)
    await message.answer(f"✅ Промокод {code} создан на {reward:,} ¢ (активаций: {activations})!".replace(",", " "))

@router.message(F.text.casefold().in_(["админ", "/admin"]))
async def cmd_admin_panel(message: Message):
    if message.from_user.id not in ADMIN_IDS: return
    await message.answer("🛠 FLIPE • АДМИН-ПАНЕЛЬ", reply_markup=get_admin_keyboard(message.chat.type=="private",str(message.from_user.id)==os.getenv("FLIPPY_OWNER_ID","")))

@router.callback_query(F.data == "admin_history_help")
async def admin_history_help_callback(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS: return
    await callback.message.answer("📋 История игрока\n\nНапиши: история @username\nНапример: история @chapa")
    await callback.answer()

@router.message(F.text.regexp(r"(?i)^(история|действия)\s+[@#]?\w+$"))
async def admin_history(message: Message):
    if message.from_user.id not in ADMIN_IDS: return
    def history():
        with tg.transaction(get_db) as c:
            uid,name=pass_admin.resolve_player(c,message.text.split()[1])
            c.execute("SELECT action_type,action_details,timestamp FROM user_logs WHERE user_id=%s ORDER BY id DESC LIMIT 20",(uid,))
            return uid,name,c.fetchall()
    try:uid,name,logs=await asyncio.to_thread(history)
    except ValueError as exc:return await message.answer(str(exc))
    title=f"📋 История · {name or 'Игрок'} · ID {uid}"
    lines=[title]
    for kind,details,stamp in logs:
        line=f"• {stamp} — {kind}: {details}"[:1500]
        if len("\n".join(lines))+len(line)>1950:
            await message.answer("\n".join(lines),parse_mode=None)
            lines=[title]
        lines.append(line)
    if not logs:lines.append("Действий пока нет.")
    await message.answer("\n".join(lines),parse_mode=None)

def admin_economy():
    with get_db() as conn:
        c=conn.cursor()
        c.execute("""SELECT COUNT(*),COUNT(*) FILTER(WHERE COALESCE(banned,0)=1),
                     COALESCE(SUM(balance),0),COALESCE(SUM(bank_balance),0),
                     COALESCE(SUM(invested),0),COALESCE(SUM(nyachka),0),COALESCE(SUM(coins),0)
                     FROM users""")
        cnt,banned,cash,bank,invested,hidden,coins=c.fetchone()
    economy=dict(players=cnt,banned=banned,cash=str(int(cash)),bank=str(int(bank)),
                 invested=str(int(invested)),hidden=str(int(hidden)),coins=str(int(coins)),
                 total=str(int(cash+bank+invested+hidden)))
    try:
        winter_router.winter_initialize()
        with get_db() as conn:
            c=conn.cursor()
            c.execute("""SELECT COUNT(*) FILTER(WHERE NOT sold),
                         COUNT(*) FILTER(WHERE NOT sold AND market_price IS NOT NULL),
                         COALESCE(SUM(price) FILTER(WHERE NOT sold),0) FROM fp_chat_items""")
            nft,listed,value=c.fetchone()
            c.execute("""SELECT COUNT(*),COALESCE(SUM(price),0),COALESCE(SUM(fee),0)
                         FROM fp_market_sales WHERE sold_at>=NOW()-INTERVAL '24 hours'""")
            sales,turnover,fee=c.fetchone()
            economy.update(nft=nft,listed=listed,nft_value=str(int(value)),sales_24h=sales,
                           turnover_24h=str(int(turnover)),fees_24h=str(int(fee)))
    except Exception:
        logging.exception("Admin collectible statistics unavailable")
        economy["collectibles_unavailable"]=True
    return economy

async def admin_overview():
    e=await winter_router.winter_run_db(admin_economy)
    return dict(economy=e,activity=ops_monitor.snapshot(),maintenance=maintenance_active())

def admin_stats_text(s):
    from datetime import timezone
    e,a=s["economy"],s["activity"]
    def fmt(k):return f"{int(e.get(k,0)):,}".replace(","," ")
    lines=["📊 СТАТИСТИКА БОТА","",f"👥 Аккаунтов: {fmt('players')} • заблокировано: {fmt('banned')}",
           f"🟢 Активны за 5 мин: {a['active_5m']} (бот: {a['bot_5m']}, Web: {a['web_5m']})",
           f"За 24 часа: {a['active_24h']} • с момента запуска",f"🛠 Тех. работы: {'включены' if s['maintenance'] else 'выключены'}",
           "", "💰 ЭКОНОМИКА",f"Наличные: {fmt('cash')} ¢",f"Банк: {fmt('bank')} ¢",
           f"Флипинг: {fmt('invested')} ¢",f"Нычка: {fmt('hidden')} ¢",f"Всего: {fmt('total')} ¢",f"Койны: {fmt('coins')}"]
    if e.get("collectibles_unavailable"):
        lines.extend(["","NFT-статистика временно недоступна."])
    else:
        lines.extend(["","💎 NFT И РЫНОК",f"NFT в инвентарях: {fmt('nft')} • лотов: {fmt('listed')}",
                      f"Каталожная стоимость NFT: {fmt('nft_value')} ¢",
                      f"Сделок за 24 ч: {fmt('sales_24h')}",f"Оборот: {fmt('turnover_24h')} ¢ • комиссии: {fmt('fees_24h')} ¢"])
    seconds=a["uptime"]
    lines.extend(["","⚙️ СОСТОЯНИЕ",f"Аптайм: {seconds//3600} ч {seconds%3600//60} мин",
                  f"Ошибок с запуска: {a['errors']}"])
    for error in a["recent_errors"][:5]:
        stamp=datetime.fromtimestamp(error["at"],timezone.utc).strftime("%H:%M UTC")
        lines.append(f"• {stamp} · {error['source']} / {error['kind']}")
    return "\n".join(lines)

@router.callback_query(F.data=="admin_stats")
async def admin_stats_callback(callback:CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:return
    await callback.answer()
    kb=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить",callback_data="admin_stats")],
        [InlineKeyboardButton(text="🔙 Назад",callback_data="admin_back")]])
    try:
        stats=await admin_overview()
        await callback.message.edit_text(admin_stats_text(stats),reply_markup=kb)
    except Exception as exc:
        if "message is not modified" not in str(exc).lower():
            logging.exception("Admin overview failed")
            await callback.message.answer("⚠️ Статистика временно недоступна.",reply_markup=kb)

@dp.callback_query(F.data == "admin_back")
async def admin_back_callback(callback: CallbackQuery,state:FSMContext):
    uid=callback.from_user.id
    if uid not in ADMIN_IDS:return await callback.answer("Нет доступа",show_alert=True)
    await state.clear()
    await callback.answer()
    msg=callback.message
    title="🛠 FLIPE • АДМИН-ПАНЕЛЬ"
    keyboard=get_admin_keyboard(msg.chat.type=="private",is_flippy_owner(uid))
    if msg.text:
        try:
            return await msg.edit_text(title,reply_markup=keyboard)
        except TelegramAPIError as exc:
            if "message is not modified" in str(exc).lower():return
    await msg.answer(title,reply_markup=keyboard)

@router.callback_query(F.data == "admin_broadcast")
async def admin_broadcast_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS: return
    await callback.message.answer("📢 Введите текст для рассылки игрокам (или /cancel):")
    await state.set_state(AdminStates.waiting_for_broadcast)
    await callback.answer()

@router.message(AdminStates.waiting_for_broadcast)
async def admin_broadcast_process(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS: return
    if not message.text or not message.text.strip():
        return await message.answer("Для рассылки нужен текст. Для отмены — /cancel.")
    text = message.text
    await state.clear()
    def db_action():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT user_id FROM users WHERE banned = 0")
        users = cursor.fetchall()
        conn.close()
        return users
    users = await load_guard.db.run(db_action)
    success = 0
    for u in users:
        try:
            await bot.send_message(u[0], text)
            success += 1
            await asyncio.sleep(0.05)
        except: pass
    await message.answer(f"✅ Рассылка завершена! Получили: {success} игроков.")

@router.callback_query(F.data == "admin_balance")
async def admin_balance_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS: return
    await callback.message.answer("💰 Введите юзернейм/ID и сумму (например: `@username 5кк` или `123456 1ккк`):")
    await state.set_state(AdminStates.waiting_for_balance_change)
    await callback.answer()

@router.message(AdminStates.waiting_for_balance_change)
async def admin_balance_process(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS: return
    parts=(message.text or "").split(maxsplit=1)
    if len(parts)!=2:return await message.answer("Пример: @user 1кк")
    raw=parts[1]
    amount=parse_price(raw.removeprefix("-"))
    if not amount or amount<0:return await message.answer("Укажите корректную сумму.")
    if raw.startswith("-"):amount=-amount
    def adjust():
        with tg.transaction(get_db) as c:
            uid,_=pass_admin.resolve_player(c,parts[0])
            c.execute("UPDATE users SET balance=coalesce(balance,0)+%s WHERE user_id=%s AND coalesce(balance,0)+%s>=0 RETURNING balance",(amount,uid,amount))
            if not c.fetchone():raise ValueError("Игрок не найден или недостаточно средств.")
            if amount>0:control.record(c,message.from_user.id,uid,"balance",amount,"")
            admin_tx_audit(c,message.from_user.id,"tg_balance",f"ID {uid}; изменение {amount} ¢")
            return uid
    try:uid=await asyncio.to_thread(adjust)
    except ValueError as exc:return await message.answer(str(exc))
    await state.clear()
    await message.answer(f"✅ Баланс игрока {uid} изменён на {amount:,} ¢".replace(","," "))

@dp.callback_query(F.data.in_(["admin_donate_pass","admin_flippy_pass"]))
async def admin_flippy_pass_start(callback: CallbackQuery,state: FSMContext):
    if not callback.from_user or not is_flippy_owner(callback.from_user.id) or not callback.message or callback.message.chat.type!="private":
        await callback.answer("Выдача Флипи-пасса доступна владельцу в личном чате",show_alert=True);return
    await state.clear()
    await state.set_state(AdminStates.waiting_for_donate_pass)
    await callback.message.answer("👑 Введите @username или Telegram ID игрока для выдачи Флипи-пасса. /cancel — отмена.")
    await callback.answer()


def is_flippy_owner(uid):
    return str(uid)==os.getenv("FLIPPY_OWNER_ID","") and uid in ADMIN_IDS


def run_pass_admin(fn,*args):
    # Schema initialization and the committed change run in one worker, never on the event loop.
    winter_router.winter_initialize()
    dashboard.initialize()
    with get_db() as conn:
        result=fn(conn.cursor(),*args)
        if fn is pass_admin.grant_premium and not result["already"]:control.record(conn.cursor(),args[0],int(result["uid"]),"pass",1,"")
        conn.commit()
        return result


def pass_player_label(row):
    username=" ".join(str(row.get("username") or "Игрок").split())[:40]
    return f'{username} (ID {row["uid"]})'


async def deliver_flippy_grant(message,target):
    result=await asyncio.to_thread(run_pass_admin,pass_admin.grant_premium,message.from_user.id,target)
    name=pass_player_label(result)
    if result["already"]:
        await message.answer(f"👑 Флипи-пасс у {name} уже активен. Повторная выдача не требуется.",parse_mode=None)
        return
    notified=True
    try:
        await bot.send_message(int(result["uid"]),"👑 Ваш Флипи-пасс активирован! Откройте Флипи-пасс заново, чтобы увидеть премиальную дорожку.",parse_mode=None)
    except Exception:
        notified=False
        logging.info("Flippy pass notification unavailable uid=%s",result["uid"])
    await message.answer(f"✅ Флипи-пасс выдан: {name}. Премиум подтверждён в базе."+(" Игрок уведомлён." if notified else " Уведомление игроку не доставлено, но пасс активен."),parse_mode=None)


@dp.message(Command("flippypass_grant","flippypass_status","flippypass_history"),F.chat.type=="private")
async def flippy_pass_command(message: Message,state: FSMContext):
    if not message.from_user or not is_flippy_owner(message.from_user.id):
        await message.answer("Команда доступна только владельцу бота.");return
    parts=message.text.split();cmd=parts[0].split("@",1)[0].lower()
    try:
        if cmd=="/flippypass_history":
            if len(parts)!=1:raise ValueError("Формат: /flippypass_history")
            rows=await asyncio.to_thread(run_pass_admin,pass_admin.grant_history)
            if not rows:await message.answer("В журнале нет записей о выдаче Флипи-пасса.");return
            from datetime import timezone
            lines=["👑 Последние операции с пассом",""]
            for row in rows:
                stamp=datetime.fromtimestamp(row["at"],timezone.utc).strftime("%d.%m %H:%M UTC")
                source={"legacy":"старый батл-пасс","flippy":"Флипи-пасс выдан","attempt":"старая команда (попытка)"}[row["kind"]]
                status="активен" if row["premium"] else "не активен" if row["premium"] is not None else "аккаунт не найден"
                lines.append(f'{stamp} · {pass_player_label(row)}\n{source} · Флипи-пасс: {status} · админ {row["actor"]}')
            await message.answer("\n\n".join(lines),parse_mode=None);return
        if len(parts)!=2:raise ValueError(f"Формат: {cmd} @username или ID")
        if cmd=="/flippypass_status":
            row=await asyncio.to_thread(run_pass_admin,pass_admin.premium_status,parts[1])
            await message.answer(f'👤 {pass_player_label(row)}\n👑 Флипи-пасс: '+("✅ активен" if row["premium"] else "❌ не активен")+"\nСтарый батл-пасс: "+("активен" if row["legacy"] else "не активен")+("\nИгрок заблокирован." if row["banned"] else ""),parse_mode=None)
            return
        await deliver_flippy_grant(message,parts[1]);await state.clear()
    except ValueError as exc:
        await message.answer(str(exc)[:200],parse_mode=None)
    except Exception:
        logging.exception("Flippy pass operation failed")
        await message.answer("⚠️ Не удалось подтвердить операцию. Проверьте /flippypass_status @username перед повтором.")


@dp.message(AdminStates.waiting_for_donate_pass,F.chat.type=="private")
async def admin_flippy_pass_process(message: Message,state: FSMContext):
    if not message.from_user or not is_flippy_owner(message.from_user.id):
        await state.clear();await message.answer("Выдача доступна только владельцу.");return
    if (message.text or "").casefold() in ("/cancel","отмена"):
        await state.clear();await message.answer("❌ Отменено.");return
    try:
        await deliver_flippy_grant(message,(message.text or "").strip())
        await state.clear()
    except ValueError as exc:
        await message.answer(str(exc)[:200],parse_mode=None)
    except Exception:
        logging.exception("Flippy pass grant failed")
        await message.answer("⚠️ Выдача не подтверждена. Проверьте /flippypass_status @username перед повтором.")


@router.callback_query(F.data == "admin_legacy_pass")
async def admin_donate_pass_start(callback: CallbackQuery, state: FSMContext):
    # Stale inline keyboards cannot issue legacy passes.
    if callback.from_user.id not in ADMIN_IDS:return
    await state.clear()
    await callback.answer("Выдача старого батл-пасса отключена.",show_alert=True)

@router.message(AdminStates.waiting_for_legacy_pass)
async def admin_donate_pass_process(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Выдача старого батл-пасса отключена.")

@router.callback_query(F.data == "admin_ban_menu")
async def admin_ban_menu_callback(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS: return
    text = "Команды в чате:\n• бан @юз\n• разбан @юз или разбан 123456\n• Можно ответить на сообщение игрока словом «разбан»\n• выдавать креатора @юз\n• забрать креатора @юз\n• обнулить @юз"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_back")]])
    await callback.message.edit_text(text, reply_markup=kb)

@router.message(F.text.regexp(r"(?i)^\s*(?:разбан|бан|/unban|/ban|(?:выдавать|забрать)\s+креатора)(?:\s|$)"))
async def moderate_player(message: Message):
    actor=message.from_user.id
    if actor not in ADMIN_IDS:
        return await message.answer("Эта команда доступна администраторам.")
    parts=message.text.split()
    verb=parts[0].casefold()
    target=" ".join(parts[2 if verb in ("выдавать","забрать") else 1:])
    if not target:
        reply=message.reply_to_message
        if not reply or reply.sender_chat or not reply.from_user or reply.from_user.is_bot:
            return await message.answer("Укажите @username, Telegram ID, #FlipeID или ответьте на сообщение игрока.")
        target=str(reply.from_user.id)
    def change():
        with tg.transaction(get_db) as c:
            uid,name=pass_admin.resolve_player(c,target)
            return tg_admin.change_status(c,actor,uid,verb)
    try:
        result=await asyncio.to_thread(change)
    except ValueError as exc:
        result=str(exc)
    except Exception:
        logging.exception("Moderation failed")
        result="Не удалось подтвердить изменение. Проверьте статус в карточке игрока."
    await message.answer(result,parse_mode=None)

def run_owner_reset(actor):
    with tg.transaction(get_db) as c:
        count, schema, tables = progress_reset.reset(c)
        c.execute("INSERT INTO public.game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",
                  (actor,"admin_reset_all_players",f"Сохранено аккаунтов: {count} · копия {schema}"))
        return count, schema


@dp.message(F.text.casefold().startswith("обнулить всех"))
async def admin_reset_all_players(message: Message):
    user = message.from_user
    if not user or user.id not in ADMIN_IDS or str(user.id)!=os.getenv("FLIPPY_OWNER_ID","") or message.chat.type!="private":
        return
    prompt = progress_reset.confirmation(user.id, message.text.strip().casefold())
    if prompt:
        return await message.answer(prompt,parse_mode="HTML")
    try:
        count, schema = await asyncio.to_thread(run_owner_reset,user.id)
    except Exception:
        logging.exception("Owner reset could not be confirmed")
        return await message.answer("Не удалось подтвердить сброс. Проверь журнал и статистику перед повтором.")
    await message.answer(f"✅ Игровой прогресс сброшен.\nИгроков до и после · {count} → {count}\nРезервная копия · {schema}",parse_mode=None)


@router.message(F.text.casefold().startswith("обнулить "))
async def admin_reset_user(message: Message):
    if message.from_user.id not in ADMIN_IDS: return
    parts = message.text.split(maxsplit=1)
    if len(parts) > 1 and parts[1].strip().casefold().startswith("всех"):
        return  # «обнулить всех» обрабатывается отдельной командой
    if len(parts)<2:return await message.answer("Укажите @username.")
    def reset_one():
        with tg.transaction(get_db) as c:
            uid,_=pass_admin.resolve_player(c,parts[1])
            c.execute("UPDATE users SET balance=10000,bank_balance=0,nyachka=0,invested=0,bottles=0,metal=0 WHERE user_id=%s RETURNING user_id",(uid,))
            if not c.fetchone():raise ValueError("Игрок не найден.")
            c.execute("DELETE FROM fp_mines WHERE uid=%s",(uid,))
            admin_tx_audit(c,message.from_user.id,"admin_reset_user",f"ID {uid}")
            return uid
    try:uid=await asyncio.to_thread(reset_one)
    except ValueError as exc:return await message.answer(str(exc))
    await message.answer(f"🔄 Сброшены ресурсы игрока · ID {uid}")


# --- СЕРВЕР И API ДЛЯ WEB APP КЕЙСОВ И РЫНКА ---
INIT_DATA_MAX_AGE = 7 * 86400  # срок годности подписи initData (сек)

def verify_init_data(init_data: str):
    """Проверяет подпись Telegram initData. Возвращает user_id или None."""
    if not init_data or not API_TOKEN:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        auth_date = int(parsed.get("auth_date", 0))
        if abs(time.time() - auth_date) > INIT_DATA_MAX_AGE:
            return None
        data_check_string = "\n".join(f"{key}={parsed[key]}" for key in sorted(parsed))
        secret_key = hmac.new(b"WebAppData", API_TOKEN.encode(), hashlib.sha256).digest()
        computed = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed, received_hash.lower()):
            return None
        user = json.loads(parsed.get("user", "{}"))
        return int(user["id"])
    except Exception:
        return None

def api_uid(request) -> int:
    """user_id из проверенного initData (0 — если проверка не пройдена)."""
    return verify_init_data(request.headers.get("X-Init-Data", "")) or 0

@web.middleware
async def telegram_auth_middleware(request, handler):
    # Главная страница и статические файлы отдаются без проверки: initData подставит сам Telegram
    if request.path == "/favicon.ico": return web.Response(status=204)
    if request.path == "/" or request.path == "/creator" or request.path == "/creator.html" or request.path.startswith("/cases/") or request.path.startswith("/music/") or request.path.startswith("/winter-image/"):
        return await handler(request)
    uid=verify_init_data(request.headers.get("X-Init-Data", ""))
    if uid is None:
        return web.json_response({"error": "Не авторизовано"}, status=401)
    if maintenance_active() and uid not in ADMIN_IDS:
        return web.json_response({"error": "Ведутся технические работы"},status=503,headers={"X-Game-Paused":"1"})
    feature=WEB_FEATURES.get(request.path)
    if request.path in ("/api/save_sim","/api/sell_sim","/api/exchange_sim_coins") and getattr(operations,"personal_block",lambda *_:False)(uid,"sim"):return web.json_response({"error":"SIM временно недоступны"},status=403)
    if feature and uid not in ADMIN_IDS and getattr(operations,"personal_block",lambda *_:False)(uid,feature):return web.json_response({"error":"Механика временно недоступна"},status=403)
    if feature and uid not in ADMIN_IDS and not operations.allowed(feature):
        return web.json_response({"error": operations.feature_notice(feature)},status=503,headers={"X-Game-Paused":"1"})
    # Background music polling is not evidence that the player is active.
    if request.path not in ("/api/music_state","/api/battle/state") and not request.path.startswith("/api/admin"):
        ops_monitor.touch(uid,"web")
    source=request.path.removeprefix("/api/")[:65]
    import load_guard
    read=request.method=="GET"
    serial = request.method=="POST" and request.path in load_guard.serial_routes
    if serial and uid in load_guard.writing:
        return web.json_response({"error":"Дождитесь завершения предыдущего действия."},status=409)
    if serial:load_guard.writing.add(uid)
    if read and load_guard.readers[uid]>=8:
        return web.json_response({"error":"Слишком много запросов. Подождите секунду."},status=429,headers={"Retry-After":"1"})
    if read:load_guard.readers[uid]+=1
    bg=load_guard.background.set(read and (source=="music_state" or getattr(request,"query",{}).get("feed")=="1"))
    load_guard.sample()
    token=operation_context.set((uid,source))
    try:
        response=await handler(request)
        if uid in ADMIN_IDS and request.method=="POST" and request.path in ADMIN_AUDITED_WEB:
            await safe_audit(uid,source,f"HTTP {response.status}")
        return response
    finally:
        operation_context.reset(token)
        load_guard.background.reset(bg)
        if serial:load_guard.writing.discard(uid)
        if read:
            load_guard.readers[uid]-=1
            if not load_guard.readers[uid]:del load_guard.readers[uid]

from flippy_chat import install as install_winter
winter_router=install_winter(get_db,ADMIN_IDS,lambda u: not maintenance_active() or u in ADMIN_IDS)
from owner_nft import OwnerNFTService, install_owner_nft
owner_nft_service=OwnerNFTService(get_db,winter_router.winter_initialize,dashboard.initialize,is_flippy_owner)

def telegram_nft_promo(uid, data):
    owner=is_flippy_owner(uid)
    if data["op"]=="lab":
        if not owner:
            raise PermissionError("Только для владельца")
        dashboard.initialize()
    elif uid not in ADMIN_IDS and (control.blocked(uid,"cases") or not operations.allowed("cases")):
        raise ValueError("Механика временно недоступна")
    return winter_router.plus(uid,data,owner)

install_owner_nft(dp,owner_nft_service,winter_router.winter_run_db,telegram_nft_promo)
import limited_nft
limited_nft.install(dp,is_flippy_owner,winter_router.winter_run_db,telegram_nft_promo)


from nft_art import ART_VERSION, preview_for

async def winter_image(request):
    slug=request.match_info["slug"]
    # Local, verified previews for every collectible. No external HTTP requests.
    try:
        data=preview_for(slug)
        if data is None and re.fullmatch(r"n[0-9a-f]{20}",slug):
            data=await winter_router.winter_run_db(winter_router.case_art,slug)
    except (OSError, KeyError, ValueError) as exc:
        logging.error("NFT preview pack unavailable (%s)",type(exc).__name__)
        raise web.HTTPServiceUnavailable()
    if data is None:
        raise web.HTTPNotFound()
    return web.Response(body=data,content_type="image/webp",headers={
        "Cache-Control":"public, max-age=31536000, immutable" if request.query.get("v")==ART_VERSION else "public, max-age=86400",
        "X-Content-Type-Options":"nosniff"
    })

def winter_allowed(u):
    with get_db() as db:
        c=db.cursor()
        c.execute("SELECT COALESCE(banned,0) FROM users WHERE user_id=%s",(u,))
        row=c.fetchone()
        return bool(u and row and not row[0])

async def winter_api(request):
    u=api_uid(request)
    if not await winter_router.winter_run_db(winter_allowed,u):
        return web.json_response({"error":"Откройте бота или проверьте доступ"},status=403)
    if request.method=="GET" and request.query.get("feed")=="1":
        drops=[]  # Compatibility with cached Web App clients.
        return web.json_response({"drops":drops},headers={"Cache-Control":"no-store"})
    result=""
    winner=None
    if request.method=="POST":
        try:
            d=await request.json()
            if not isinstance(d,dict): raise ValueError()
            op=d.get("op")
            feature=FP_FEATURES.get(op) if isinstance(op,str) else None
            if op=="redeem" and u not in ADMIN_IDS and (control.blocked(u,"pass") or not operations.allowed("pass")):return web.json_response({"error":"Пасс временно недоступен"},status=403)
            if feature and u not in ADMIN_IDS and control.blocked(u,feature):return web.json_response({"error":"Механика временно недоступна"},status=403)
            if feature and u not in ADMIN_IDS and not operations.allowed(feature):
                return web.json_response({"error":operations.feature_notice(feature)},status=503,headers={"X-Game-Paused":"1"})
            if op in ("upgrade","batch","bonus","protect","redeem_code","lab"):
                required={"upgrade":["cases"],"batch":["cases"]+(["pass"] if d.get("tickets") else []),"bonus":["pass"],"redeem_code":["cases"]}.get(op,[])
                if u not in ADMIN_IDS and any(control.blocked(u,k) or not operations.allowed(k) for k in required):
                    return web.json_response({"error":"Механика временно недоступна"},status=403)
                if op=="lab" and u not in ADMIN_IDS:
                    return web.json_response({"error":"Только для администраторов"},status=403)
                try:
                    result,winner=await winter_router.winter_run_db(winter_router.plus,u,d,is_flippy_owner(u))
                except ValueError as exc:
                    return web.json_response({"error":str(exc)[:128] or "Некорректный запрос"},status=400)
                if op=="lab":
                    return web.json_response(winner)
                state=await winter_router.winter_run_db(winter_router.winter_state,u)
                return web.json_response({"state":state,"result":result,"winner":winner})
            if op=="open":
                tier=str(d["tier"])
                a=["fp",op,tier]
                if tier in winter_router.cash_costs:
                    nonce=str(d.get("nonce",""))
                    if not re.fullmatch("[0-9a-f]{32}",nonce) or d.get("cost")!=winter_router.cash_costs[tier]:
                        raise ValueError()
                    a.extend(["cash",nonce])
            elif op in ("sell","unlist","favorite","list","buy"):
                i=int(d["id"])
                if not 0<=i<2**63 or (not i and op!="favorite"): raise ValueError()
                a=["fp",op,str(i)]
                if op in ("list","buy"): a.append(str(d["price"]))
            elif op=="roll_id":
                tier=d.get("tier")
                expected=str(d.get("expected",""))
                if tier not in ("rare","epic","legendary") or not re.fullmatch(r"[1-9][0-9]{0,17}",expected):
                    raise ValueError()
                a=["fp",op,tier,expected]
            elif op=="sell_all":
                token=d.get("token")
                if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token):raise ValueError()
                a=["fp",op,token]
            elif op=="takeall":a=["fp",op]
            elif op=="redeem":a=["fp",op,str(d["tier"]),str(int(d["remaining"]))]
            elif op=="claim": a=["fp",op,str(int(d["level"])),str(int(bool(d.get("premium"))))]
            elif op=="quest": a=["fp",op,str(d["kind"])]
            elif op=="album_claim": a=["fp",op,str(d["tier"])]
            elif op=="daily": a=["fp",op]
            elif op=="style": a=["fp",op,str(d["kind"]),str(d["value"])]
            else: return web.json_response({"error":"Неизвестная операция"},status=400)
            if op in ("quest","sell_all"):print("web-action",op,"received",flush=True)
            tag=operation_context.set((u,"winter:"+op))
            try:
                result,_,winner,photo=await winter_router.winter_run_db(winter_router.winter_mutate,u,a)
                if op in ("quest","sell_all"):print("web-action",op,"committed",flush=True)
                if op in ("quest","sell_all") and d.get("receipt") is True:
                    # Mutation already committed. A slow inventory read must not hide its result.
                    return web.json_response({"receipt":True,"result":result})
                if op in ("takeall","claim","redeem") and photo:winner=photo
            finally:operation_context.reset(tag)
        except (ValueError,KeyError,TypeError,OverflowError):
            return web.json_response({"error":"Некорректный запрос"},status=400)
    state=await winter_router.winter_run_db(winter_router.winter_state,u)
    return web.json_response({"state":state,"result":result,"winner":winner})

async def nft_market_api(request):
    u=api_uid(request)
    if not await winter_router.winter_run_db(winter_allowed,u):
        return web.json_response({"error":"Откройте бота или проверьте доступ"},status=403)
    try:
        page=max(0,min(1_000_000,int(request.query.get("page","0"))))
    except (ValueError,TypeError):
        return web.json_response({"error":"Некорректная страница"},status=400)
    data=await winter_router.winter_run_db(winter_router.winter_market,u,request.query.get("tier","all"),page)
    return web.json_response(data)

ADMIN_AUDITED_WEB={"/api/admin_boost","/api/admin_boost_clear","/api/admin/broadcast","/api/admin/music_off"}
ADMIN_AUDITED_BOT={
    "enable_maintenance","disable_maintenance","admin_balance_process",
    "admin_broadcast_process","admin_ban_user","admin_unban_user","admin_give_creator","admin_take_creator",
    "admin_reset_all_players","admin_reset_user","admin_creator_promo_process","create_creator_promo_admin_cmd",
    "create_promo_universal","create_promo_message_cmd","admin_keys","keydrop",
}

async def safe_audit(uid,action,detail):
    try:await winter_router.winter_run_db(dashboard.audit,uid,action,detail)
    except Exception:logging.exception("Admin journal unavailable")

def parse_uid(raw):
    uid=int(raw)
    if not 1<=uid<=MAX_UID:raise ValueError("Некорректный ID")
    return uid

async def api_community(request):
    u=api_uid(request)
    if not await winter_router.winter_run_db(winter_allowed,u):
        return web.json_response({"error":"Откройте бота или проверьте доступ"},status=403)
    mode=request.query.get("mode","rank")
    try:
        if mode=="search":
            result=await winter_router.winter_run_db(dashboard.search,request.query.get("q",""),False)
            return web.json_response({"players":result})
        if mode=="rank":
            await winter_router.winter_run_db(winter_router.winter_initialize)
            return web.json_response({"players":await winter_router.winter_run_db(dashboard.ranking)})
        if mode=="profile":
            uid=parse_uid(request.query.get("id"))
            public=await winter_router.winter_run_db(winter_router.winter_public_profile,uid)
            if not public:return web.json_response({"error":"Игрок не найден"},status=404)
            return web.json_response({"profile":public})
    except (ValueError,TypeError):
        return web.json_response({"error":"Некорректный запрос"},status=400)
    return web.json_response({"error":"Неизвестная операция"},status=400)

async def api_hub(request):
    u=api_uid(request)
    if not await winter_router.winter_run_db(winter_allowed,u):
        return web.json_response({"error":"Откройте бота или проверьте доступ"},status=403)
    mode=request.query.get("mode","news")
    try:
        if request.method=="POST":
            d=await request.json()
            if not isinstance(d,dict):raise ValueError("Некорректный запрос")
            if mode=="vote":
                result=await winter_router.winter_run_db(hub.vote,u,valid_id(d.get("id")),d.get("choice"))
                return web.json_response({"poll":result})
            if mode=="subscription":
                result=await winter_router.winter_run_db(hub.set_subscription,u,d.get("key"),d.get("enabled"))
                return web.json_response({"subscriptions":result})
            return web.json_response({"error":"Неизвестная операция"},status=400)
        if mode=="news":
            articles=await winter_router.winter_run_db(hub.news)
            subscriptions=await winter_router.winter_run_db(hub.subscriptions,u)
            return web.json_response({"articles":articles,"subscriptions":subscriptions})
        if mode=="polls":
            return web.json_response({"polls":await winter_router.winter_run_db(hub.polls,u)})
        if mode=="daily":
            yesterday=request.query.get("day")=="yesterday"
            data=await winter_router.winter_run_db(hub.activity,u,yesterday)
            subscriptions=await winter_router.winter_run_db(hub.subscriptions,u)
            return web.json_response({"daily":data,"subscriptions":subscriptions})
        if mode=="records":
            return web.json_response({"records":await winter_router.winter_run_db(hub.records,u)})
    except (ValueError,TypeError,OverflowError) as exc:
        return web.json_response({"error":str(exc)[:150] or "Некорректный запрос"},status=400)
    return web.json_response({"error":"Неизвестная операция"},status=400)

async def api_balance_history(request):
    u=api_uid(request)
    if not await winter_router.winter_run_db(winter_allowed,u):
        return web.json_response({"error":"Откройте бота или проверьте доступ"},status=403)
    try:
        return web.json_response(await winter_router.winter_run_db(dashboard.history,u,request.query.get("before")))
    except (ValueError,TypeError):
        return web.json_response({"error":"Некорректная страница"},status=400)

async def api_admin_dashboard(request):
    u=api_uid(request)
    if u not in ADMIN_IDS:return web.json_response({"error":"Только для админов"},status=403)
    mode=request.query.get("mode","chart")
    before=request.query.get("before")
    try:
        if request.method=="POST":
            if mode!="rewards":return web.json_response({"error":"Неизвестная операция"},status=400)
            d=await request.json()
            return web.json_response({"settings":await winter_router.winter_run_db(dashboard.save_rewards,u,d)})
        if mode=="search":
            return web.json_response({"players":await winter_router.winter_run_db(dashboard.search,request.query.get("q",""),True)})
        if mode=="player":
            result=await winter_router.winter_run_db(dashboard.admin_player,parse_uid(request.query.get("id")),before)
            if result is None:return web.json_response({"error":"Игрок не найден"},status=404)
            return web.json_response(result)
        if mode=="flags":return web.json_response(await winter_router.winter_run_db(dashboard.flags,before))
        if mode=="audit":return web.json_response(await winter_router.winter_run_db(dashboard.audit_log,before))
        if mode=="rewards":return web.json_response({"settings":await winter_router.winter_run_db(dashboard.rewards)})
        if mode=="chart":return web.json_response({"samples":await winter_router.winter_run_db(dashboard.chart)})
    except (ValueError,TypeError,OverflowError) as exc:
        return web.json_response({"error":str(exc)[:120] or "Некорректный запрос"},status=400)
    return web.json_response({"error":"Неизвестная операция"},status=400)

async def api_admin_operations(request):
    uid=api_uid(request)
    if uid not in ADMIN_IDS:return web.json_response({"error":"Только для админов"},status=403)
    mode=request.query.get("mode","settings")
    run=winter_router.winter_run_db
    try:
        if mode=="performance" and request.method=="GET":
            return web.json_response(dict(ops_monitor.performance(),load=load_guard.stats(),slow=tg.slow()))
        await run(dashboard.initialize)
        if mode=="luck":
            data=await request.json() if request.method=="POST" else None
            if request.method=="POST" and not isinstance(data,dict):raise ValueError("Некорректный запрос")
            return web.json_response(await run(winter_router.case_luck,uid,data))
        if mode=="cases":
            if request.method=="GET":return web.json_response(await run(winter_router.case_admin_read))
            # Only this authenticated administrator endpoint accepts compressed artwork uploads.
            data=await request.clone(client_max_size=10*1024*1024).json()
            return web.json_response(await run(winter_router.case_admin_save,uid,data))
        await run(hub.initialize)
        if request.method=="POST":
            d=await request.json()
            if not isinstance(d,dict):raise ValueError("Некорректный запрос")
            if mode=="settings":
                return web.json_response({"settings":await run(operations.set,uid,d.get("kind"),d.get("payload")),"features":FEATURES})
            if mode=="transfer_blocks":
                result=await run(operations.set_transfer_block,uid,d.get("target"),d.get("minutes"))
                return web.json_response({"blocks":await run(operations.transfer_blocks),"result":result})
            if mode=="schedule":
                key=await run(operations.schedule,uid,d.get("kind"),d.get("payload"),d.get("at"))
                return web.json_response({"id":key,"jobs":await run(operations.jobs)})
            if mode=="cancel":
                await run(operations.cancel,uid,d.get("id"))
                return web.json_response({"jobs":await run(operations.jobs)})
        elif mode=="settings":
            return web.json_response({"settings":await run(operations.refresh),"features":FEATURES})
        elif mode=="transfer_blocks":
            return web.json_response({"blocks":await run(operations.transfer_blocks)})
        elif mode=="schedule":
            return web.json_response({"jobs":await run(operations.jobs),"features":FEATURES})
        elif mode=="duplicates":
            return web.json_response(await run(operations.duplicates))
    except (ValueError,TypeError,OverflowError) as exc:
        return web.json_response({"error":str(exc)[:160] or "Некорректный запрос"},status=400)
    return web.json_response({"error":"Неизвестная операция"},status=400)


async def api_admin_backup(request):
    import shutil
    uid=api_uid(request)
    if uid not in ADMIN_IDS:return web.json_response({"error":"Только для админов"},status=403)
    try:
        data=await request.json()
        if not isinstance(data,dict) or data.get("confirmed") is not True: raise ValueError("Подтвердите скачивание приватной копии")
        task=asyncio.create_task(asyncio.to_thread(operations.backup,DATABASE_URL))
        try:
            path,fmt=await asyncio.shield(task)
        except asyncio.CancelledError:
            def cleanup(t):
                if not t.cancelled() and t.exception() is None:
                    shutil.rmtree(os.path.dirname(t.result()[0]),ignore_errors=True)
            task.add_done_callback(cleanup)
            raise
    except ValueError as exc:
        return web.json_response({"error":str(exc)[:160]},status=409)
    except Exception:
        logging.exception("Database backup failed")
        return web.json_response({"error":"Не удалось создать копию базы"},status=500)
    # Do not persist the archive, expose it at a public URL or send it to other accounts.
    try:
        from pathlib import Path
        await safe_audit(uid,"ops:backup",fmt)
        name=Path(path).name
        response=web.StreamResponse(headers={"Content-Type":"application/octet-stream","Content-Disposition":f'attachment; filename="{name}"',"Cache-Control":"no-store","X-Backup-Format":fmt,"Content-Length":str(os.path.getsize(path))})
        await response.prepare(request)
        with open(path,"rb") as f:
            while True:
                chunk=await asyncio.to_thread(f.read,256*1024)
                if not chunk:break
                await response.write(chunk)
        await response.write_eof()
        return response
    finally:shutil.rmtree(os.path.dirname(path),ignore_errors=True)


async def api_player_tools(request):
    u=api_uid(request)
    run=winter_router.winter_run_db
    if not await run(winter_allowed,u):return web.json_response({"error":"Откройте бота или проверьте доступ"},status=403)
    mode=request.query.get("mode","home")
    try:
        if request.method=="POST":
            d=await request.json()
            if not isinstance(d,dict):raise ValueError("Некорректный запрос")
            if mode=="home":
                if not isinstance(d.get("layout"),list):raise ValueError("Нужен список разделов")
                return web.json_response({"layout":await run(operations.home,u,d["layout"])})
            if mode=="read":
                if not isinstance(d.get("ids"),list):raise ValueError("Нужен список уведомлений")
                return web.json_response({"read":await run(operations.read_notices,u,d["ids"])})
        elif mode=="home":
            return web.json_response({"layout":await run(operations.home,u),"features":operations.cached["features"]})
        elif mode=="search":
            q=request.query.get("q","").strip()
            if not 1<=len(q)<=64:raise ValueError("Введите 1–64 символа")
            from case_catalog import active_catalog
            definitions=await run(winter_router.case_definitions)
            name=q.split("#",1)[0].strip().casefold()
            catalog=[dict(slug=i["slug"],name=i["name"],tier=t) for t,items in active_catalog(definitions).items() for i in items
                     if name and (name in i["name"].casefold() or name in i["slug"].casefold())][:12]
            players,nfts=await asyncio.gather(run(dashboard.search,q,False),run(operations.search_nfts,u,q))
            return web.json_response({"players":players,"nfts":nfts,"catalog":catalog})
        elif mode=="chart":
            await run(dashboard.initialize)
            return web.json_response(await run(operations.balance_chart,u,int(request.query.get("days","30"))))
        elif mode=="notifications":
            await run(dashboard.initialize)
            await run(hub.initialize)
            (main,luck),extra,read=await asyncio.gather(run(winter_router.winter_notifications,u,True),run(operations.extra_notices,u),run(operations.read_notices,u))
            feed=sorted(main+extra,key=lambda i:(i["at"] is None,i["at"] or 0),reverse=True)[:60]
            return web.json_response({"notifications":feed,"read":read,"luck":luck})
    except (ValueError,TypeError,OverflowError) as exc:
        return web.json_response({"error":str(exc)[:160] or "Некорректный запрос"},status=400)
    return web.json_response({"error":"Неизвестная операция"},status=400)


async def api_admin_stats(request):
    if api_uid(request) not in ADMIN_IDS:
        return web.json_response({"error":"Только для админов"},status=403)
    return web.json_response(await admin_overview())

async def api_activity(request):
    # One lightweight inbox read, rather than refreshing the player's entire inventory.
    u=api_uid(request)
    feed=await winter_router.winter_run_db(winter_router.winter_notifications,u)
    return web.json_response({"ok":True,"notifications":feed})

@web.middleware
async def monitor_web_errors(request,handler):
    started=time.monotonic()
    ok=False
    try:
        response=await handler(request)
        ok=response.status<500 or response.headers.get("X-Game-Paused")=="1"
        if not ok:ops_monitor.error("web",f"HTTP {response.status}")
        return response
    except (TimeoutError, psycopg2.OperationalError, psycopg2.InterfaceError, psycopg2.pool.PoolError) as exc:
        tg.report_button_error("web_db",exc)
        logging.exception("Database unavailable for %s",request.path)
        return web.json_response({"error":"Сервер занят. Обновите раздел и проверьте результат действия."},status=503)
    except web.HTTPException as exc:
        ok=exc.status<500
        if not ok:ops_monitor.error("web",f"HTTP {exc.status}")
        raise
    except Exception as exc:
        tg.report_button_error("web",exc)
        raise
    finally:
        if request.path.startswith("/api/") and request.path!="/api/admin/operations":
            ops_monitor.duration("web",time.monotonic()-started,ok)

async def index_handler(request):
    resp = web.FileResponse("index.html")
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

async def api_get_data(request):
    user_id = api_uid(request)
    return await winter_router.winter_run_db(_api_get_data, user_id)

def _api_get_data(user_id):
    # Obtain all wallet fields from the same snapshot. Never cache balances.
    with get_db() as conn:
        c=conn.cursor()
        c.execute("""SELECT coalesce(u.balance,0),coalesce(u.coins,0),coalesce(u.cases_opened,0),
             coalesce(p.free_cases,0),b.boost,b.until_ts,
             (SELECT started_at FROM battle_pass_settings WHERE id=1),
             EXISTS(SELECT 1 FROM user_sims WHERE user_id=t.uid),
             ARRAY(SELECT code FROM user_achievements WHERE user_id=t.uid AND claimed=1 ORDER BY achieved_at LIMIT 3),
             ARRAY(SELECT code FROM user_achievements WHERE user_id=t.uid),u.user_id
             FROM (SELECT %s::bigint uid) t LEFT JOIN users u ON u.user_id=t.uid
             LEFT JOIN battle_pass p ON p.user_id=t.uid LEFT JOIN battle_pass_boosts b ON b.user_id=t.uid""",(user_id,))
        balance,coins,opened,free,mult,end,start,sim,medals,owned,registered=c.fetchone()
        now=time.time()
        if start is None:
            season=bp_season(c)
        else:
            days=BP_SEASON_DAYS-int((now-start)//86400)
            season=dict(active=days>0,days_left=max(0,days),started_at=start)
        if registered is None:balance=10000
        codes=achievement_codes(opened,balance,sim)-set(owned)
        if codes and registered:
            grant_achievements(c,user_id,codes)
        conn.commit()
    boost=dict(boost=mult,until=end,left=end-now) if mult in (2,4,6,10) and end and end>now else None
    return web.json_response(dict(balance=balance,balance_exact=str(balance),coins=coins,cases_opened=opened,free_cases=free,
        bp_boost=boost,bp_season=season,is_admin=user_id in ADMIN_IDS,server_now=time.time(),
        medals=" ".join(ACHIEVEMENTS[k]["emoji"] for k in medals if k in ACHIEVEMENTS)))

# --- АДМИН: выдача везения всем игрокам через WebApp ---
async def api_admin_boost(request):
    user_id = api_uid(request)
    if user_id not in ADMIN_IDS:
        return web.json_response({"error": "Только для админов"}, status=403)
    try:
        data = await request.json()
        boost = int(data.get("boost", 0))
        seconds = int(data.get("seconds", 0))
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    if boost not in (2, 4, 6, 10):
        return web.json_response({"error": "Неверный множитель везения"}, status=400)
    if seconds <= 0 or seconds > 86400:
        return web.json_response({"error": "Время: от 1 секунды до 24 часов"}, status=400)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO battle_pass_boosts (user_id, boost, until_ts) "
            "SELECT user_id, %s, %s FROM users "
            "ON CONFLICT (user_id) DO UPDATE SET boost = EXCLUDED.boost, until_ts = EXCLUDED.until_ts",
            (boost, time.time() + seconds)
        )
        # Музыка включается у всех, пока админ её явно не выключит
        cursor.execute(
            "INSERT INTO app_settings (key, value) VALUES ('boost_music', '1') "
            "ON CONFLICT (key) DO UPDATE SET value = '1'"
        )
        conn.commit()
        conn.close()
        return web.json_response({"success": True, "boost": boost, "seconds": seconds})
    return await winter_router.winter_run_db(execute_db)

async def api_admin_boost_clear(request):
    user_id = api_uid(request)
    if user_id not in ADMIN_IDS:
        return web.json_response({"error": "Только для админов"}, status=403)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM battle_pass_boosts")
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)

async def api_music_state(request):
    """Глобальное состояние музыки + текущий везение-буст пользователя + объявление админа.
    Клиенты опрашивают это каждые ~3-5 сек — буст появляется/исчезает у всех
    сразу, без перезагрузки страницы."""
    user_id = api_uid(request)
    return await winter_router.winter_run_db(_api_music_state, user_id)

def _api_music_state(user_id):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""SELECT (SELECT value FROM app_settings WHERE key='boost_music'),
                              (SELECT value FROM app_settings WHERE key='admin_msg'),
                              boost,until_ts FROM (SELECT 1) t
                              LEFT JOIN battle_pass_boosts ON user_id=%s""",(user_id,))
        music,message,amount,end=cursor.fetchone()
        now=time.time()
        boost=dict(boost=amount,until=end,left=end-now) if amount in (2,4,6,10) and end and end>now else None
        banner = None
        if message and "\n" in message:
            ts_s, text = message.split("\n", 1)
            try:
                if time.time() - float(ts_s) < 10:
                    banner = text
            except ValueError:
                pass
        return web.json_response({"on": music=="1", "bp_boost": boost, "banner": banner})

async def api_admin_broadcast(request):
    """Объявление админа всем игрокам: баннер сверху на 10 секунд."""
    user_id = api_uid(request)
    if user_id not in ADMIN_IDS:
        return web.json_response({"error": "Только для админов"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Неверный запрос"}, status=400)
    text = (data.get("text") or "").strip()
    if not text:
        return web.json_response({"error": "Пустое сообщение"}, status=400)
    if len(text) > 200:
        text = text[:200]
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO app_settings (key, value) VALUES ('admin_msg', %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (f"{time.time()}\n{text}",)
        )
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)


async def api_admin_music_off(request):
    user_id = api_uid(request)
    if user_id not in ADMIN_IDS:
        return web.json_response({"error": "Только для админов"}, status=403)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO app_settings (key, value) VALUES ('boost_music', '0') "
            "ON CONFLICT (key) DO UPDATE SET value = '0'"
        )
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)

async def api_get_inventory(request):
    user_id = api_uid(request)
    return await winter_router.winter_run_db(_api_get_inventory, user_id)

def _api_get_inventory(user_id):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, item_name, price, COALESCE(item_type, 'normal') FROM user_inventory WHERE user_id = %s AND sold = 0", (user_id,))
        items = [{"id": r[0], "name": r[1], "price": r[2], "item_type": r[3], "emoji": "💻" if r[3] == "electronics" else "🎁"} for r in cursor.fetchall()]
        return web.json_response(items)

# --- БАТЛ-ПАСС (Хэллоуин, сезон 31 день, 50 уровней) ---
BP_MAX_LEVEL = 50
BP_SEASON_DAYS = 31
BP_TRACKS = ("normal", "donate")


def bp_level_xp(level):
    """XP, чтобы поднять уровень: 1-й — 100 XP, каждый следующий на x1.05 больше.
    Рост подобран так, чтобы весь пасс (50 уровней) проходился примерно за 24 дня
    при сезоне в 31 день — с запасом, не впритык (суммарно ~20 900 XP)."""
    return int(100 * (1.05 ** (level - 1)))


def bp_level_state(xp):
    """(уровень 0..50, XP внутри текущего уровня, XP нужно до следующего)."""
    level, passed = 0, 0
    while level < BP_MAX_LEVEL:
        need = bp_level_xp(level + 1)
        if xp >= passed + need:
            passed += need
            level += 1
        else:
            return level, xp - passed, need
    return level, xp - passed, 0


def bp_reward(level, track):
    """Награда уровня пасса. Донат-пасс: деньги x2, кейсы x2, бусты на 2 минуты."""
    donate = track == "donate"
    boost_secs = 120 if donate else 60
    # 10/20/30/40/50 — x4; кратные 3 — баланс (шаг +500к, донат x2); 3k+2 — x2; остальные — бесплатный кейс
    if level % 10 == 0 and level >= 10:
        return {"kind": "boost", "boost": 4, "duration": boost_secs, "emoji": "🍀",
                "name": f"x4 везение в кейсах · {boost_secs} сек"}
    if level == 1 or level % 3 == 0:
        amount = 500_000 if level == 1 else 500_000 * (level // 3 + 1)
        if donate:
            amount *= 2
        return {"kind": "balance", "emoji": "💰", "amount": amount,
                "name": f"Баланс +{amount:,} ¢".replace(",", " ")}
    if level % 3 == 2:
        return {"kind": "boost", "boost": 2, "duration": boost_secs, "emoji": "🍀",
                "name": f"x2 везение в кейсах · {boost_secs} сек"}
    cases = 2 if donate else 1
    return {"kind": "free_case", "emoji": "🎃", "amount": cases,
            "name": f"Бесплатный кейс «Хеллоуин кейс» ×{cases}"}


# Пул ежедневных квестов: сложность 0/1/2 -> цель и награда
BP_QUEST_POOL = [
    {"code": "open_cases", "emoji": "🎁", "tpl": "Открой кейсов: {t}",
     "targets": (3, 7, 15),
     "xp": ((100, 150), (150, 225), (225, 300)),
     "bal": ((250_000, 400_000), (500_000, 700_000), (750_000, 1_000_000))},
    {"code": "rare_drop", "emoji": "💎", "tpl": "Выбей предметов с шансом ≤15%: {t}",
     "targets": (1, 2, 4),
     "xp": ((100, 150), (150, 225), (225, 300)),
     "bal": ((250_000, 400_000), (500_000, 700_000), (750_000, 1_000_000))},
    {"code": "sell_value", "emoji": "💰", "tpl": "Продай предметов на {t} ¢",
     "targets": (1_000_000, 5_000_000, 15_000_000),
     "xp": ((100, 150), (150, 225), (225, 300)),
     "bal": ((250_000, 400_000), (500_000, 700_000), (750_000, 1_000_000))},
    {"code": "roll_sim", "emoji": "📱", "tpl": "Сделай прокруток сим-карт: {t}",
     "targets": (1, 3, 6),
     "xp": ((100, 150), (150, 225), (225, 300)),
     "bal": ((250_000, 400_000), (500_000, 700_000), (750_000, 1_000_000))},
    {"code": "market_buy", "emoji": "🛒", "tpl": "Купи сим-карт на рынке: {t}",
     "targets": (1, 2, 3),
     "xp": ((100, 150), (150, 225), (225, 300)),
     "bal": ((250_000, 400_000), (500_000, 700_000), (750_000, 1_000_000))},
]
BP_DONATE_XP = ((300, 375), (375, 437), (437, 500))
BP_DONATE_BAL = ((1_000_000, 1_300_000), (1_400_000, 1_700_000), (1_800_000, 2_000_000))


def bp_day_str():
    """Московский день — квесты обновляются раз в сутки (по МСК)."""
    from datetime import datetime, timezone, timedelta
    return (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%d")


def bp_daily_quests(user_id, day, track):
    """Детерминированные квесты дня: другие каждый день, свои у каждого игрока."""
    rng = random.Random(f"bp:{user_id}:{day}:{track}")
    n = 3 if track == "normal" else 2
    picks = rng.sample(range(len(BP_QUEST_POOL)), n)
    out = []
    for idx in picks:
        q = BP_QUEST_POOL[idx]
        diff = rng.randint(0, 2)
        if track == "donate":
            xp = rng.randint(*BP_DONATE_XP[diff])
            bal = rng.randint(*BP_DONATE_BAL[diff])
        else:
            xp = rng.randint(*q["xp"][diff])
            bal = rng.randint(*q["bal"][diff])
        target = q["targets"][diff]
        out.append({
            "code": q["code"], "emoji": q["emoji"], "difficulty": diff,
            "name": q["tpl"].format(t=f"{target:,}".replace(",", " ")),
            "target": target, "xp": xp, "balance": bal,
        })
    return out


def bp_bump(cursor, user_id, code, amount):
    """Накидывает прогресс дневного квеста (вызывать внутри транзакции до commit)."""
    if amount <= 0:
        return
    day = bp_day_str()
    for track in BP_TRACKS:
        codes = {q["code"] for q in bp_daily_quests(user_id, day, track)}
        if code not in codes:
            continue
        cursor.execute("""
            INSERT INTO battle_pass_daily (user_id, day, track, code, progress, claimed)
            VALUES (%s, %s, %s, %s, %s, 0)
            ON CONFLICT (user_id, day, track, code)
            DO UPDATE SET progress = battle_pass_daily.progress + EXCLUDED.progress
        """, (user_id, day, track, code, amount))


def bp_season(cursor):
    """Сезон стартует с первой активности и длится 31 день."""
    cursor.execute("INSERT INTO battle_pass_settings (id, started_at) VALUES (1, %s) ON CONFLICT (id) DO NOTHING", (time.time(),))
    cursor.execute("SELECT started_at FROM battle_pass_settings WHERE id = 1")
    start = cursor.fetchone()[0]
    days_left = BP_SEASON_DAYS - int((time.time() - start) // 86400)
    return {"active": days_left > 0, "days_left": max(0, days_left), "started_at": start}


def bp_get_boost(cursor, user_id):
    cursor.execute("SELECT boost, until_ts FROM battle_pass_boosts WHERE user_id = %s", (user_id,))
    row = cursor.fetchone()
    now = time.time()
    if row and row[0] in (2, 4, 6, 10) and row[1] > now:
        # left — секунды до конца буста, посчитанные на СЕРВЕРЕ: клиент отсчитывает
        # их своим монотонным таймером, поэтому кривые часы устройства не влияют
        return {"boost": row[0], "until": row[1], "left": max(0.0, row[1] - now)}
    return None


def bp_ensure_row(cursor, user_id):
    cursor.execute("INSERT INTO battle_pass (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING", (user_id,))


def bp_full_state(cursor, user_id, season=None):
    bp_ensure_row(cursor, user_id)
    if season is None:
        season = bp_season(cursor)
    cursor.execute("SELECT xp, free_cases, donate_pass, claimed_normal, claimed_donate FROM battle_pass WHERE user_id = %s", (user_id,))
    xp, free_cases, donate, cn, cd = cursor.fetchone()
    level, into, need = bp_level_state(xp)
    day = bp_day_str()
    cursor.execute("SELECT track, code, progress, claimed FROM battle_pass_daily WHERE user_id = %s AND day = %s", (user_id, day))
    prog = {(r[0], r[1]): (r[2], r[3]) for r in cursor.fetchall()}
    quests = {}
    for track in BP_TRACKS:
        qs = bp_daily_quests(user_id, day, track)
        for q in qs:
            p, c = prog.get((track, q["code"]), (0, 0))
            q["progress"] = p
            q["claimed"] = c
        quests[track] = qs
    return {
        "season": season,
        "level": level, "xp": xp, "xp_into": into, "xp_needed": need,
        "passed": level >= BP_MAX_LEVEL,
        "free_cases": free_cases,
        "donate_pass": bool(donate),
        "claimed_normal": [int(x) for x in cn.split(",") if x],
        "claimed_donate": [int(x) for x in cd.split(",") if x],
        "boost": bp_get_boost(cursor, user_id),
        "rewards": {t: [bp_reward(i, t) for i in range(1, BP_MAX_LEVEL + 1)] for t in BP_TRACKS},
        "quests": quests,
        "server_now": time.time(),
    }


async def api_battle_pass(request):
    user_id = api_uid(request)
    return await winter_router.winter_run_db(_api_battle_pass, user_id)

def _api_battle_pass(user_id):
    with get_db() as conn:
        cursor = conn.cursor()
        state = bp_full_state(cursor, user_id)
        state["success"] = True
        conn.commit()
        return web.json_response(state)


async def api_bp_claim(request):
    """Забрать награду уровня пасса."""
    try:
        data = await request.json()
        user_id = api_uid(request)
        level = int(data.get("level", 0))
        track = str(data.get("track", "normal"))
    except (TypeError, ValueError):
        return web.json_response({"success": False, "error": "Некорректные данные"}, status=400)
    if track not in BP_TRACKS or not (1 <= level <= BP_MAX_LEVEL):
        return web.json_response({"success": False, "error": "Некорректные данные"}, status=400)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        season = bp_season(cursor)
        if not season["active"]:
            conn.close()
            return web.json_response({"success": False, "error": "Сезон батл-пасса завершён"}, status=400)
        bp_ensure_row(cursor, user_id)
        cursor.execute("SELECT xp, donate_pass, claimed_normal, claimed_donate FROM battle_pass WHERE user_id = %s FOR UPDATE", (user_id,))
        xp, donate, cn, cd = cursor.fetchone()
        cur_level = bp_level_state(xp)[0]
        claimed_field = cn if track == "normal" else cd
        claimed = {int(x) for x in claimed_field.split(",") if x}
        if level in claimed:
            conn.close()
            return web.json_response({"success": False, "error": "Эта награда уже забрана"}, status=400)
        if level > cur_level:
            conn.close()
            return web.json_response({"success": False, "error": "Уровень ещё не получен"}, status=400)
        if track == "donate" and not donate:
            conn.close()
            return web.json_response({"success": False, "error": "Нужен донат-пасс — обращайтесь к @shaptes"}, status=400)

        reward = bp_reward(level, track)
        if reward["kind"] == "boost":
            if bp_get_boost(cursor, user_id):
                conn.close()
                return web.json_response({"success": False, "error": "Подожди, пока закончится эта удача! 🍀"}, status=400)
            cursor.execute(
                "INSERT INTO battle_pass_boosts (user_id, boost, until_ts) VALUES (%s, %s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET boost = EXCLUDED.boost, until_ts = EXCLUDED.until_ts",
                (user_id, reward["boost"], time.time() + reward["duration"]))
        elif reward["kind"] == "balance":
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (reward["amount"], user_id))
            check_achievements(cursor, user_id)
        else:  # free_case
            cursor.execute("UPDATE battle_pass SET free_cases = free_cases + %s WHERE user_id = %s", (reward["amount"], user_id))

        new_field = claimed_field + ("," if claimed_field else "") + str(level)
        col = "claimed_normal" if track == "normal" else "claimed_donate"
        cursor.execute(f"UPDATE battle_pass SET {col} = %s WHERE user_id = %s", (new_field, user_id))

        state = bp_full_state(cursor, user_id, season)
        cursor.execute("SELECT COALESCE(balance, 0), COALESCE(coins, 0) FROM users WHERE user_id = %s", (user_id,))
        bal = cursor.fetchone() or (0, 0)
        state["new_balance"], state["new_coins"] = bal[0], bal[1]
        state["balance_exact"] = str(bal[0])
        state["success"] = True
        conn.commit()
        conn.close()
        return web.json_response({"success": True, "reward": reward, "state": state})
    return await winter_router.winter_run_db(execute_db)


async def api_bp_claim_quest(request):
    """Забрать награду ежедневного квеста: XP + баланс."""
    try:
        data = await request.json()
        user_id = api_uid(request)
        track = str(data.get("track", "normal"))
        idx = int(data.get("idx", -1))
    except (TypeError, ValueError):
        return web.json_response({"success": False, "error": "Некорректные данные"}, status=400)
    if track not in BP_TRACKS:
        return web.json_response({"success": False, "error": "Некорректные данные"}, status=400)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        season = bp_season(cursor)
        if not season["active"]:
            conn.close()
            return web.json_response({"success": False, "error": "Сезон батл-пасса завершён"}, status=400)

        day = bp_day_str()
        quests = bp_daily_quests(user_id, day, track)
        if not (0 <= idx < len(quests)):
            conn.close()
            return web.json_response({"success": False, "error": "Квест не найден"}, status=400)
        q = quests[idx]

        bp_ensure_row(cursor, user_id)
        cursor.execute("SELECT donate_pass FROM battle_pass WHERE user_id = %s FOR UPDATE", (user_id,))
        row = cursor.fetchone()
        if track == "donate" and (not row or not row[0]):
            conn.close()
            return web.json_response({"success": False, "error": "Нужен донат-пасс — обращайтесь к @shaptes"}, status=400)

        cursor.execute(
            "SELECT progress, claimed FROM battle_pass_daily "
            "WHERE user_id = %s AND day = %s AND track = %s AND code = %s FOR UPDATE",
            (user_id, day, track, q["code"]))
        prow = cursor.fetchone()
        progress, claimed = prow if prow else (0, 0)
        if claimed:
            conn.close()
            return web.json_response({"success": False, "error": "Квест уже выполнен"}, status=400)
        if progress < q["target"]:
            conn.close()
            return web.json_response({"success": False, "error": "Квест ещё не выполнен"}, status=400)
        if prow:
            cursor.execute(
                "UPDATE battle_pass_daily SET claimed = 1 "
                "WHERE user_id = %s AND day = %s AND track = %s AND code = %s",
                (user_id, day, track, q["code"]))
        else:
            cursor.execute(
                "INSERT INTO battle_pass_daily (user_id, day, track, code, progress, claimed) VALUES (%s, %s, %s, %s, %s, 1)",
                (user_id, day, track, q["code"], q["target"]))

        cursor.execute("UPDATE battle_pass SET xp = xp + %s WHERE user_id = %s", (q["xp"], user_id))
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (q["balance"], user_id))
        check_achievements(cursor, user_id)

        state = bp_full_state(cursor, user_id, season)
        cursor.execute("SELECT COALESCE(balance, 0), COALESCE(coins, 0) FROM users WHERE user_id = %s", (user_id,))
        bal = cursor.fetchone() or (0, 0)
        state["new_balance"], state["new_coins"] = bal[0], bal[1]
        state["balance_exact"] = str(bal[0])
        conn.commit()
        conn.close()
        return web.json_response({"success": True, "quest": q, "state": state})
    return await winter_router.winter_run_db(execute_db)


async def api_open_case(request):
    try:
        data = await request.json()
        user_id = api_uid(request)
        case_id = int(data.get("case_id", 0))
    except (TypeError, ValueError):
        return web.json_response({"error": "Некорректные данные"}, status=400)

    cases_config = {
        1: {"price": 500000000, "currency": "balance", "items": [
            ("Игровой Телефон", 150000000, 35), ("Xbox", 250000000, 30),
            ("Плейстейшен 5", 650000000, 15), ("Игровой пк", 800000000, 5)]},
        2: {"price": 150000000, "currency": "balance", "items": [
            ("Жигуль", 50000000, 45), ("Камри", 100000000, 35), ("БМВ", 200000000, 15), ("БУГАТИ", 250000000, 5)]},
        3: {"price": 250000000, "currency": "balance", "items": [
            ("Кп по кв", 150000000, 45), ("Кп по мш", 200000000, 35), ("Кп по дм", 300000000, 15), ("Кп по флт", 400000000, 5)]},
        4: {"price": 100000000, "currency": "balance", "items": [
            ("Ключи от маленького домика", 35000000, 45), ("Средний домик", 65000000, 35), ("Большой дом", 125000000, 15), ("Пин Хаус", 200000000, 5)]},
        5: {"price": 150, "currency": "coins", "item_type": "electronics", "items": [
            ("Планшет", 50, 45), ("Телефон", 100, 25), ("Ноутбук", 150, 15), ("Хороший ПК", 250, 5)]},
        6: {"price": 10000000, "currency": "balance", "items": [
            ("Тыква", 5000000, 35), ("Череп", 7500000, 30), ("Заколдованный телефон", 15000000, 20),
            ("Заброшенный дом", 25000000, 10), ("Хеллоуин машина", 50000000, 5)]}
    }
    case_info = cases_config.get(case_id)
    if not case_info:
        return web.json_response({"error": "Кейс не найден"}, status=400)

    try:
        count = int(data.get("count", 1))
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(3, count))

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        currency = case_info["currency"]
        balance_field = "coins" if currency == "coins" else "balance"

        # Двойной клик: защита на уровне БД (работает даже при старом кеше и нескольких воркерах).
        # FOR UPDATE сериализует параллельные запросы одного пользователя.
        now_ts = time.time()
        cursor.execute("SELECT COALESCE(last_case_open_ts, 0) FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        guard_row = cursor.fetchone()
        if not guard_row:
            conn.rollback()
            conn.close()
            return web.json_response({"error": "Пользователь не найден"}, status=400)
        if now_ts - float(guard_row[0] or 0) < CASE_OPEN_COOLDOWN:
            conn.rollback()
            conn.close()
            return web.json_response({"error": "⏳ Подожди, пока откроется кейс"}, status=429)
        cursor.execute("UPDATE users SET last_case_open_ts = %s WHERE user_id = %s", (now_ts, user_id))

        # Бесплатные кейсы батл-пасса («Хеллоуин кейс») списываются первыми, остальное — за деньги
        free_used = 0
        if case_id == 6:
            cursor.execute("SELECT COALESCE(free_cases, 0) FROM battle_pass WHERE user_id = %s FOR UPDATE", (user_id,))
            fr = cursor.fetchone()
            have = fr[0] if fr else 0
            if have > 0:
                free_used = min(have, count)
                cursor.execute("UPDATE battle_pass SET free_cases = free_cases - %s WHERE user_id = %s", (free_used, user_id))
        paid_count = count - free_used
        total_price = case_info["price"] * paid_count

        if paid_count > 0:
            cursor.execute(f"SELECT COALESCE({balance_field}, 0) FROM users WHERE user_id = %s", (user_id,))
            row = cursor.fetchone()
            if not row or row[0] < total_price:
                conn.rollback()
                conn.close()
                return web.json_response({"error": "Недостаточно коинов" if currency == "coins" else "Недостаточно средств"}, status=400)

            # Атомарное списание за всё количество сразу — защита от гонок баланса
            cursor.execute(f"UPDATE users SET {balance_field} = COALESCE({balance_field}, 0) - %s WHERE user_id = %s AND COALESCE({balance_field}, 0) >= %s", (total_price, user_id, total_price))
            if cursor.rowcount == 0:
                conn.rollback()
                conn.close()
                return web.json_response({"error": "Недостаточно средств для открытия кейса"}, status=400)

        # Буст везения из пасса: x2/x4 = столько прокруток, берётся самый дорогой предмет
        boost_mult = 1
        active_boost = bp_get_boost(cursor, user_id)
        if active_boost:
            boost_mult = active_boost["boost"]

        items = []
        got_rare_drop = False
        rare_count = 0
        for _ in range(count):
            won_item = None
            for _try in range(boost_mult):
                roll = random.randint(1, 100)
                current_sum = 0
                cand = None
                for name, price, chance in case_info["items"]:
                    current_sum += chance
                    if roll <= current_sum:
                        cand = (name, price, chance)
                        break
                if cand is None:
                    continue  # пусто не бьёт предмет: с бустом берётся лучший исход
                if won_item is None or cand[1] > won_item[1]:
                    won_item = cand
            item_type = case_info.get("item_type", "normal")
            if won_item:
                name, price, chance = won_item
                if chance <= 5:
                    got_rare_drop = True
                if chance <= 15:
                    rare_count += 1
                cursor.execute("INSERT INTO user_inventory (user_id, item_name, price, sold, item_type) VALUES (%s, %s, %s, 0, %s) RETURNING id", (user_id, name, price, item_type))
                inv_id = cursor.fetchone()[0]
                items.append({"id": inv_id, "name": name, "price": price, "item_type": item_type})
            else:
                items.append({"name": None, "price": 0, "item_type": item_type})

        cursor.execute("UPDATE users SET cases_opened = COALESCE(cases_opened, 0) + %s WHERE user_id = %s", (count, user_id))
        check_achievements(cursor, user_id, {"case_legend"} if got_rare_drop else ())
        bp_bump(cursor, user_id, "open_cases", count)
        bp_bump(cursor, user_id, "rare_drop", rare_count)
        # XP батл-пасса за каждую открытую линию — пасс двигается и без квестов
        cursor.execute(
            "INSERT INTO battle_pass (user_id, xp) VALUES (%s, %s) "
            "ON CONFLICT (user_id) DO UPDATE SET xp = battle_pass.xp + EXCLUDED.xp",
            (user_id, count * 10))

        cursor.execute("SELECT balance, COALESCE(coins, 0) FROM users WHERE user_id = %s", (user_id,))
        balances = cursor.fetchone()
        cursor.execute("SELECT COALESCE(free_cases, 0) FROM battle_pass WHERE user_id = %s", (user_id,))
        fr = cursor.fetchone()
        free_cases_now = fr[0] if fr else 0
        conn.commit()
        conn.close()
        first = next((i for i in items if i["name"]), None)
        return web.json_response({
            "new_balance": balances[0], "balance_exact": str(balances[0]), "new_coins": balances[1],
            "count": count,
            "items": items,
            "item_name": first["name"] if first else None,
            "item_price": first["price"] if first else 0,
            "item_type": case_info.get("item_type", "normal"), "currency": currency,
            "free_cases": free_cases_now,
            "boost": active_boost,
            "free_used": free_used
        })
    return await winter_router.winter_run_db(execute_db)

async def api_sell_item(request):
    data = await request.json()
    user_id = api_uid(request)
    item_id = data.get("item_id")

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT price, COALESCE(item_type, 'normal') FROM user_inventory WHERE id = %s AND user_id = %s AND sold = 0", (item_id, user_id))
        item = cursor.fetchone()
        if not item:
            conn.close()
            return web.json_response({"success": False})

        price, item_type = item[0], item[1]
        # FOR UPDATE + sold=0 в условии: второй параллельный запрос не сможет продать предмет дважды
        cursor.execute("UPDATE user_inventory SET sold = 1 WHERE id = %s AND user_id = %s AND sold = 0", (item_id, user_id))
        if cursor.rowcount == 0:
            conn.rollback()
            conn.close()
            return web.json_response({"success": False})
    
        if item_type == "electronics":
            cursor.execute("UPDATE users SET coins = COALESCE(coins, 0) + %s WHERE user_id = %s", (price, user_id))
        else:
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (price, user_id))
        bp_bump(cursor, user_id, "sell_value", price)

        cursor.execute("SELECT balance, COALESCE(coins, 0) FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        new_bal, new_coins = row[0], row[1]
        conn.commit()
        conn.close()

        return web.json_response({"success": True, "new_balance": new_bal, "balance_exact": str(new_bal), "new_coins": new_coins})
    return await winter_router.winter_run_db(execute_db)


async def api_sell_items(request):
    """Продажа списка предметов (например, только что выигранных в кейсе).
    Один атомарный UPDATE ... RETURNING — сумма считается ровно по тем
    предметам, которые реально были проданы этим запросом."""
    try:
        data = await request.json()
        user_id = api_uid(request)
        item_ids = [int(i) for i in (data.get("item_ids") or [])][:50]
    except (TypeError, ValueError):
        return web.json_response({"success": False, "error": "Некорректные данные"}, status=400)
    if not item_ids:
        return web.json_response({"success": False, "error": "Нет предметов для продажи"}, status=400)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE user_inventory SET sold = 1 "
            "WHERE user_id = %s AND sold = 0 AND id = ANY(%s) "
            "RETURNING price, COALESCE(item_type, 'normal')",
            (user_id, item_ids))
        sold = cursor.fetchall()
        if not sold:
            conn.close()
            return web.json_response({"success": False, "error": "Предметы уже проданы"}, status=400)

        total_balance = sum(r[0] for r in sold if r[1] != "electronics")
        total_coins = sum(r[0] for r in sold if r[1] == "electronics")
        if total_balance:
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (total_balance, user_id))
        if total_coins:
            cursor.execute("UPDATE users SET coins = COALESCE(coins, 0) + %s WHERE user_id = %s", (total_coins, user_id))
        bp_bump(cursor, user_id, "sell_value", total_balance + total_coins)

        check_achievements(cursor, user_id)
        cursor.execute("SELECT balance, COALESCE(coins, 0) FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        conn.commit()
        conn.close()

        return web.json_response({
            "success": True, "sold_count": len(sold),
            "total_balance": total_balance, "total_coins": total_coins,
            "new_balance": row[0], "balance_exact": str(row[0]), "new_coins": row[1]
        })
    return await winter_router.winter_run_db(execute_db)


async def api_sell_all(request):
    """Продать весь инвентарь одним махом: electronics -> коины, обычные -> баланс."""
    try:
        user_id = api_uid(request)
    except (TypeError, ValueError):
        return web.json_response({"success": False, "error": "Некорректные данные"}, status=400)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        # Атомарно: параллельная продажа не продаст предмет дважды,
        # а деньги начисляются ровно за то, что успели продать мы
        cursor.execute(
            "UPDATE user_inventory SET sold = 1 WHERE user_id = %s AND sold = 0 "
            "RETURNING price, COALESCE(item_type, 'normal')",
            (user_id,))
        sold = cursor.fetchall()
        if not sold:
            conn.close()
            return web.json_response({"success": False, "error": "Инвентарь пуст"}, status=400)

        total_balance = sum(r[0] for r in sold if r[1] != "electronics")
        total_coins = sum(r[0] for r in sold if r[1] == "electronics")
        if total_balance:
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (total_balance, user_id))
        if total_coins:
            cursor.execute("UPDATE users SET coins = COALESCE(coins, 0) + %s WHERE user_id = %s", (total_coins, user_id))
        bp_bump(cursor, user_id, "sell_value", total_balance + total_coins)

        check_achievements(cursor, user_id)
        cursor.execute("SELECT balance, COALESCE(coins, 0) FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        conn.commit()
        conn.close()

        return web.json_response({
            "success": True, "sold_count": len(sold),
            "total_balance": total_balance, "total_coins": total_coins,
            "new_balance": row[0], "balance_exact": str(row[0]), "new_coins": row[1]
        })
    return await winter_router.winter_run_db(execute_db)


# Прокрутка сим-карт: стоимость списывается и результат считается ТОЛЬКО на сервере.
SIM_SPIN_COSTS = {"common": 1000000, "rare": 10000000, "epic": 50000000, "legendary": 250000000}
SIM_COIN_REWARDS = {"common": 1, "rare": 10, "epic": 50, "legendary": 400}

def generate_sim_number(category):
    def dig(n):
        return "".join(str(random.randint(0, 9)) for _ in range(n))

    if category == "common":
        d = dig(8)
    elif category == "rare":
        base = str(random.randint(0, 9))
        arr = [str(random.randint(0, 9)) for _ in range(8)]
        for idx in random.sample(range(8), 2):
            arr[idx] = base
        d = "".join(arr)
    elif category == "epic":
        repeat_count = 3 if random.random() < 0.6 else 4
        base = str(random.randint(0, 9))
        arr = [base] * repeat_count + [str(random.randint(0, 9)) for _ in range(8 - repeat_count)]
        random.shuffle(arr)
        d = "".join(arr)
    else:  # legendary
        rand = random.random() * 100
        roll = 1 if rand < 50 else 4 if rand < 80 else 5 if rand < 95 else 6 if rand < 99 else 8
        if roll == 1:
            d = dig(8)
        else:
            digit = str(random.randint(0, 9))
            arr = list(digit * roll + dig(8 - roll))
            random.shuffle(arr)
            d = "".join(arr)
    return f"+888 {d[:4]} {d[4:]}"

def sim_number_taken(cursor, number, user_id):
    """Проверяет, есть ли номер уже у кого-то в игре: в инвентарях,
    на рынке или в чужих текущих прокрутках."""
    cursor.execute("""
        SELECT 1 FROM user_sims WHERE number = %s
        UNION ALL SELECT 1 FROM market_sims WHERE number = %s
        UNION ALL SELECT 1 FROM pending_sims WHERE number = %s AND user_id <> %s
        LIMIT 1
    """, (number, number, number, user_id))
    return cursor.fetchone() is not None

async def api_roll_sim(request):
    try:
        data = await request.json()
        user_id = api_uid(request)
        category = str(data.get("category", ""))
    except (TypeError, ValueError):
        return web.json_response({"error": "Некорректные данные"}, status=400)

    cost = SIM_SPIN_COSTS.get(category)
    if cost is None:
        return web.json_response({"error": "Неизвестная категория"}, status=400)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()

        # Подбираем номер, которого ещё нет ни у кого в игре
        number = None
        for _ in range(20):
            cand = generate_sim_number(category)
            if not sim_number_taken(cursor, cand, user_id):
                number = cand
                break
        if number is None:
            conn.close()
            return web.json_response({"error": "Не удалось подобрать свободный номер — попробуйте ещё раз"}, status=400)

        # Один запрос вместо четырёх: проверка телефона + атомарное списание +
        # запись прокрутки + новый баланс. Меньше круговых обменов — меньше задержка.
        cursor.execute("""
            WITH ded AS (
                UPDATE users SET balance = balance - %s
                WHERE user_id = %s AND balance >= %s AND COALESCE(has_phone, 0) = 1
                RETURNING balance
            ), ins AS (
                INSERT INTO pending_sims (user_id, number, category, price, created_at)
                SELECT %s, %s, %s, %s, %s FROM ded
                ON CONFLICT (user_id) DO UPDATE SET
                    number = EXCLUDED.number, category = EXCLUDED.category,
                    price = EXCLUDED.price, created_at = EXCLUDED.created_at
                RETURNING 1
            )
            SELECT (SELECT balance FROM ded), (SELECT COUNT(*) FROM ins)
        """, (cost, user_id, cost, user_id, number, category, cost, time.time()))
        row = cursor.fetchone()
        if not row or row[1] == 0:
            # Отказ — уточняем причину (только в редком случае ошибки)
            cursor.execute("SELECT COALESCE(has_phone, 0), COALESCE(balance, 0) FROM users WHERE user_id = %s", (user_id,))
            diag = cursor.fetchone()
            conn.rollback()
            conn.close()
            if not diag:
                return web.json_response({"error": "Пользователь не найден"}, status=400)
            if not diag[0]:
                return web.json_response({"error": "Сначала купите телефон!"}, status=400)
            return web.json_response({"error": "Недостаточно средств для прокрутки!"}, status=400)

        new_balance = row[0]
        bp_bump(cursor, user_id, "roll_sim", 1)
        conn.commit()
        conn.close()

        return web.json_response({
            "success": True, "number": number, "category": category,
            "coins": SIM_COIN_REWARDS[category], "balance": new_balance, "balance_exact": str(new_balance)})
    return await winter_router.winter_run_db(execute_db)

async def api_buy_phone(request):
    data = await request.json()
    user_id = api_uid(request)
    cost = 2500000

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT has_phone FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        if not row:
            conn.close()
            return web.json_response({"error": "Пользователь не найден"}, status=400)
        if row[0]:
            conn.close()
            return web.json_response({"error": "У вас уже есть телефон!"}, status=400)

        # Атомарное списание стоимости телефона
        cursor.execute("UPDATE users SET balance = balance - %s, has_phone = 1 WHERE user_id = %s AND balance >= %s",
                       (cost, user_id, cost))
        if cursor.rowcount == 0:
            conn.rollback()
            conn.close()
            return web.json_response({"error": "Недостаточно средств"}, status=400)

        cursor.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
        new_balance = cursor.fetchone()[0]
        conn.commit()
        conn.close()
        return web.json_response({"success": True, "new_balance": new_balance, "balance_exact": str(new_balance)})
    return await winter_router.winter_run_db(execute_db)

async def api_get_sims(request):
    user_id = api_uid(request)
    return await winter_router.winter_run_db(_api_get_sims, user_id)

def _api_get_sims(user_id):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT has_phone FROM users WHERE user_id = %s", (user_id,))
        u_row = cursor.fetchone()
        has_phone = u_row[0] if u_row else 0

        cursor.execute("SELECT id, number, price, category FROM user_sims WHERE user_id = %s", (user_id,))
        sims = [{"id": r[0], "number": r[1], "price": r[2], "category": r[3]} for r in cursor.fetchall()]
        return web.json_response({"has_phone": has_phone, "sims": sims})

async def api_save_sim(request):
    try:
        await request.json()
    except (TypeError, ValueError):
        return web.json_response({"error": "Некорректные данные"}, status=400)
    user_id = api_uid(request)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()

        # Номер генерировал сервер при прокрутке — данные клиента игнорируем
        cursor.execute("SELECT number, category, price FROM pending_sims WHERE user_id = %s", (user_id,))
        pending = cursor.fetchone()
        if not pending:
            conn.close()
            return web.json_response({"error": "Нет свежей прокрутки — сначала крутаните номер!"}, status=400)
        number, category, price = pending
        earned_coins = SIM_COIN_REWARDS.get(category, 1)

        cursor.execute("SELECT 1 FROM user_sims WHERE number = %s", (number,))
        if cursor.fetchone():
            conn.close()
            return web.json_response({"error": "Этот номер уже занят!"}, status=400)

        cursor.execute("SELECT COUNT(*) FROM user_sims WHERE user_id = %s", (user_id,))
        if cursor.fetchone()[0] >= 5:
            conn.close()
            return web.json_response({"error": "Лимит номеров (максимум 5)"}, status=400)

        # Уникальный индекс в базе не даст создать дубликат даже при гонке
        try:
            cursor.execute("INSERT INTO user_sims (user_id, number, price, category) VALUES (%s, %s, %s, %s)", 
                           (user_id, number, earned_coins, category))
        except psycopg2.IntegrityError:
            conn.rollback()
            conn.close()
            return web.json_response({"error": "Этот номер уже занят!"}, status=400)
        cursor.execute("DELETE FROM pending_sims WHERE user_id = %s", (user_id,))

        extra = {"first_sim"}
        if category == "legendary":
            extra.add("sim_legend")
        check_achievements(cursor, user_id, extra)

        conn.commit()
        conn.close()

        return web.json_response({"success": True, "earned_coins": earned_coins})
    return await winter_router.winter_run_db(execute_db)

async def api_sell_sim(request):
    try:
        await request.json()
    except (TypeError, ValueError):
        return web.json_response({"error": "Некорректные данные"}, status=400)
    user_id = api_uid(request)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()

        # Категория берётся из ПОСЛЕДНЕЙ ПРОКРУТКИ на сервере, не из тела запроса
        cursor.execute("SELECT category FROM pending_sims WHERE user_id = %s", (user_id,))
        pending = cursor.fetchone()
        if not pending:
            conn.close()
            return web.json_response({"error": "Нет свежей прокрутки — сначала крутаните номер!"}, status=400)
        earned_coins = SIM_COIN_REWARDS.get(pending[0], 1)

        cursor.execute("DELETE FROM pending_sims WHERE user_id = %s", (user_id,))
        if cursor.rowcount == 0:
            conn.rollback()
            conn.close()
            return web.json_response({"error": "Номер уже обработан"}, status=400)

        cursor.execute("UPDATE users SET coins = COALESCE(coins, 0) + %s WHERE user_id = %s", (earned_coins, user_id))
        cursor.execute("SELECT coins FROM users WHERE user_id = %s", (user_id,))
        new_coins = cursor.fetchone()[0]
        conn.commit()
        conn.close()
        return web.json_response({"success": True, "new_coins": new_coins, "earned_coins": earned_coins})
    return await winter_router.winter_run_db(execute_db)

async def api_exchange_sim_coins(request):
    data = await request.json()
    user_id = api_uid(request)
    sim_id = data.get("sim_id")

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT category FROM user_sims WHERE id = %s AND user_id = %s FOR UPDATE", (sim_id, user_id))
        sim = cursor.fetchone()
    
        if not sim:
            conn.close()
            return web.json_response({"error": "Сим-карта не найдена"}, status=400)
    
        category = sim[0]
        coin_rewards = {
            "common": 1,
            "rare": 10,
            "epic": 50,
            "legendary": 400
        }
        earned_coins = coin_rewards.get(category, 1)

        cursor.execute("DELETE FROM user_sims WHERE id = %s", (sim_id,))
        cursor.execute("UPDATE users SET coins = COALESCE(coins, 0) + %s WHERE user_id = %s", (earned_coins, user_id))
        cursor.execute("SELECT coins FROM users WHERE user_id = %s", (user_id,))
        new_coins = cursor.fetchone()[0]

        conn.commit()
        conn.close()
        return web.json_response({"success": True, "new_coins": new_coins, "added_coins": earned_coins})
    return await winter_router.winter_run_db(execute_db)

async def api_market_get_listings(request):
    try:
        page = int(request.query.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    page = max(1, page)
    page_size = 8

    return await winter_router.winter_run_db(_api_market_get_listings, page,page_size)

def _api_market_get_listings(page,page_size):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM market_sims")
        total = cursor.fetchone()[0]
        pages = max(1, (total + page_size - 1) // page_size)
        if page > pages:
            page = pages
        cursor.execute(
            "SELECT id, seller_id, seller_name, sim_id, number, price, category FROM market_sims "
            "ORDER BY id DESC LIMIT %s OFFSET %s",
            (page_size, (page - 1) * page_size))
        listings = [
            {
                "id": r[0], "seller_id": r[1], "seller_name": r[2], 
                "sim_id": r[3], "number": r[4], "price": r[5], "category": r[6]
            } 
            for r in cursor.fetchall()
        ]
        return web.json_response({"listings": listings, "page": page, "pages": pages, "total": total})

async def api_market_list_sim(request):
    data = await request.json()
    user_id = api_uid(request)
    sim_id = data.get("sim_id")
    price = int(data.get("price", 0))

    if price <= 0:
        return web.json_response({"error": "Неверная цена"}, status=400)

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT number, price, category FROM user_sims WHERE id = %s AND user_id = %s FOR UPDATE", (sim_id, user_id))
        sim = cursor.fetchone()
        if not sim:
            conn.close()
            return web.json_response({"error": "Сим-карта не найдена в инвентаре"}, status=400)

        number, orig_price, category = sim[0], sim[1], sim[2]
        cursor.execute("SELECT custom_name, username FROM users WHERE user_id = %s", (user_id,))
        u = cursor.fetchone()
        seller_name = u[0] if u and u[0] else (u[1] if u and u[1] else "Игрок")

        cursor.execute("DELETE FROM user_sims WHERE id = %s", (sim_id,))
        cursor.execute(
            "INSERT INTO market_sims (seller_id, seller_name, sim_id, number, price, original_price, category) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (user_id, seller_name, sim_id, number, price, orig_price, category)
        )
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)

async def api_market_buy_sim(request):
    data = await request.json()
    user_id = api_uid(request)
    listing_id = data.get("listing_id")

    def purchase():
        conn = get_db()
        cursor = conn.cursor()
        # FOR UPDATE блокирует лот до конца транзакции — параллельные покупатели получат «Лот не найден»
        cursor.execute("SELECT seller_id, sim_id, number, price, category FROM market_sims WHERE id = %s FOR UPDATE", (listing_id,))
        listing = cursor.fetchone()
        if not listing:
            conn.close()
            return web.json_response({"error": "Лот не найден или уже куплен"}, status=400)

        seller_id, sim_id, number, price, category = listing
        if seller_id == user_id:
            conn.close()
            return web.json_response({"error": "Нельзя купить свою собственную сим-карту"}, status=400)

        cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        buyer_row = cursor.fetchone()
        if not buyer_row or buyer_row[0] < price:
            conn.close()
            return web.json_response({"error": "Недостаточно средств для покупки"}, status=400)

        cursor.execute("SELECT COUNT(*) FROM user_sims WHERE user_id = %s", (user_id,))
        if cursor.fetchone()[0] >= 5:
            conn.close()
            return web.json_response({"error": "В вашем инвентаре нет свободного места (максимум 5 сим-карт)"}, status=400)

        cursor.execute("UPDATE users SET balance = balance - %s WHERE user_id = %s AND balance >= %s", (price, user_id, price))
        if cursor.rowcount == 0:
            conn.rollback()
            conn.close()
            return web.json_response({"error": "Недостаточно средств для покупки"}, status=400)
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (price, seller_id))
        cursor.execute("INSERT INTO user_sims (user_id, number, price, category) VALUES (%s, %s, %s, %s)", (user_id, number, price, category))
        cursor.execute("DELETE FROM market_sims WHERE id = %s", (listing_id,))
    
        cursor.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
        new_balance = cursor.fetchone()[0]

        check_achievements(cursor, user_id, {"market_buy"})
        bp_bump(cursor, user_id, "market_buy", 1)
        conn.commit()
        conn.close()
        return seller_id, number, price, new_balance
    result = await winter_router.winter_run_db(purchase)
    if isinstance(result, web.Response):return result
    seller_id, number, price, new_balance = result
    try:
        await bot.send_message(seller_id, f"✅ Вы успешно продали сим-карту {number} за {price:,} ¢.".replace(",", " "))
    except Exception as e:
        print(f"Не удалось отправить продавцу уведомление о продаже: {e}")
    return web.json_response({"success": True, "new_balance": new_balance, "balance_exact": str(new_balance), "seller_notified": True})

async def api_market_cancel_sim(request):
    data = await request.json()
    user_id = api_uid(request)
    listing_id = data.get("listing_id")

    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT sim_id, number, price, original_price, category FROM market_sims WHERE id = %s AND seller_id = %s", (listing_id, user_id))
        listing = cursor.fetchone()
        if not listing:
            conn.close()
            return web.json_response({"error": "Лот не найден"}, status=400)

        sim_id, number, sale_price, orig_price, category = listing
        cursor.execute("SELECT COUNT(*) FROM user_sims WHERE user_id = %s", (user_id,))
        if cursor.fetchone()[0] >= 5:
            conn.close()
            return web.json_response({"error": "В инвентаре нет свободного места для возврата сим-карты"}, status=400)

        if orig_price is None:
            orig_price = sale_price

        cursor.execute("INSERT INTO user_sims (user_id, number, price, category) VALUES (%s, %s, %s, %s)", (user_id, number, orig_price, category))
        cursor.execute("DELETE FROM market_sims WHERE id = %s", (listing_id,))
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)

async def api_upgrader(request):
    # Reject old, cached Web App requests without touching balances or inventory.
    return web.json_response({"error": "Апгрейдер отключён"}, status=410)


ACTIVE_CRASH_ROUNDS = {}  # user_id -> {"bet": int, "crash_point": float}

async def api_crash_bet(request):
    try:
        data = await request.json()
        user_id = api_uid(request)
        action = data.get("action")
    except (TypeError, ValueError):
        return web.json_response({"error": "Некорректные данные"}, status=400)

    if action=="start" and user_id not in ADMIN_IDS and not operations.allowed("casino"):
        return web.json_response({"error":operations.feature_notice("casino")},status=503,headers={"X-Game-Paused":"1"})
    def play():
        # Guard the in-memory round even if the client disconnects mid-write.
        with load_guard.crash_locks[user_id % len(load_guard.crash_locks)]:
            return play_locked()

    def play_locked():
        conn = get_db()
        cursor = conn.cursor()

        if action == "start":
            try:
                bet = int(data.get("bet", 0))
            except (TypeError, ValueError):
                bet = 0
            if bet <= 0:
                conn.close()
                return web.json_response({"error": "Неверная ставка"}, status=400)

            # Атомарное списание: баланс не уйдёт в минус при гонках
            cursor.execute("UPDATE users SET balance = balance - %s WHERE user_id = %s AND balance >= %s", (bet, user_id, bet))
            if cursor.rowcount == 0:
                conn.rollback()
                conn.close()
                return web.json_response({"error": "Недостаточно средств"}, status=400)
            cursor.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
            new_balance = cursor.fetchone()[0]
            conn.commit()
            conn.close()

            r = random.random()
            if r < 0.12:
                crash_point = 1.00
            else:
                raw_val = random.random() ** 5
                crash_point = round(1.01 + raw_val * 14.0, 2)
                if crash_point > 15.0:
                    crash_point = 15.0

            ACTIVE_CRASH_ROUNDS[user_id] = {"bet": bet, "crash_point": crash_point}
            return web.json_response({
                "balance": new_balance, "balance_exact": str(new_balance),
                "crash_point": crash_point
            })

        if action == "cashout":
            rnd = ACTIVE_CRASH_ROUNDS.get(user_id)
            if not rnd:
                conn.close()
                return web.json_response({"error": "Активной ставки нет"}, status=400)
            try:
                multiplier = float(data.get("multiplier", 1.0))
            except (TypeError, ValueError):
                multiplier = 0.0
            # Сервер не выплатит больше точки крушения
            if multiplier < 1.0 or multiplier > rnd["crash_point"] + 1e-9:
                conn.close()
                return web.json_response({"error": "Некорректный множитель"}, status=400)

            win_amount = int(rnd["bet"] * multiplier)
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (win_amount, user_id))
            cursor.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
            row = cursor.fetchone()
            conn.commit()
            conn.close()
            del ACTIVE_CRASH_ROUNDS[user_id]

            return web.json_response({
                "balance": row[0], "balance_exact": str(row[0]),
                "win_amount": win_amount
            })

        if action == "crash":
            # Игрок проиграл — раунд закрывается без выплаты
            ACTIVE_CRASH_ROUNDS.pop(user_id, None)
            conn.close()
            return web.json_response({"success": True})

        conn.close()
        return web.json_response({"error": "Неверное действие"}, status=400)

    # --- САЙТ ДЛЯ КРЕАТОРОВ (/creator): обнова, промо для кр, бан-лист ---
    return await winter_router.winter_run_db(play)


async def creator_index_handler(request):
    resp = web.FileResponse("creator.html")
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

async def _creator_access(user_id: int):
    """(bool is_creator, bool is_admin)"""
    if not user_id:
        return False, False
    return (await is_creator(user_id)), (user_id in ADMIN_IDS)

async def api_ideas_get(request):
    user_id = api_uid(request)
    is_cr, is_adm = await _creator_access(user_id)
    if not is_cr:
        return web.json_response({"error": "Доступ только для креаторов"}, status=403)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT id, creator_name, title, body, status, created_at FROM update_ideas ORDER BY id DESC LIMIT 200")
        ideas = [
            {"id": r[0], "author": r[1], "title": r[2], "body": r[3], "status": r[4], "created_at": float(r[5] or 0)}
            for r in cursor.fetchall()
        ]
        conn.close()
        return web.json_response({"is_admin": is_adm, "ideas": ideas})
    return await winter_router.winter_run_db(execute_db)

async def api_ideas_post(request):
    user_id = api_uid(request)
    is_cr, _ = await _creator_access(user_id)
    if not is_cr:
        return web.json_response({"error": "Доступ только для креаторов"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    title = str(data.get("title", "")).strip()[:200]
    body = str(data.get("body", "")).strip()[:4000]
    if not title or not body:
        return web.json_response({"error": "Заполните название и идею"}, status=400)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        uname = None
        cursor.execute("SELECT username, custom_name FROM users WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        if row:
            uname = row[1] or ("@" + row[0] if row[0] else str(user_id))
        cursor.execute(
            "INSERT INTO update_ideas (creator_id, creator_name, title, body, status, created_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
            (user_id, uname, title, body, time.time())
        )
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)

async def api_idea_status(request):
    user_id = api_uid(request)
    if user_id not in ADMIN_IDS:
        return web.json_response({"error": "Только админ может одобрять/отклонять"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    idea_id = int(data.get("id", 0) or 0)
    status = data.get("status")
    if status not in ("approved", "rejected") or idea_id <= 0:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    def decide():
        with tg.transaction(get_db) as c:
            c.execute("SELECT status,creator_id FROM update_ideas WHERE id=%s FOR UPDATE",(idea_id,))
            row=c.fetchone()
            if not row:return None
            c.execute("UPDATE update_ideas SET status=%s WHERE id=%s",(status,idea_id))
            if row[1] and status=="approved" and row[0]!="approved":
                c.execute("UPDATE users SET balance=coalesce(balance,0)+500000000 WHERE user_id=%s",(row[1],))
            return row
    result=await load_guard.db.run(decide)
    if result is None:
        return web.json_response({"error":"Предложение не найдено"},status=404)
    prev_status,creator_id=result
    if creator_id:
        try:
            if status=="approved" and prev_status!="approved":
                await bot.send_message(
                    creator_id,
                    "✅ Вы получили 500кк за хорошую идею для обновы!"
                )
            elif status == "rejected" and prev_status != "rejected":
                await bot.send_message(
                    creator_id,
                    "😔 Ваше предложение к обнове было, к сожалению, отклонено."
                )
        except Exception as e:
            print(f"[ideas] Не удалось уведомить креатора {creator_id}: {e!r}")
    return web.json_response({"success": True})

async def api_idea_delete(request):
    user_id = api_uid(request)
    if user_id not in ADMIN_IDS:
        return web.json_response({"error": "Только админ может удалять предложения"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    idea_id = int(data.get("id", 0) or 0)
    if idea_id <= 0:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM update_ideas WHERE id = %s", (idea_id,))
        conn.commit()
        conn.close()
        return web.json_response({"success": True})
    return await winter_router.winter_run_db(execute_db)

async def api_creator_promo(request):
    user_id = api_uid(request)
    is_cr, _ = await _creator_access(user_id)
    if not is_cr:
        return web.json_response({"error": "Промокоды для кр могут вводить только креаторы"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    code = str(data.get("code", "")).strip().upper()
    if not code:
        return web.json_response({"success": False, "message": "❌ Введите промокод"})
    def redeem():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM creator_promo_used WHERE user_id = %s AND code = %s", (user_id, code))
        if cursor.fetchone():
            conn.commit(); conn.close()
            return web.json_response({"success": False, "message": "❌ Вы уже вводили этот промокод"})
        cursor.execute("SELECT reward, activations_left FROM creator_promo_codes WHERE code = %s FOR UPDATE", (code,))
        promo = cursor.fetchone()
        if not promo or promo[1] <= 0:
            conn.commit(); conn.close()
            return web.json_response({"success": False, "message": "❌ Этого промокода еще никто не создал"})
        reward = promo[0]
        cursor.execute("INSERT INTO creator_promo_used (user_id, code) VALUES (%s, %s) ON CONFLICT DO NOTHING", (user_id, code))
        if not cursor.rowcount:
            conn.close()
            return web.json_response({"success":False,"message":"❌ Вы уже вводили этот промокод"})
        cursor.execute("UPDATE creator_promo_codes SET activations_left = activations_left - 1 WHERE code = %s", (code,))
        cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + %s WHERE user_id = %s", (reward, user_id))
        conn.commit()
        conn.close()
        return reward
    reward=await load_guard.db.run(redeem)
    if isinstance(reward,web.Response):return reward
    try:
        await bot.send_message(
            user_id,
            f"✅ Вы успешно вписали промокод и получили {reward:,} ¢!".replace(",", " ")
        )
    except Exception as e:
        print(f"[creator_promo] Не удалось отправить сообщение {user_id}: {e!r}")
    return web.json_response({"success": True, "message": f"✅ Промокод активирован! Получено: +{reward:,} ¢".replace(",", " ")})

async def api_banlist_get(request):
    user_id = api_uid(request)
    is_cr, _ = await _creator_access(user_id)
    if not is_cr:
        return web.json_response({"error": "Доступ только для креаторов"}, status=403)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT username, user_id FROM users WHERE banned = 1 ORDER BY user_id DESC LIMIT 100")
        banned = [{"username": r[0], "user_id": r[1]} for r in cursor.fetchall()]
        conn.close()
        return web.json_response({"is_admin": user_id in ADMIN_IDS, "banned": banned})
    return await winter_router.winter_run_db(execute_db)

# --- БИТВЫ КЕЙСОВ (WebApp) ---
BATTLE_CASES = {
    1: {"name": "Игровой кейс", "price": 500000000, "items": [
        ("Игровой Телефон", 150000000, 35), ("Xbox", 250000000, 30),
        ("Плейстейшен 5", 650000000, 15), ("Игровой пк", 800000000, 5)]},
    2: {"name": "Машина кейс", "price": 150000000, "items": [
        ("Жигуль", 50000000, 45), ("Камри", 100000000, 35), ("БМВ", 200000000, 15), ("БУГАТИ", 250000000, 5)]},
    3: {"name": "Кп кейс", "price": 250000000, "items": [
        ("Кп по кв", 150000000, 45), ("Кп по мш", 200000000, 35), ("Кп по дм", 300000000, 15), ("Кп по флт", 400000000, 5)]},
    4: {"name": "Дом кейс", "price": 100000000, "items": [
        ("Ключи от маленького домика", 35000000, 45), ("Средний домик", 65000000, 35),
        ("Большой дом", 125000000, 15), ("Пин Хаус", 200000000, 5)]},
    6: {"name": "Хеллоуин кейс", "price": 10000000, "items": [
        ("Тыква", 5000000, 35), ("Череп", 7500000, 30), ("Заколдованный телефон", 15000000, 20),
        ("Заброшенный дом", 25000000, 10), ("Хеллоуин машина", 50000000, 5)]},
}
BATTLE_MAX_CASES = 10

def _battle_player_name(cursor, user_id):
    cursor.execute("SELECT custom_name, username FROM users WHERE user_id = %s", (user_id,))
    u = cursor.fetchone()
    if not u:
        return str(user_id)
    return u[0] or (("@" + u[1]) if u[1] else str(user_id))

def _battle_roll(case_ids):
    """Прокрутка кейсов: те же шансы, что и при обычном открытии."""
    items, total = [], 0
    for cid in case_ids:
        info = BATTLE_CASES[cid]
        roll = random.randint(1, 100)
        cur = 0
        won = None
        for name, price, chance in info["items"]:
            cur += chance
            if roll <= cur:
                won = (name, price)
                break
        # «Игровой кейс» в битвах никогда не даёт пустоту — всегда предмет
        if won is None and cid == 1:
            won = random.choice(info["items"])[:2]
        if won:
            items.append({"name": won[0], "price": won[1], "case_id": cid})
            total += won[1]
        else:
            items.append({"name": None, "price": 0, "case_id": cid})
    return items, total

async def api_battles_list(request):
    return await winter_router.winter_run_db(_api_battles_list, api_uid(request))

def _api_battles_list(user_id):
    with get_db() as conn:
        cursor = conn.cursor()
        # Показываем только живые битвы: открытые и те, что прямо сейчас крутятся.
        # Законченные — исчезают, смотреть их нельзя.
        cursor.execute(
            "SELECT id, creator_id, creator_name, opponent_id, opponent_name, vs_bot, "
            "cases, status, creator_total, opp_total, winner_id, created_at "
            "FROM case_battles WHERE status = 'open' "
            "OR (status = 'playing' AND finished_at IS NOT NULL AND finished_at > %s) "
            "ORDER BY id DESC LIMIT 30",
            (time.time(),)
        )
        battles = [{
            "id": r[0], "creator_id": r[1], "creator_name": r[2],
            "opponent_id": r[3], "opponent_name": r[4], "vs_bot": r[5],
            "case_ids": json.loads(r[6] or "[]"), "status": r[7],
            "creator_total": r[8] or 0, "opp_total": r[9] or 0,
            "winner_id": r[10], "created_at": float(r[11] or 0)
        } for r in cursor.fetchall()]
        return web.json_response({"battles": battles, "user_id": user_id})

async def api_battle_create(request):
    user_id = api_uid(request)
    try:
        data = await request.json()
        case_ids = [int(x) for x in (data.get("case_ids") or [])]
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    if not case_ids or len(case_ids) > BATTLE_MAX_CASES:
        return web.json_response({"error": f"Выбери от 1 до {BATTLE_MAX_CASES} кейсов"}, status=400)
    if any(cid not in BATTLE_CASES for cid in case_ids):
        return web.json_response({"error": "Такой кейс нельзя использовать в битве"}, status=400)
    total = sum(BATTLE_CASES[c]["price"] for c in case_ids)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
            row = cursor.fetchone()
            if not row or row[0] < total:
                return web.json_response({"error": "Недостаточно средств для создания битвы"}, status=400)
            cursor.execute(
                "UPDATE users SET balance = balance - %s WHERE user_id = %s AND balance >= %s",
                (total, user_id, total)
            )
            if cursor.rowcount == 0:
                return web.json_response({"error": "Недостаточно средств"}, status=400)
            cname = _battle_player_name(cursor, user_id)
            cursor.execute(
                "INSERT INTO case_battles (creator_id, creator_name, cases, status, created_at) "
                "VALUES (%s, %s, %s, 'open', %s) RETURNING id",
                (user_id, cname, json.dumps(case_ids), time.time())
            )
            bid = cursor.fetchone()[0]
            conn.commit()
            return web.json_response({"success": True, "battle_id": bid, "total": total})
        except Exception as e:
            conn.rollback()
            print(f"[battles] Ошибка создания: {e!r}")
            return web.json_response({"error": "Ошибка создания битвы"}, status=500)
        finally:
            conn.close()
    return await winter_router.winter_run_db(execute_db)

async def api_battle_join(request):
    user_id = api_uid(request)
    try:
        data = await request.json()
        bid = int(data.get("id", 0) or 0)
        with_bot = bool(data.get("bot", False))
    except Exception:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    if bid <= 0:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    def execute_db():
        conn = get_db()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT creator_id, cases, status FROM case_battles WHERE id = %s FOR UPDATE", (bid,))
            row = cursor.fetchone()
            if not row or row[2] != "open":
                return web.json_response({"error": "Битва не найдена или уже началась"}, status=400)
            creator_id, case_ids = row[0], json.loads(row[1] or "[]")
            total = sum(BATTLE_CASES[c]["price"] for c in case_ids if c in BATTLE_CASES)
            if not with_bot:
                if user_id == creator_id:
                    return web.json_response({"error": "Нельзя войти в свою битву"}, status=400)
                cursor.execute("SELECT balance FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
                b = cursor.fetchone()
                if not b or b[0] < total:
                    return web.json_response({"error": "Недостаточно средств для входа в битву"}, status=400)
                cursor.execute(
                    "UPDATE users SET balance = balance - %s WHERE user_id = %s AND balance >= %s",
                    (total, user_id, total)
                )
                if cursor.rowcount == 0:
                    return web.json_response({"error": "Недостаточно средств"}, status=400)
                opponent_id = user_id
                oname = _battle_player_name(cursor, user_id)
            else:
                if user_id != creator_id:
                    return web.json_response({"error": "Только создатель может играть с ботом"}, status=400)
                opponent_id = None
                oname = "🤖 Бот"
            # Прокрутка обеих сторон одновременно
            creator_items, creator_total = _battle_roll(case_ids)
            opp_items, opp_total = _battle_roll(case_ids)
            # У кого суммарно дороже — тот забирает все предметы. Ничья — за создателем.
            if creator_total >= opp_total:
                winner_id = creator_id
            else:
                winner_id = opponent_id
            if winner_id:
                for it in creator_items + opp_items:
                    if it["name"]:
                        cursor.execute(
                            "INSERT INTO user_inventory (user_id, item_name, price, sold, item_type) "
                            "VALUES (%s, %s, %s, 0, 'normal')",
                            (winner_id, it["name"], it["price"])
                        )
            # Статус «playing»: битва доступна для просмотра только пока крутится анимация
            play_duration = len(case_ids) * 3.0 + 2.0
            cursor.execute(
                "UPDATE case_battles SET opponent_id=%s, opponent_name=%s, vs_bot=%s, status='playing', "
                "creator_items=%s, opp_items=%s, creator_total=%s, opp_total=%s, winner_id=%s, finished_at=%s "
                "WHERE id=%s",
                (opponent_id, oname, 1 if with_bot else 0,
                 json.dumps(creator_items), json.dumps(opp_items),
                 creator_total, opp_total, winner_id, time.time() + play_duration, bid)
            )
            conn.commit()
            return web.json_response({"success": True})
        except Exception as e:
            conn.rollback()
            print(f"[battles] Ошибка входа: {e!r}")
            return web.json_response({"error": "Ошибка входа в битву"}, status=500)
        finally:
            conn.close()
    return await winter_router.winter_run_db(execute_db)

async def api_battle_state(request):
    try:
        bid = int(request.query.get("id", 0) or 0)
    except (TypeError, ValueError):
        bid = 0
    if bid <= 0:
        return web.json_response({"error": "Некорректные данные"}, status=400)
    return await winter_router.winter_run_db(_api_battle_state, api_uid(request),bid)

def _api_battle_state(user_id,bid):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, creator_id, creator_name, opponent_id, opponent_name, vs_bot, cases, status, "
            "creator_items, opp_items, creator_total, opp_total, winner_id, created_at, finished_at "
            "FROM case_battles WHERE id = %s", (bid,))
        r = cursor.fetchone()
        if not r:
            return web.json_response({"error": "Битва не найдена"}, status=404)
        status = r[7]
        finished_at = float(r[14] or 0)
        # Если время показа истекло — битва считается законченной (смотреть нельзя)
        if status == "playing" and finished_at and time.time() >= finished_at:
            status = "done"
        return web.json_response({
            "id": r[0], "creator_id": r[1], "creator_name": r[2],
            "opponent_id": r[3], "opponent_name": r[4], "vs_bot": r[5],
            "case_ids": json.loads(r[6] or "[]"), "status": status,
            "creator_items": json.loads(r[8]) if r[8] else None,
            "opp_items": json.loads(r[9]) if r[9] else None,
            "creator_total": r[10] or 0, "opp_total": r[11] or 0,
            "winner_id": r[12], "created_at": float(r[13] or 0),
            "user_id": user_id
        })

db_ready=asyncio.Event()

def account_blocked(uid):
    with get_db() as db:
        c=db.cursor()
        c.execute("SELECT 1 FROM users WHERE user_id=%s AND banned=1",(uid,))
        return bool(c.fetchone())


@router.callback_query.middleware()
async def legacy_access(handler,event,data):
    uid=event.from_user.id
    if uid not in ADMIN_IDS and await winter_router.winter_run_db(account_blocked,uid):
        return await event.answer("🔒 Доступ к игре ограничен.",show_alert=True)
    return await handler(event,data)


@web.middleware
async def legacy_web_access(request,handler):
    # New NFT and community routes already call winter_allowed.
    if request.path.startswith("/api/") and request.path not in (
        "/api/winter","/api/nft-market","/api/community","/api/hub","/api/music_state","/api/player-tools"
    ):
        uid=operation_context.get()[0]
        if uid not in ADMIN_IDS and await winter_router.winter_run_db(account_blocked,uid):
            return web.json_response({"error":"Доступ к игре ограничен."},status=403)
    return await handler(request)


async def web_server():
    @web.middleware
    async def ready(request,handler):
        if request.path=="/healthz":
            return web.Response(text="ready" if db_ready.is_set() else "starting",status=200 if db_ready.is_set() else 503)
        if not db_ready.is_set():raise web.HTTPServiceUnavailable(text="Идёт запуск. Повторите через несколько секунд.")
        return await handler(request)
    app = web.Application(middlewares=[ready,monitor_web_errors,telegram_auth_middleware,legacy_web_access])
    app.router.add_get("/", index_handler)
    app.router.add_get("/creator", creator_index_handler)
    app.router.add_get("/creator.html", creator_index_handler)
    # 3D-кейсы (SVG с прозрачным фоном)
    cases_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cases")
    if os.path.isdir(cases_dir):app.router.add_static("/cases/", path=cases_dir, name="cases")
    # Фоновая музыка WebApp
    music_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "music")
    if os.path.isdir(music_dir):app.router.add_static("/music/", path=music_dir, name="music")
    app.router.add_get("/winter-image/{slug}", winter_image)
    app.router.add_get("/api/winter", winter_api)
    app.router.add_post("/api/winter", winter_api)
    app.router.add_get("/api/nft-market", nft_market_api)
    app.router.add_get("/api/get_data", api_get_data)
    app.router.add_get("/api/community",api_community)
    app.router.add_get("/api/hub",api_hub)
    app.router.add_post("/api/hub",api_hub)
    app.router.add_get("/api/balance_history",api_balance_history)
    app.router.add_get("/api/admin/dashboard",api_admin_dashboard)
    app.router.add_post("/api/admin/dashboard",api_admin_dashboard)
    app.router.add_get("/api/admin/stats",api_admin_stats)
    app.router.add_get("/api/admin/operations",api_admin_operations)
    app.router.add_post("/api/admin/operations",api_admin_operations)
    app.router.add_post("/api/admin/backup",api_admin_backup)
    app.router.add_get("/api/player-tools",api_player_tools)
    app.router.add_post("/api/player-tools",api_player_tools)
    app.router.add_post("/api/activity",api_activity)
    app.router.add_get("/api/get_inventory", api_get_inventory)
    app.router.add_post("/api/open_case", api_open_case)
    app.router.add_post("/api/sell_item", api_sell_item)
    app.router.add_post("/api/sell_items", api_sell_items)
    app.router.add_post("/api/sell_all", api_sell_all)
    app.router.add_get("/api/battle_pass", api_battle_pass)
    app.router.add_post("/api/battle_pass/claim", api_bp_claim)
    app.router.add_post("/api/battle_pass/claim_quest", api_bp_claim_quest)
    app.router.add_post("/api/upgrader", api_upgrader)
    app.router.add_post("/api/crash", api_crash_bet)
    
    app.router.add_post("/api/buy_phone", api_buy_phone)
    app.router.add_get("/api/get_sims", api_get_sims)
    app.router.add_post("/api/roll_sim", api_roll_sim)
    app.router.add_post("/api/save_sim", api_save_sim)
    app.router.add_post("/api/sell_sim", api_sell_sim)
    app.router.add_post("/api/exchange_sim_coins", api_exchange_sim_coins)

    app.router.add_get("/api/market/get_listings", api_market_get_listings)
    app.router.add_post("/api/market/list_sim", api_market_list_sim)
    app.router.add_post("/api/market/buy_sim", api_market_buy_sim)
    app.router.add_post("/api/market/cancel_sim", api_market_cancel_sim)

    # --- Сайт креаторов ---
    app.router.add_get("/api/ideas", api_ideas_get)
    app.router.add_post("/api/ideas", api_ideas_post)
    app.router.add_post("/api/idea/status", api_idea_status)
    app.router.add_post("/api/idea/delete", api_idea_delete)
    app.router.add_post("/api/creator_promo", api_creator_promo)
    app.router.add_get("/api/banlist", api_banlist_get)

    # --- Битвы кейсов ---
    app.router.add_get("/api/battles", api_battles_list)
    app.router.add_post("/api/battles/create", api_battle_create)
    app.router.add_post("/api/battles/join", api_battle_join)
    app.router.add_get("/api/battle/state", api_battle_state)

    # --- Админ: везение всем игрокам ---
    app.router.add_post("/api/admin_boost", api_admin_boost)
    app.router.add_post("/api/admin_boost_clear", api_admin_boost_clear)
    # --- Общая музыка везения ---
    app.router.add_get("/api/music_state", api_music_state)
    app.router.add_post("/api/admin/music_off", api_admin_music_off)
    app.router.add_post("/api/admin/broadcast", api_admin_broadcast)
    
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 6543))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

def accrue_companies():
    incomes=[(level,info["income"]) for level,info in COMPANY_LEVELS.items()]
    values=",".join(["(%s::integer,%s::bigint)"]*len(incomes))
    params=[v for pair in incomes for v in pair]
    now=time.time()
    with get_db() as conn:
        c=conn.cursor()
        c.execute(f"""WITH rates(level,income) AS (VALUES {values}),
        locked AS (
            SELECT c.user_id,r.income*(100+5*coalesce(d.staff,0))/100 AS income,COALESCE(c.earned_balance,0) AS earned,
                   COALESCE(c.accrual_remainder,0) AS remainder,
                   LEAST(86400000,GREATEST(0,FLOOR((%s-COALESCE(c.last_claim,%s))*1000)))::bigint AS elapsed
            FROM user_companies c JOIN rates r ON r.level=c.level LEFT JOIN district d ON d.uid=c.user_id
            WHERE COALESCE(c.earned_balance,0)<24*r.income*(100+5*coalesce(d.staff,0))/100
            FOR UPDATE OF c SKIP LOCKED
        ), amounts AS (
            SELECT user_id,income,earned,remainder+income*elapsed AS total
            FROM locked WHERE elapsed>0
        )
        UPDATE user_companies c
        SET earned_balance=LEAST(24*a.income,a.earned+a.total/3600000),
            last_claim=%s,accrual_remainder=mod(a.total,3600000)
        FROM amounts a WHERE c.user_id=a.user_id
        """,(*params,now,now,now))
        conn.commit()

async def company_accrual_loop():
    """One batched accrual per tick, outside the event loop."""
    while True:
        try:
            await asyncio.to_thread(accrue_companies)
        except Exception:
            logging.exception("Company accrual failed")
        await asyncio.sleep(1)

async def dashboard_sample_loop():
    load_guard.background.set(True)
    while True:
        try:
            await winter_router.winter_run_db(dashboard.initialize)
            economy=await winter_router.winter_run_db(admin_economy)
            await winter_router.winter_run_db(dashboard.sample,ops_monitor.snapshot(),economy)
            await asyncio.sleep(900)
        except Exception:
            logging.exception("Dashboard snapshot unavailable; retrying")
            await asyncio.sleep(60)

async def community_delivery_loop():
    load_guard.background.set(True)
    released=False
    while True:
        try:
            if not released:
                await winter_router.winter_run_db(hub.release)
                released=True
            news,digests=await winter_router.winter_run_db(hub.deliveries)
            for uid,nid,title,body in news:
                try:await bot.send_message(uid,f"📰 {title}\n\n{body}\n\n/news")
                except Exception:pass
                await asyncio.sleep(.08)
            for uid in digests:
                try:
                    d=await winter_router.winter_run_db(hub.activity,uid,True)
                    await bot.send_message(uid,summary_text(d,True)+"\n\n/daily_stats")
                except Exception:pass
                await asyncio.sleep(.08)
        except Exception:
            logging.exception("Community notifications unavailable; retrying")
        await asyncio.sleep(60)

async def rarity_snapshot_loop():
    load_guard.background.set(True)
    while True:
        try:
            await winter_router.winter_run_db(winter_router.winter_initialize)
            await winter_router.winter_run_db(refresh_rarity_distribution,get_db)
            await asyncio.sleep(600)
        except Exception:
            logging.exception("NFT rarity snapshot unavailable; retrying")
            await asyncio.sleep(60)

async def operations_loop():
    load_guard.background.set(True)
    while True:
        try:
            await winter_router.winter_run_db(dashboard.initialize)
            await winter_router.winter_run_db(hub.initialize)
            await winter_router.winter_run_db(operations.run_due)
        except Exception:
            logging.exception("Operations scheduler unavailable")
        await asyncio.sleep(10)


async def operational_alert_loop():
    # Aggregate only error types and counts, never exception bodies or private data.
    last=0
    while True:
        await asyncio.sleep(60)
        if load_guard.db.waiting >= 8 and operations.cached["alerts"]:
            ops_monitor.error("queue","HighLoad")
        snapshot=ops_monitor.snapshot()
        if not operations.cached["alerts"]:
            last=snapshot["errors"]
            continue
        count=snapshot["errors"]-last
        if count<=0:continue
        last=snapshot["errors"]
        kinds=", ".join(dict.fromkeys(e["kind"] for e in snapshot["recent_errors"]))[:250]
        for uid in ADMIN_IDS:
            try:
                await asyncio.wait_for(original_send_message(uid,f"⚠️ Ошибки бота: {count} новых. Всего после запуска: {last}.\nТипы: {kinds}\nПодробнее: /admin → расширенная панель."),timeout=10)
            except Exception:pass
        # Max one digest per five minutes; failed alert delivery is not a new alert.
        await asyncio.sleep(240)


async def database_health_loop():
    while True:
        await asyncio.to_thread(ops_monitor.probe_database,get_db)
        await asyncio.sleep(30)

import auctions
import mines

def install_game_handlers():
    """Use identical routing, role checks and session middleware in tests and production."""
    async def activity_guard(handler,event,data):
        u=getattr(event,"from_user",None)
        if not u or u.is_bot:return await handler(event,data)
        ops_monitor.touch(u.id,"bot")
        name=getattr(getattr(data.get("handler"),"callback",None),"__name__","telegram")
        feature=bot_feature(name,event.data if isinstance(event,CallbackQuery) else None)
        if isinstance(event,CallbackQuery) and (event.data or "").startswith("fp:redeem:") and (control.blocked(u.id,"pass") or not operations.allowed("pass")):feature="pass"
        feature=feature or control.handlers.get(name)
        if feature and u.id not in ADMIN_IDS and control.blocked(u.id,feature):
            def log_attempt():
                with tg.transaction(get_db) as c:
                    c.execute("INSERT INTO incidents(uid,description) VALUES(%s,%s)",(u.id,"Попытка во время ограничения · "+feature))
            await asyncio.to_thread(log_attempt)
            return await event.answer("Действует персональное ограничение.")
        # Permit existing flow cancellation and market unlisting during feature pauses.
        cancelling=(isinstance(event,CallbackQuery) and (event.data or "").startswith(("gift:no:","fp:unlist:"))) or (isinstance(event,Message) and (event.text or "").strip().casefold() in ("отмена","/cancel","/start","я","профиль"))
        if feature and u.id not in ADMIN_IDS and not operations.allowed(feature) and not cancelling:
            notice=operations.feature_notice(feature)
            if isinstance(event,CallbackQuery):await event.answer(notice,show_alert=True)
            else:await event.answer(notice)
            return
        tag=name
        if name=="action" and isinstance(event,CallbackQuery):
            parts=(event.data or "").split(":")
            if len(parts)>1 and parts[1] in {"open","sell","buy","claim","takeall","daily","quest","album_claim","favorite","list","unlist","admin_keys","inv","item","page","calendar","cases","quests"}:
                tag="winter:"+parts[1]
            elif len(parts)>1 and parts[1]=="sell_all_confirm":
                tag="winter:sell_all"
        started=time.monotonic()
        token=operation_context.set((u.id,tag))
        try:
            res=await handler(event,data)
            own_grant=name=="grant" and str(u.id)==os.getenv("FLIPPY_OWNER_ID","")
            if (u.id in ADMIN_IDS and name in ADMIN_AUDITED_BOT) or own_grant:
                detail="Команда обработана (см. операции для подтверждения)"
                if name in {"admin_keys","keydrop","grant"}:
                    # These commands contain only player ID/nickname, key type and count.
                    raw=(getattr(event,"text","") or "").split()
                    if 2<=len(raw)<=4 and all(len(x)<=70 for x in raw):detail+=" · "+" ".join(raw[1:])
                await safe_audit(u.id,tag,detail)
            return res
        finally:
            tg.command_times.append((time.monotonic(),tag,(time.monotonic()-started)*1000))
            operation_context.reset(token)

    @dp.update.outer_middleware()
    async def button_trace(handler,event,data):
        q=event.callback_query
        op=tg.button_name(q.data if q else None)
        if not op:return await handler(event,data)
        print("button",op,"received",flush=True)
        try:
            result=await handler(event,data)
            print("button",op,"finished",flush=True)
            return result
        except Exception as exc:
            tg.report_button_error(op,exc)
            raise

    async def performance_guard(handler,event,data):
        load_guard.sample()
        started=time.monotonic();ok=False
        try:
            result=await handler(event,data)
            if isinstance(event,CallbackQuery):
                from aiogram.dispatcher.event.bases import UNHANDLED
                if result is UNHANDLED:
                    await event.answer("Кнопка устарела. Откройте меню заново.",show_alert=True)
            ok=True
            return result
        finally:
            ops_monitor.duration("bot",time.monotonic()-started,ok)

    dp.message.outer_middleware(performance_guard)
    dp.callback_query.outer_middleware(performance_guard)
    control.install_maintenance(dp, ADMIN_IDS, maintenance_active)
    gate=tg.InputGate()
    bot.session.middleware(gate.capture)
    bot.session.middleware(control.display)
    control.install(dp,get_db,winter_router.winter_run_db,ADMIN_IDS,is_flippy_owner,operations)
    dp.message.middleware(gate)
    dp.callback_query.middleware(gate)
    dp.message.middleware(activity_guard)
    dp.callback_query.middleware(activity_guard)
    mines.install(dp,get_db,winter_router.winter_run_db,check_ban_and_register)
    auctions.install(dp,get_db,winter_router.winter_run_db,is_flippy_owner)
    tg_admin.install(dp,get_db,winter_router.winter_run_db,ADMIN_IDS,is_flippy_owner,ops_monitor,operations)
    dp.include_router(install_hub(hub,ADMIN_IDS,winter_router.winter_run_db,winter_allowed,safe_audit))
    dp.include_router(winter_router)
    dp.include_router(router)
    
    return gate


def verify_existing_game():
    # Fail before any schema initialization if Railway points at a blank database.
    with get_db() as db:
        with db.cursor() as c:
            c.execute("SELECT EXISTS (SELECT 1 FROM public.users), "
                      "to_regclass('public.fp_chat_items') IS NOT NULL")
            if not all(c.fetchone()):
                raise RuntimeError("Expected the existing Flipe database")


async def connect_telegram():
    # Cache the identity used by aiogram polling, including after a cold start.
    for attempt in range(6):
        try:
            await asyncio.wait_for(bot.me(), timeout=15)
            return
        except (TelegramNetworkError, asyncio.TimeoutError):
            if attempt == 5:
                raise
            logging.warning("Telegram unavailable at startup, retrying")
            await asyncio.sleep(2 ** attempt)


async def main():
    if not ADMIN_IDS:
        raise RuntimeError("FLIPE_ADMIN_IDS must contain the administrator IDs")
    logging.getLogger().addHandler(ErrorMonitorHandler(ops_monitor))
    await web_server()
    if os.getenv("RAILWAY_SERVICE_ID"):
        if not DATABASE_URL or not any(is_flippy_owner(uid) for uid in ADMIN_IDS):
            raise RuntimeError("Check Railway database and owner settings")
        await tg.startup(verify_existing_game)
    await connect_telegram()
    await tg.startup(init_db)
    await tg.startup(winter_router.winter_initialize)
    await tg.startup(dashboard.initialize)
    await tg.startup(operations.refresh)
    await tg.startup(hub.initialize)
    operations.personal_block=control.blocked
    await tg.startup(lambda:control.init(get_db))
    import admin_access
    await tg.startup(lambda:admin_access.restore(get_db,ADMIN_IDS,int(os.getenv("FLIPPY_OWNER_ID") or 0)))
    install_game_handlers()
    db_ready.set()
    logging.getLogger("aiogram.dispatcher").setLevel(logging.INFO)
    print("Flipe database and Telegram ready", flush=True)
    from aiogram.types import MenuButtonWebApp, WebAppInfo
    # Меняем версию URL, чтобы Telegram принудительно перекачивал WebApp при деплое
    web_app_url = WEB_ORIGIN + "/?v=" + str(int(time.time()))
    async def menu_update():
        for attempt in range(5):
            try:
                await asyncio.wait_for(bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="🎰 Кейсы",web_app=WebAppInfo(url=web_app_url))),timeout=8)
                logging.warning("Telegram Web App menu updated")
                return
            except (TelegramNetworkError, asyncio.TimeoutError):
                await asyncio.sleep(2 ** attempt)
            except TelegramAPIError:
                break
        logging.warning("Could not update menu button")
    await asyncio.gather(
        menu_update(),
        tg.delivery(get_db,bot),
        auctions.monitor(get_db,winter_router.winter_run_db),
        auctions.announce(get_db,winter_router.winter_run_db,bot,winter_router.case_art),
        control.monitor(get_db,operations,ADMIN_IDS),
        dp.start_polling(bot, tasks_concurrency_limit=96),
        company_accrual_loop(),
        dashboard_sample_loop(),
        community_delivery_loop(),
        rarity_snapshot_loop(),
        operations_loop(),
        operational_alert_loop(),
        database_health_loop()
    )

if __name__ == "__main__":
    asyncio.run(main())

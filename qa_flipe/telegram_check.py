# Use only the bundled PGlite test database and an intercepted Telegram session.
import datetime as dt
import json
import os
import subprocess
import secrets
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Always use a disposable, locally generated placeholder for the mocked session.
os.environ.update(BOT_TOKEN=f"0:{secrets.token_hex(8)}", DATABASE_URL="invalid", FLIPE_ADMIN_IDS="1")
import bot
import flippy_chat
import tg_admin
import tg_core as tg
import tg_market
import tg_profile as profile

p = subprocess.Popen(
    ["node", str(Path(__file__).with_name("db.mjs"))],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    text=True,
)
lock = threading.Lock()


class DB:
    def __init__(self):
        lock.acquire()
        self.execute("BEGIN")

    def cursor(self):
        return self

    def execute(self, sql, args=()):
        for i in range(len(args)):
            sql = sql.replace("%s", "$" + str(i + 1), 1)
        args=[str(n) if isinstance(n,int) and abs(n)>=2**53 else n for n in args]
        p.stdin.write(json.dumps([sql, args], default=str) + "\n")
        p.stdin.flush()
        result = json.loads(p.stdout.readline())
        if isinstance(result, dict):
            raise Exception(result, sql)
        self.rows, self.rowcount = result
        self.rowcount = self.rowcount or len(self.rows)

    def fetchone(self):
        return self.fetchall(1)[0] if self.rows else None

    def fetchall(self, n=100000):
        rows, self.rows = self.rows[:n], self.rows[n:]

        def val(x):
            if isinstance(x, str) and len(x) == 24 and x[10] == "T" and x[-1] == "Z":
                return dt.datetime.fromisoformat(x)
            return x

        return [tuple(map(val, r)) for r in rows]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def rollback(self):
        self.execute("ROLLBACK")

    def commit(self):
        self.execute("COMMIT")

    def close(self):
        self.rollback()
        lock.release()


bot.get_db = DB
bot.init_db()
bot.init_db()
r = flippy_chat.install(DB, [1])
r.winter_initialize()
bot.dashboard.get_db = DB
# Upgrade a populated legacy schema including its existing audit trigger.
import game_dashboard
with tg.transaction(DB) as c:
    legacy=game_dashboard.SCHEMA.split("-- Keep the ledger")[0]+"CREATE OR REPLACE FUNCTION"+game_dashboard.SCHEMA.split("CREATE OR REPLACE FUNCTION")[1]
    c.execute(legacy)
    c.execute("INSERT INTO users(user_id,balance,bank_balance) VALUES(555,123,77)")
    c.execute("UPDATE users SET balance=456 WHERE user_id=555")
    c.execute(__import__("mines").SCHEMA.replace("stake numeric(38,0)","stake bigint"))
bot.dashboard.initialize()
with tg.transaction(DB) as c:
    c.execute("SELECT balance,bank_balance FROM users WHERE user_id=555")
    assert c.fetchone()==(456,77)
    c.execute("SELECT balance_delta,balance_after FROM game_balance_ledger WHERE uid=555")
    assert c.fetchall()==[(333,456)]
    c.execute("DELETE FROM users WHERE user_id=555")
    c.execute("DELETE FROM game_balance_ledger WHERE uid=555")
    c.execute(game_dashboard.SCHEMA)
print("WALLET MIGRATION PASS")
bot.operations.get_db = DB
bot.operations.refresh()
bot.control.init(DB)
print("schema OK")

if "--economy-only" in sys.argv:
    from economy_check import check
    try:
        check(DB)
    finally:
        p.stdin.close()
        p.wait(timeout=40)
    raise SystemExit(0)


def sql(query, args=()):
    with tg.transaction(DB) as c:
        c.execute(query, args)
        return c.fetchall()


sql(
    "INSERT INTO users(user_id,username,balance) VALUES(1,'one',5000000000000),(2,'two',100000),(3,'three',400000)"
)
a = tg.transfer(DB, 1, "1", "@two", 10**12)
print(a[0])
k = a[1].inline_keyboard[0][0].callback_data.split(":")[-1]
assert tg.transfer(DB, 3, "3", token=k)[1] is None
print(tg.transfer(DB, 1, "2", token=k)[0])
assert tg.transfer(DB, 1, "4", token=k)[1] is None
assert sql("SELECT balance FROM users WHERE user_id=1") == [(4000000000000,)]
print(tg.history(DB, 1))
print(r.winter_mutate(1, ["fp", "open", "dailyfree"], "open:1")[0])
print(r.winter_mutate(1, ["fp", "open", "dailyfree"], "open:1")[0])
assert r.inventory_page(1, 0)[1] == 1
assert r.inventory_page(2, 0)[1] == 0
print(profile.caption(profile.profile(DB, 1, "Test"))[0])
print(r.pass_data(1))
print(r.winter_mutate(1, ["fp", "daily"])[0])
sql("UPDATE fp_chat_players SET premium=true,xp=5000 WHERE uid=1")
print(r.winter_mutate(1, ["fp", "takeall"])[0])
print(r.winter_mutate(1, ["fp", "takeall"])[0])
assert sql("SELECT count(*) FROM fp_chat_claims") == [(100,)]
i = sql("SELECT id FROM fp_chat_items")[0][0]
assert "1 млн" in r.winter_mutate(1, ["fp","list",i,999999])[0]
print(r.winter_mutate(1, ["fp", "list", i, 1000000])[0])
v = sql("SELECT listed_at::text FROM fp_chat_items")[0][0]
with tg.transaction(DB) as c:
    k = tg.intent(c, 2, "lot", [i, 1000000, 1, v, "mine", 0, "new", 1000000100000])
    k2 = tg.intent(c, 3, "lot", [i, 1000000, 1, v, "mine", 0, "new", 400000])
with tg.transaction(DB) as c:
    print(tg_market.settle(c, 2, k, True))
with tg.transaction(DB) as c:
    print(tg_market.settle(c, 3, k2, True))
assert sql("SELECT uid FROM fp_chat_items") == [(2,)]
with tg.transaction(DB) as c:
    k = tg.intent(c, 1, "grant", [2, "coins", 3, ""])
    print(tg_admin.award(c, 1, k, False))
    print(tg_admin.award(c, 1, k, False))
assert sql("SELECT coins FROM users WHERE user_id=2") == [(3,)]
id = tg.drop_create(DB, 1, 9, 4, 2, 20)
assert tg.drop_claim(DB, 2, 9, id)[1] == False
assert tg.drop_claim(DB, 2, 9, id)[1] == False
assert tg.drop_claim(DB, 3, 9, id)[1] == True
print("PASS")


import asyncio
import time

from aiogram import Dispatcher
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageCaption,
    EditMessageText,
    GetUserProfilePhotos,
    SendMessage,
    SendPhoto,
)
from aiogram.types import CallbackQuery, Message, Update, UserProfilePhotos


async def run():
    dp = bot.dp
    bot.ADMIN_IDS[:] = [1]
    os.environ["FLIPPY_OWNER_ID"]="1"
    bot.owner_nft_service.get_db=DB
    bot.owner_nft_service.init_cases=r.winter_initialize
    bot.hub.get_db=DB
    bot.hub.initialize()
    bot.winter_router=r
    bot.operations.personal_block=bot.control.blocked
    gate=bot.install_game_handlers()
    b = bot.bot
    from types import SimpleNamespace
    b._me = SimpleNamespace(id=b.id,username="FlipeTestBot",active_usernames=[])

    user = dict(id=1, is_bot=False, first_name="Муслим", username="one")
    chat = dict(id=1, type="private")
    replies = []
    acks = []

    personal_menus=[]
    async def fake(make_request, bot, method):
        from aiogram.methods import SetChatMenuButton
        if isinstance(method,SetChatMenuButton):
            personal_menus.append(method)
            return True
        if isinstance(method, AnswerCallbackQuery):
            acks.append(method.callback_query_id)
            return True
        if isinstance(method, GetUserProfilePhotos):
            return UserProfilePhotos(total_count=0, photos=[])
        if isinstance(method, DeleteMessage):
            return True
        assert isinstance(
            method, (SendMessage, EditMessageText, SendPhoto, EditMessageCaption)
        ), type(method)
        reply = Message(
            message_id=len(replies) + 100,
            chat=chat,
            date=int(time.time()),
            edit_date=int(time.time()) if isinstance(method,(EditMessageText,EditMessageCaption)) else None,
            text=getattr(method, "text", None),
            caption=getattr(method, "caption", None),
            reply_markup=method.reply_markup if hasattr(method.reply_markup,"inline_keyboard") else None,
        )
        replies.append(reply)
        print("screen", (reply.text or reply.caption)[:32])
        return reply

    b.session.middleware(fake)

    async def dispatch(key, expect=None, button=False, reply=None):
        mid = len(replies) + 1000
        gate.recent.clear()
        before = len(replies)
        if button:
            msg = replies[-1]
            items = [
                btn.callback_data
                for row in msg.reply_markup.inline_keyboard
                for btn in row
                if btn.callback_data
            ]
            assert all(len(i.encode()) <= 64 for i in items)
            data = next((i for i in items if i.startswith(key)), None)
            assert data, (key, items)
            update = Update(
                update_id=mid,
                callback_query=CallbackQuery(
                    id=str(mid),
                    from_user=user,
                    message=msg,
                    chat_instance="1",
                    data=data,
                ),
            )
        else:
            update = Update(
                update_id=mid,
                message=Message(
                    message_id=mid,
                    chat=chat,
                    from_user=user,
                    text=key, reply_to_message=reply,
                    date=int(time.time()),
                ),
            )
        await dp.feed_update(b, update)
        assert len(replies) > before, (key, before)
        if expect:
            assert expect in (replies[-1].text or replies[-1].caption), key

    await dispatch("/webapp","Web App")
    assert personal_menus[-1].chat_id==1
    assert personal_menus[-1].menu_button.web_app.url==replies[-1].reply_markup.inline_keyboard[0][0].web_app.url
    print("WEBAPP LAUNCH PASS")
    promo=Update(update_id=751998,message=Message(message_id=751998,chat=chat,from_user=user,
        text="промо RE-PLAY 2кк 4",date=int(time.time())))
    await dp.feed_update(b,promo)
    assert "создан" in replies[-1].text
    sql("UPDATE promo_codes SET activations_left=3 WHERE code='RE-PLAY'")
    gate.recent.clear()
    previous=len(replies)
    await dp.feed_update(b,promo)
    assert len(replies)==previous
    await dispatch("промокод RE-PLAY 1ккк 5", "уже существует")
    assert sql("SELECT reward,activations_left FROM promo_codes WHERE code='RE-PLAY'")==[(2000000,3)]
    await dispatch("Промокод CASH 1т 99999999999999999", "Проверьте")
    await dispatch("админ","АДМИН")
    await dispatch("admin_creator_promo","для креаторов",True)
    await dispatch("GIFT 100кк 5","создан")
    assert sql("SELECT activations_left FROM creator_promo_codes WHERE code='GIFT'")==[(5,)]
    await dispatch("промо TOOLARGE 1000000001 4", "до 1 млрд")
    assert not sql("SELECT * FROM promo_codes WHERE code='TOOLARGE'")
    sql("INSERT INTO app_settings VALUES('retired_promo:OLD_CODE','test')")
    await dispatch("промо old_code 2кк 4", "отключён")
    await dispatch("промокод для кр OLD_CODE 2кк 3", "отключён")
    assert not sql("SELECT * FROM promo_codes WHERE code='OLD_CODE'")
    print("REPLAY AND PROMO PASS")
    await dispatch("я", "ПРОФИЛЬ")
    await dispatch("me:stats", "СТАТИСТИКА", True)
    await dispatch("pay:history", "ПЕРЕВОДЫ", True)
    await dispatch("пасс", "50/100")
    buttons=[b for row in replies[-1].reply_markup.inline_keyboard for b in row]
    assert any(b.callback_data=="fp:quests" and b.style=="primary" for b in buttons)
    assert all(b.style=="success" for b in buttons if b.callback_data.startswith("fp:claim:"))
    assert any(b.callback_data=="fp:page:10" for b in buttons)
    for page in range(10,20):
        await dispatch(f"fp:page:{page}",f"Награды {page*5+1}–{page*5+5}",True)
    assert "Сюрприз" in replies[-1].text and "Spectrum" not in replies[-1].text
    buttons=[b for row in replies[-1].reply_markup.inline_keyboard for b in row]
    assert not any(b.callback_data.startswith("fp:claim:") or b.callback_data=="fp:page:20" for b in buttons)
    before_preview=sql("SELECT count(*) FROM fp_chat_claims WHERE uid=1")
    await dispatch("fp:preview:100:0","Бесплатно · уровень 100",True)
    assert before_preview==sql("SELECT count(*) FROM fp_chat_claims WHERE uid=1")
    await dispatch("fp:quests", "ЗАДАНИЯ", True)
    await dispatch("fp:current", "50/100", True)
    await dispatch("квесты","ЗАДАНИЯ")
    await dispatch("fp:quest:open","Получено +120 XP",True)
    await dispatch("fp:milestone:5","Получено +150 XP",True)
    left=r.winter_state(1)["workshop"]["quest_xp"]
    assert left>0
    await dispatch("fp:quest:all",f"Получено +{left} XP",True)
    assert r.winter_state(1)["xp"]==5270+left
    assert r.winter_state(1)["workshop"]["quest_xp"]==0
    await dispatch("забрать xp","Нет доступных наград XP")
    await dispatch("квесты","ЗАДАНИЯ")
    print("TELEGRAM XP PASS")
    await dispatch("fp:current", "Награды", True)
    await dispatch("fp:calendar", "КАЛЕНДАРЬ", True)
    await dispatch("работа","РАБОТА")
    await dispatch("work_bottles","РАБОТА",True)
    await dispatch("work_metal","РАБОТА",True)
    await dispatch("work_steal","РАБОТА",True)
    await dispatch("sell_resources","РАБОТА",True)
    await dispatch("флипинг","ФЛИПИНГ")
    await dispatch("refresh_flip","ФЛИПИНГ",True)
    print("WORK BUTTONS PASS")
    await dispatch("инвентарь", "пуст")
    await dispatch("fp:market", "МАРКЕТ", True)
    r.winter_mutate(2, ["fp", "list", i, 1500000])
    await dispatch("fp:find", "Название", True)
    await dispatch("#1", "1 500 000")
    await dispatch("fp:lot", "После покупки", True)
    await dispatch("fp:purchase", "Куплен", True)
    assert sql("SELECT uid FROM fp_chat_items") == [(1,)]
    r.winter_mutate(1, ["fp", "list", i, 1500000])
    await dispatch("нфт маркет")
    await dispatch("fp:market:mine", "Мои объявления", True)
    await dispatch("fp:lot", "Продавец", True)
    await dispatch("fp:change", "цену", True)
    await dispatch("1т", "Новая цена")
    assert sql("SELECT market_price FROM fp_chat_items") == [(10**12,)]
    await dispatch("баланс", "БАНК")
    await dispatch("админ", "АДМИН")
    await dispatch("mg:search", "Telegram ID", True)
    await dispatch("@two", "Пасс")
    await dispatch("mg:promote:2","Назначить",True)
    await dispatch("mg:cancelaccess","отменено",True)
    assert 2 not in bot.ADMIN_IDS
    await dispatch("mg:staff","Администраторы",True)
    await dispatch("mg:search","Telegram ID",True)
    await dispatch("@two","Пасс")
    await dispatch("mg:promote:2","Назначить",True)
    await dispatch("mg:access","назначен",True)
    import admin_access
    assert 2 in bot.ADMIN_IDS
    saved=[1]
    admin_access.restore(DB,saved,1)
    assert 2 in saved
    try:
        admin_access.manage(DB,saved,bot.is_flippy_owner,2,"demote","1")
        assert False
    except ValueError:pass
    await dispatch("mg:staff","Администраторы",True)
    await dispatch("mg:demote:2","Снять",True)
    await dispatch("mg:access","сняты",True)
    assert 2 not in bot.ADMIN_IDS
    admin_access.restore(DB,saved,1)
    assert saved==[1]
    def roles(action,data):
        return admin_access.manage(DB,bot.ADMIN_IDS,bot.is_flippy_owner,1,action,data)
    assert "нельзя" in roles("demote","1")[0]
    def fresh_token():
        return roles("promote","2")[1][0][0][1].split(":")[-1]
    ref,stale=fresh_token(),fresh_token()
    assert "назначен" in roles("access",ref)[0]
    assert "устарело" in roles("access",ref)[0]
    ref=roles("demote","2")[1][0][0][1].split(":")[-1]
    assert "сняты" in roles("access",ref)[0]
    assert "изменились" in roles("access",stale)[0]
    assert 2 not in bot.ADMIN_IDS
    print("OWNER ACCESS PASS")
    await dispatch("мины","FLIPE • МИНЫ")
    await dispatch("мины 100т 4","максимальная ставка")
    await dispatch("мины 50к 4","Мин · 4")
    token=sql("SELECT token FROM fp_mines WHERE uid=1")[0][0]
    await dispatch("мины","Мин · 4")
    await dispatch(f"mn:{token}:0:take","Зачислено",True)
    await dispatch("кейсы","КЕЙСЫ")
    await dispatch("fp:offer:phantom","СОСТАВ",True)
    await dispatch("аукцион","АУКЦИОНЫ")
    await dispatch("auc:new","Новый лот",True)
    await dispatch("auc:groups","коллекцию",True)
    await dispatch("auc:models:phantom","Фантом",True)
    await dispatch("auc:model:","старт",True)
    await dispatch("1т 100ккк 60","Старт")
    await dispatch("auc:publish","ЛОТ",True)
    await dispatch("auc:remove","Снять",True)
    await dispatch("auc:cancel","завершены",True)
    testlot=sql("INSERT INTO fp_auction_lots(seller,gift,start_price,step,ends) SELECT 2,gift,100,10,now()+interval '30 minutes' FROM fp_auction_lots ORDER BY id DESC LIMIT 1 RETURNING id")[0][0]
    before_bid=sql("SELECT balance FROM users WHERE user_id=1")
    await dispatch("аукцион","АУКЦИОНЫ")
    await dispatch(f"auc:view:{testlot}","ЛОТ",True)
    await dispatch("auc:custom:", "Введите полную",True)
    await dispatch("99","Минимум")
    await dispatch("0,125к","Ваша ставка")
    await dispatch("auc:view:", "ЛОТ",True)
    await dispatch("auc:ask:", "Ваша ставка",True)
    await dispatch("auc:view:", "ЛОТ",True)
    assert before_bid==sql("SELECT balance FROM users WHERE user_id=1")
    sql("DELETE FROM fp_auction_lots WHERE id=%s",(testlot,))
    await dispatch("админ")
    await dispatch("mg:search","Telegram ID",True)
    await dispatch("@two","Пасс")
    await dispatch("mg:tickets","Выберите кейс",True)
    await dispatch("mg:key:2:phantom", "Введите", True)
    await dispatch("2", "Подтвердить")
    await dispatch("mg:ok", "Выдано", True)
    assert sql("SELECT n FROM fp_chat_keys WHERE uid=2 AND tier='phantom'")==[(2,)]
    await dispatch("админ")
    await dispatch("mg:search", "Telegram ID", True)
    await dispatch("@two", "Пасс")
    await dispatch("mg:coins", "Введите", True)
    await dispatch("22", "Подтвердить")
    await dispatch("mg:ok", "Выдано", True)
    assert sql("SELECT coins FROM users WHERE user_id=2") == [(25,)]
    await dispatch("админ")
    await dispatch("mg:health", "Медленные", True)
    await dispatch("админ")
    await dispatch("mg:audit", "ВЫДАЧИ", True)
    await dispatch("админ")
    await dispatch("mg:features", "ФУНКЦИИ", True)
    await dispatch("админ")
    await dispatch("mg:search", "Telegram ID", True)
    await dispatch("2", "Пасс")
    await dispatch("настройки", "Меню")
    await dispatch("opt:short", "Меню", True)
    await dispatch("профил", "ПРОФИЛЬ")
    await dispatch("админ")
    await dispatch("mg:search", "Telegram ID", True)
    await dispatch("работа", "XP")
    await dispatch("вклад 1ккк 3", "до 1 млрд")
    await dispatch("вклад 900кк 3", "Вклад")
    await dispatch("eco:ok", "открыт", True)
    await dispatch("вклады", "Получено")
    await dispatch("команда", "КОМАНДА")
    await dispatch("лимит 2 bank 60", "мин.")
    assert bot.control.blocked(2, "bank")
    await dispatch("пасс")
    await dispatch("fp:tickets", "Открытия", True)
    await dispatch("настройки","Меню")
    await dispatch("opt:short","Меню",True)
    await dispatch("компания", "5 000 000")
    await dispatch("нычка", "улучшить")
    await dispatch("бонус", "Серия")
    await dispatch("рефералы", "1 000 000")
    await dispatch("+ник Муслим", "Муслим")
    await dispatch("ники 1", "Муслим")
    await dispatch("должность помощник ники предметы", "сохранена")
    await dispatch("роль 2 помощник", "помощник")
    with tg.transaction(DB) as c:
        assert (
            "ники"
            in bot.control.staff(c, 2, ["команда"], False, False, bot.operations)[0]
        )
        try:
            bot.control.staff(
                c, 2, ["лимит", "1", "work", "1"], False, False, bot.operations
            )
        except ValueError:
            pass
        else:
            raise AssertionError("unauthorized team role")
    await dispatch("инциденты", "Подозрительные")
    await dispatch("предметы 1", "Игрок 1")
    import re as regex
    for old_command in ("сим", "📱 SIM", "обмен @two 1 2", "обменять abcdefghijklmnop"):
        assert not regex.match(bot.control.ECON,old_command)
    assert 14 not in bot.control.buttons and "Компания" in bot.control.buttons[15]
    assert "opt:14" not in str(bot.control.config(1)) and "opt:15" in str(bot.control.config(1))
    assert "sim" not in bot.control.FEATURES
    assert not any(q["code"] in ("roll_sim","market_buy") for q in bot.BP_QUEST_POOL)
    for track,n in (("normal",3),("donate",2)):
        assert len(bot.bp_daily_quests(1,"2027-01-02",track))==n
    print("RETIRED SIM AND SETTINGS PASS")
    await dispatch("бан @TwO", "заблокирован")
    assert sql("SELECT banned FROM users WHERE user_id=2")==[(1,)]
    from types import SimpleNamespace
    async def granted(*args):
        return True
    async def denied(*args,**kwargs):
        return False
    old_button=SimpleNamespace(from_user=SimpleNamespace(id=2),answer=denied)
    web_request=SimpleNamespace(path="/api/get_data")
    assert not await bot.legacy_access(granted,old_button,{})
    token=bot.operation_context.set((2,"get_data"))
    assert (await bot.legacy_web_access(web_request,granted)).status==403
    assert not bot.winter_allowed(2)
    await dispatch("разбан @unknown_name", "не найден")
    await dispatch("разбан @TWO", "разбанен")
    assert await bot.legacy_access(granted,old_button,{})
    assert await bot.legacy_web_access(web_request,granted)
    assert bot.winter_allowed(2)
    bot.operation_context.reset(token)
    await dispatch("разбан 2", "не заблокирован")
    await dispatch("БАН 2", "заблокирован")
    await dispatch("админ")
    await dispatch("mg:search", "Telegram ID", True)
    await dispatch("2", "Заблокирован")
    card=replies[-1]
    await dispatch("mg:unlock:", "разбанен", True)
    replies.append(card)
    await dispatch("mg:unlock:", "уже использована", True)
    await dispatch("бан 2","заблокирован")
    await dispatch("админ")
    await dispatch("mg:search","Telegram ID",True)
    await dispatch("2","Заблокирован")
    sql("UPDATE users SET username='Two' WHERE user_id=2")
    await dispatch("mg:unlock:","устарела",True)
    assert not bot.winter_allowed(2)
    await dispatch("/unban 2","разбанен")
    assert sql("SELECT banned FROM users WHERE user_id=2")==[(0,)]
    await dispatch("/ban 2", "заблокирован")
    await dispatch("админ")
    await dispatch("mg:search", "Telegram ID", True)
    await dispatch("/unban 2", "разбанен")
    await dispatch("/ban@FlipeTestBot 2","заблокирован")
    await dispatch("/unban@FlipeTestBot @two","разбанен")
    assert sql("SELECT banned FROM users WHERE user_id=2")==[(0,)]
    await dispatch("разбан", "ответьте")
    reply = Message(message_id=71,chat=chat,date=int(time.time()),from_user=dict(id=2,is_bot=False,first_name="Two"))
    await dispatch("бан", "заблокирован", reply=reply)
    game_id = r.identity_number(2)
    await dispatch(f"  РАЗБАН  #{game_id} ", "разбанен")
    await dispatch("выдавать креатора @TWO", "назначен")
    await dispatch("забрать креатора 2", "лишён")
    await dispatch("история 2", "История")
    sql("UPDATE users SET username='Two' WHERE user_id=3")
    await dispatch("бан @two", "несколько")
    assert sql("SELECT sum(banned) FROM users")==[(0,)]
    sql("UPDATE users SET username='three' WHERE user_id=3")
    user['id']=2
    await dispatch("бан 1", "администраторам")
    user['id']=1
    await dispatch("/monitor", "МОНИТОРИНГ")
    await dispatch("/test_on cases","админам")
    await dispatch("/test_status","Режимы")
    await dispatch("/test_off cases","завершено")
    await dispatch("/transfer_block @two 60", "заблокированы")
    await dispatch("/transfer_blocks", "блокировки")
    await dispatch("/transfer_unblock @two", "снята")
    await dispatch("/tech_on", "ВКЛЮЧЕН")
    async def paused(text, uid, cid, expected=False):
        before = len(replies)
        mid = 9000 + before
        message = Message(message_id=mid, chat=dict(id=cid,type="supergroup" if cid<0 else "private"),
                          from_user=dict(id=uid,is_bot=False,first_name="QA"),text=text,date=int(time.time()))
        await dp.feed_update(b,Update(update_id=mid,message=message))
        assert len(replies)==before+int(expected), (text, len(replies)-before)
        if expected:
            assert "технические работы" in replies[-1].text
        return message

    assert bot.maintenance_active()
    for cid in (-55,2):
        for text in ("привет","я сегодня дома","баланс сил","профил","/unknown",None):
            await paused(text,2,cid)
        msg=await paused("я",2,cid,True)
        await paused("баланс",2,cid)
    await paused("я",3,-55)
    await paused("топ койн",3,-56,True)
    await paused("/start",3,3,True)
    await paused("🎒 Инвентарь",4,4,True)
    old_acks=len(acks)
    before=len(replies)
    await dp.feed_update(b,Update(update_id=9900,callback_query=CallbackQuery(
        id="maintenance",from_user=msg.from_user,message=msg,chat_instance="1",data="fp:daily")))
    assert len(acks)==old_acks+1 and len(replies)==before
    await dispatch("я", "ПРОФИЛЬ")
    await dispatch("/tech_off", "ВЫКЛЮЧЕН")
    assert not bot.maintenance_active()
    print("MAINTENANCE FILTER PASS")
    await dispatch("помочь админу", "ПОМОЩЬ")
    await dispatch("/admin_help", "ПОМОЩЬ")
    await dispatch("/nftme", "Выдать NFT себе")
    await dispatch("onft:t:pass","Флипи-пасс",True)
    await dispatch("onft:i:pass:wintercap","/nftpromo WINTER 10 wintercap",True)
    await dispatch("onft:yes:", "NFT выдан",True)
    await dispatch("/nftpromo OLD_CODE 2 wintercap","отключён")
    await dispatch("/nftpromo GIFT34 2 wintercap","Промокод создан")
    await dispatch("/nftpromo GIFT34 2 wintercap","уже существует")
    user["id"]=2
    await dispatch("/nftpromo BAD34 2 wintercap","только владелец")
    await dispatch("нфтпромо gift34","Подарок получен")
    await dispatch("/nftpromo GIFT34","уже использовали")
    assert sql("SELECT remaining FROM fp_codes WHERE code='GIFT34'")==[(1,)]
    r.plus(3,dict(op="redeem_code",code="GIFT34"))
    await dispatch("/nftpromo GIFT34","закончился")
    assert sql("SELECT serial,background FROM fp_chat_items WHERE slug='wintercap' ORDER BY serial")==[(n,"Радужный") for n in (1,2,3)]
    user["id"]=1
    print("SHARED NFT CODES PASS")
    await dispatch("инвентарь","ИНВЕНТАРЬ")
    await dispatch("fp:sell_all","Вы точно хотите",True)
    await dispatch("fp:sell_all_cancel","отменена",True)
    await dispatch("/sellnft","Вы точно хотите")
    await dispatch("fp:sell_all_cancel","отменена",True)
    await dispatch("fp:inv","ИНВЕНТАРЬ",True)
    await dispatch("fp:sell_all","Вы точно хотите",True)
    await dispatch("fp:sell_all_confirm:","Продано",True)
    print("BULK SALE BUTTON PASS")
    assert all(b.callback_data!="lim:menu" for row in bot.get_admin_keyboard(True,False).inline_keyboard for b in row)
    await dispatch("/admin","АДМИН")
    await dispatch("lim:menu","BLACK EDITION",True)
    await dispatch("lim:durovblackfigure","Фигурка",True)
    await dispatch("BLACK28 2","Создать?")
    await dispatch("lim:ok:", "Промокод создан",True)
    user["id"]=2
    await dispatch("Нфтпромо black28","Подарок получен")
    await dispatch("Нфтпромо black28","уже использовали")
    assert sql("SELECT remaining FROM fp_codes WHERE code='BLACK28'")==[(1,)]
    r.plus(3,dict(op="redeem_code",code="BLACK28"))
    await dispatch("Нфтпромо black28","закончился")
    user["id"]=1
    assert sql("SELECT serial,price,background FROM fp_chat_items WHERE slug='durovblackfigure' ORDER BY serial")==[(1,40*10**6,"Чёрный"),(2,40*10**6,"Чёрный")]
    print("LIMITED PROMO PASS")
    await dispatch("/team", "КОМАНДА")
    await dispatch("/myid","Flipe ID")
    user["id"]=2
    await dispatch("выдать айди @three 7777777","только владелец")
    user["id"]=1
    await dispatch("выдать айди @two 0007","Пример")
    await dispatch("выдать айди @unknown_name 7777777","не найден")
    await dispatch(f"выдать айди @three {r.identity_number(2)}","занят")
    before_id = r.identity_number(2)
    balance_before = sql("SELECT balance FROM users WHERE user_id=3")
    await dispatch("ВЫДАТЬ ID @THREE #7777777","Новый ID · 7777777")
    await dispatch("выдать айди @two 7777777","занят")
    await dispatch("выдать айди three 7777777","уже стоит")
    assert r.identity_number(2)==before_id
    assert r.winter_state(3)["profile"]["game_id"]==7777777
    assert profile.profile(DB,3,"QA")["gid"]==7777777
    assert sql("SELECT balance FROM users WHERE user_id=3")==balance_before
    assert sql("SELECT count(*) FROM game_admin_audit WHERE action='assign_flipe_id'")==[(1,)]
    next_id = sql("SELECT last_value+1 FROM fp_identity_game_id_seq")[0][0]
    await dispatch(f"выдать айди @three {next_id}","выдан")
    await dispatch("выдать айди @two 7777777","зарезервирован")
    assert r.identity_number(26)!=next_id
    await dispatch("выдать айди @three 7","Новый ID · 7")
    print("OWNER ID ASSIGNMENT PASS")
    await dispatch("/cancel","отменён")
    sql("INSERT INTO users(user_id,username,balance) VALUES(26,'qa26',10000)")
    await dispatch("/flippypass_grant 26", "выдан")
    await dispatch("/flippypass_status 26", "активен")
    await dispatch("/flippypass_history", "операции")
    await dispatch("/flippypass_grant 26", "уже активен")
    tid=bot.hub.user_message(2, "Проверка работы поддержки")["id"]
    await dispatch("/support_admin")
    await dispatch(f"/support_reply {tid} Проверено", "Ответ сохранён")
    await dispatch("/admin")
    await dispatch("admin_stats", "СТАТИСТИКА", True)
    await dispatch("admin_back","АДМИН-ПАНЕЛЬ",True)
    await dispatch("mg:search","Telegram ID",True)
    await dispatch("admin_back","АДМИН-ПАНЕЛЬ",True)
    await dispatch("admin_balance", "Введите", True)
    await dispatch("@QA26 1кк", "изменён")
    assert sql("SELECT balance FROM users WHERE user_id=26")==[(1010000,)]
    await dispatch("админ")
    await dispatch("admin_balance","Введите",True)
    cash_before=sql("SELECT balance FROM users WHERE user_id=1")[0][0]
    await dispatch("себе 1кккккк","100 трлн")
    await dispatch("себе 100т","изменён")
    assert sql("SELECT balance FROM users WHERE user_id=1")==[(cash_before+10**14,)]
    await dispatch("рул 7 3секст","недостаточно")
    await dispatch("админ")
    await dispatch("admin_balance","Введите",True)
    await dispatch("себе -100т","изменён")
    assert sql("SELECT balance FROM users WHERE user_id=1")==[(cash_before,)]
    await dispatch("админ")
    await dispatch("admin_broadcast", "Введите", True)
    await dispatch("разбан 26", "не заблокирован")
    assert sql("SELECT count(*) FROM users WHERE user_id=26 AND banned=0")==[(1,)]
    await dispatch("админ")
    await dispatch("admin_ban_menu","разбан",True)
    await dispatch("admin_back","АДМИН-ПАНЕЛЬ",True)
    await dispatch("/publish_news Тест | Тестовая новость для проверки")
    await dispatch("/poll Тестовый опрос? | Да | Нет")
    await dispatch("/poll_close 1")
    await dispatch("/daily_admin")
    await dispatch("промокод BONUS26 1ккк 100")
    await dispatch("промо BONUS27 1ккк 100")
    await dispatch("промокод для кр BONUS28 1ккк 10")
    await dispatch("обнулить @Three", "Сброшены")
    assert len(acks) == len(set(acks))
    print("DISPATCH PASS")


asyncio.run(run())


r.photo_file(123, "test", "tg_111")
r2 = flippy_chat.install(DB)
r2.winter_initialize()
assert r2.photo_file(123, "test") == "tg_111"
assert not r2.photo_file(456, "test")
with tg.transaction(DB) as c:
    k = tg.intent(c, 1, "gift", dict(item=i, target=2, target_name="two"))
assert r2.finish_gift(1, k, True)[1] is None  # listed
r2.winter_mutate(1, ["fp", "unlist", i])
with tg.transaction(DB) as c:
    k = tg.intent(c, 1, "gift", dict(item=i, target=2, target_name="two"))
assert r.finish_gift(3, k, True) == (None, None)
assert r2.finish_gift(1, k, True)[1]
assert r2.finish_gift(1, k, True) == (None, None)
assert not r.winter_mutate(1, ["fp", "sell", i])[0].startswith("Продано")
with tg.transaction(DB) as c:
    k = tg.intent(c, 1, "grant", [3, "pass", 1, ""])
    assert "владельцу" in tg_admin.award(c, 1, k, False)
    k = tg.intent(c, 1, "grant", [3, "pass", 1, ""])
    assert "Выдано" in tg_admin.award(c, 1, k, True)
assert sql("SELECT premium FROM fp_chat_players WHERE uid=3") == [(True,)]
initial = sql("SELECT balance FROM users WHERE user_id=2")
assert tg.reserve(DB, 2, "roll:2:500", 1000)
assert not tg.reserve(DB, 2, "roll:2:500", 1000)
unpublished = tg.drop_create(DB, 2, 2, 501, 4, 20)
sql("UPDATE tg_holds SET started=now()-interval '5 minutes'")
assert tg.recover(DB) == 2
assert tg.recover(DB) == 0
assert not tg.settle_roll(DB, 2, "roll:2:500", 2)
assert not sql("SELECT id FROM tg_drops WHERE id=%s", (unpublished,))
assert sql("SELECT balance FROM users WHERE user_id=2") == initial
assert tg.reserve(DB, 2, "roll:2:502", 50)
assert tg.settle_roll(DB, 2, "roll:2:502", 2) == initial[0][0] + 50
assert tg.settle_roll(DB, 2, "roll:2:502", 2) is None
print("REFUNDS PASS")
import season, district, control
from collections import Counter
from nft_art import preview_for

assert Counter(map(season.final, range(100))) == dict(watch=60, skull=30, pepe=10)
for k in season.PRIZES:
    assert preview_for("winter" + k).startswith(b"RIFF")
for items in season.CASES.values():
    assert len(items) == 10 and round(sum(i["weight"] for i in items), 5) == 100
    for item in items:
        assert preview_for(item["slug"]).startswith(b"RIFF")
from cosmetic_style import change_style
for xp in (9999,10000):
    sql(f"UPDATE fp_chat_players SET xp={xp} WHERE uid=1")
    with tg.transaction(DB) as c:
        for kind,value in (("title","champion"),("frame","frost")):
            result=change_style(c,1,kind,value)
            assert ("Сохранено" if xp==10000 else "Достигните") in result
style=r.winter_state(1)["profile"]["style"]
assert style["display_title"]=="Чемпион зимы" and style["frame"]=="frost"
print("LEVEL 100 COSMETICS PASS")
a = r.winter_mutate(1, ["fp", "takeall"])
assert len(a[3]) == 4
assert len(r.winter_state(1)["rewards"]) == 100
assert not r.winter_mutate(1, ["fp", "claim", "100", "1"])[3]
assert not r.winter_mutate(1, ["fp", "takeall"])[3]
assert sql("SELECT count(*) FROM fp_chat_claims WHERE uid=1") == [(200,)]
for k, n in (("cats", 15), ("peaches", 9), ("dogs", 9)):
    count=sql("SELECT n FROM fp_chat_keys WHERE uid=1 AND tier=%s", (k,))[0][0]
    assert n+4 <= count <= n+5
    n=count
    assert r.winter_mutate(1, ["fp", "redeem", k, n])[3]
    assert not r.winter_mutate(1, ["fp", "redeem", k, n])[3]
assert len(r.winter_state(1)["items"]) >= 7
sql("INSERT INTO fp_chat_players(uid,xp) VALUES(4,10000)")
sql("INSERT INTO users(user_id,balance,invested) VALUES(4,100000000000,10000000000)")
assert not r.winter_mutate(4, ["fp", "claim", "100", "1"])[3]
assert len(r.winter_mutate(4, ["fp", "takeall"])[3]) == 2
assert sql("SELECT count(*) FROM fp_chat_claims WHERE uid=4") == [(100,)]
print("SEASON PASS")
with tg.transaction(DB) as c:
    assert "Серия" in district.bonus(c, 4)
    assert "уже" in district.bonus(c, 4)
    district.career(c, 4, 1)
    c.execute("UPDATE users SET bottles=75 WHERE user_id=4")
    assert district.sell(c, 4, [75, 0, 0])[0] == 500000
    c.execute("SELECT bottles FROM users WHERE user_id=4")
    assert c.fetchone()[0] == 25
    c.execute(
        "INSERT INTO user_companies(user_id,level,last_claim) VALUES(4,1,extract(epoch FROM now())-3600)"
    )
    district.execute(c, 4, ["нанять", 0])
    district.execute(c, 4, ["нычка", 1])
    assert district.capacity(c, 4)[0] == 2
    c.execute("UPDATE savings SET due=now()")
    assert "907 200 000" in district.collect(c, 1)
    assert "Получено · 0" in district.collect(c, 1)
    c.execute("""INSERT INTO savings(uid,amount,due,payout)
                 SELECT 1,600000000,now(),601200000 FROM generate_series(1,2)""")
    for _ in range(2):
        assert "Получено · 601 200 000" in district.collect(c, 1)
    assert "Получено · 0" in district.collect(c, 1)
    c.execute(
        "INSERT INTO user_apartments(user_id,apartment_name,price) VALUES(4,'Test',10000000000) RETURNING id"
    )
    apt = c.fetchone()[0]
    for k in ["ремонт", "аренда"]:
        district.property_action(c, 4, k, apt)
    c.execute("UPDATE property_detail SET rent_until=now()")
    district.property_action(c, 4, "аренда", apt)
    district.property_action(c, 4, "выставить", apt, 10**10)
    c.execute("SELECT offer FROM property_detail WHERE id=%s", (apt,))
    offer = c.fetchone()[0]
    district.property_action(c, 1, "купить", apt, None, offer)
    try:
        district.execute(c,1,["swap",4,1,2])
    except ValueError as e:
        assert "устарело" in str(e)
    else:
        raise AssertionError("Retired offer accepted")
bot.accrue_companies()
assert (
    sql("SELECT earned_balance FROM user_companies WHERE user_id=4")[0][0] >= 105000
)
with tg.transaction(DB) as c:
    token = tg.intent(c, 1, "grant", [4, "balance", 500, ""])
    tg_admin.award(c, 1, token, True)
    c.execute("SELECT max(id) FROM staff_grants")
    grant = c.fetchone()[0]
with tg.transaction(DB) as c:
    assert "отменена" in control.revoke(c, grant, 1)
    _, buttons = control.staff(
        c, 1, ["техработы", "1", "1ккк"], True, True, bot.operations
    )
    control.staff(c, 1, buttons[0][0][1].split(":")[1:], True, True, bot.operations)
sql("UPDATE service_window SET ends=now()-interval '1 minute'")
before = sql("SELECT balance FROM users WHERE user_id=4")[0][0]
for _ in range(2):
    control.tick(DB, bot.operations, 1)
assert sql("SELECT balance FROM users WHERE user_id=4")[0][0] == before + 10**9
assert not bot.operations.refresh()["maintenance"]
with tg.transaction(DB) as c:
    i = tg.intent(c, 1, "grant", [4, "balance", 500, ""])
    tg_admin.award(c, 1, i, True)
    c.execute("SELECT max(id) FROM staff_grants")
    grant_id = c.fetchone()[0]
sql("UPDATE users SET balance=balance-1 WHERE user_id=4")
with tg.transaction(DB) as c:
    try:
        control.revoke(c, grant_id, 1)
    except ValueError:
        pass
    else:
        raise AssertionError("state changed")
    district.reward_ref(c, 4, 10**9)
    c.execute("SELECT refs FROM district WHERE uid=4")
    assert c.fetchone()[0] == 10**9
    c.execute("SELECT game_id FROM fp_identity WHERE uid=1")
    assert bot.pass_admin.resolve_player(c, "#" + str(c.fetchone()[0]))[0] == 1
print("DISTRICT AND ADMIN PASS")
# Exercise both Web App payment methods against a disposable account.
sql("INSERT INTO users(user_id,username,balance) VALUES(77,'cash_test',%s)",(sum(season.COSTS.values()),))
import case_catalog as paid_cc
for num,(tier,fee) in enumerate(season.COSTS.items()):
    paid=season.PAID_CASES[tier]
    assert all(i["slug"]==old["slug"] and i["price"]==(old["price"]*91//100 if tier=="dogs" else old["price"])
               for i,old in zip(paid,season.CASES[tier],strict=True))
    for x in (1,2,4):
        pool=paid_cc.boosted(paid,x)
        assert abs(sum(i["weight"] for i in pool)-100)<1e-8
        if tier in season.SERIES:
            assert pool[-1]["weight"]==0.05 and pool[-1]["price"]==16*fee
        if tier=="phantom":
            assert pool[-1]["weight"]==0.05 and pool[-1]["price"]==500*10**6
        share=sum(i["weight"] for i in pool if i["price"]>=fee)
        assert min(i["price"] for i in pool)>=1_000_000
        assert min(i["price"] for i in pool)<fee and 0<share<100
        assert len(set(i["price"] for i in pool)) == len(set(i["price"] for i in season.CASES[tier])) == 10
        assert not any(i["price"]==fee for i in pool)
        assert abs(share-14)<1e-8 if x==1 else 14<share<16
        assert sum(i["price"]*i["weight"] for i in pool)<86*fee
    view=r.winter_state(77)
    assert view["cash_costs"][tier]==fee and len(view["catalog"][tier])==10
    assert [i["price"] for i in view["catalog"][tier]]==[i["price"] for i in paid]
    args=["fp","open",tier,"cash",format(num,"x")*32]
    sql("UPDATE tg_once SET at=now()-interval '3 seconds' WHERE uid=77")
    won=r.winter_mutate(77,args)[2]
    assert won and won[0]==tier and r.winter_state(77)["profile"]["balance"]==view["profile"]["balance"]-fee
    sql("UPDATE tg_once SET at=now()-interval '3 seconds' WHERE uid=77")
    assert not r.winter_mutate(77,args)[2]
assert r.winter_state(77)["profile"]["balance"]==0
assert not r.winter_mutate(77,["fp","open","dogs","cash","b"*32])[2]
assert len(r.winter_state(77)["items"])==11
sql("INSERT INTO fp_chat_keys(uid,tier,n) VALUES(77,'cats',1)")
assert r.winter_mutate(77,["fp","redeem","cats","1"])[3]
assert r.winter_state(77)["profile"]["balance"]==0
assert len(r.winter_state(77)["items"])==12
print("BALANCE CASES AND TICKETS PASS")

import winter_plus as wp
from unittest.mock import patch
def play31(op, **opts):
    sql("UPDATE tg_once SET at=now()-interval '3 seconds' WHERE uid=77")
    return r.plus(77,dict(op=op,**opts))
def fail31(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("Invalid request accepted")
def batch31(t,n,**kw):
    return play31("batch",tier=t,count=n,nonce=secrets.token_hex(16),**kw)[1]
with tg.transaction(DB) as c:
    def ticket():
        return tg.intent(c,1,"grant",[77,"key",17,"phantom"])
    assert "владелец" in tg_admin.award(c,1,ticket(),False)
    ref=ticket()
    assert "Выдано" in tg_admin.award(c,1,ref,True)
    assert "использовано" in tg_admin.award(c,1,ref,True)
assert r.winter_state(77)["keys"]["phantom"]==17
assert r.winter_mutate(77,["fp","redeem","phantom","17"])[3]
assert not r.winter_mutate(77,["fp","redeem","phantom","17"])[3]
assert len(batch31("phantom",10,tickets=10,cost=0))==10
fail31(lambda:batch31("phantom",10,tickets=6,cost=120*10**6))
assert r.winter_state(77)["keys"]["phantom"]==6
assert r.winter_state(77)["profile"]["balance"]==0
sql("UPDATE users SET balance=120000000 WHERE user_id=77")
assert len(batch31("phantom",10,tickets=6,cost=120*10**6))==10
assert r.winter_state(77)["profile"]["balance"]==0
print("PHANTOM PASS")
sql("UPDATE users SET balance=%s WHERE user_id=77",(2*season.COSTS["cats"],))
sql("UPDATE fp_chat_players SET xp=10000 WHERE uid=77")
sql("UPDATE fp_chat_keys SET n=1 WHERE uid=77 AND tier='cats'")
fail31(lambda:batch31('cats',3,tickets=0,cost=1500000))
fail31(lambda:batch31('cats',5,tickets=1,cost=2000000))
assert r.winter_state(77)["keys"]["cats"]==1
mixed=r.winter_state(77)
assert mixed["workshop"]["paid_prices"]["cats"]==[i["price"] for i in season.PAID_CASES["cats"]]
assert mixed["catalog"]["cats"]==season.CASES["cats"]
prizes=batch31("cats",3,tickets=1,cost=2*season.COSTS["cats"])
assert len(prizes)==3
for idx,prize in enumerate(prizes):
    pool=(season.PAID_CASES if idx else season.CASES)["cats"]
    assert prize["price"]==next(i["price"] for i in pool if i["slug"]==prize["slug"])
assert r.winter_state(77)["profile"]["balance"]==0
fail31(lambda:batch31("dailyfree",2))
assert len(batch31("dailyfree",10))==10
fail31(lambda:batch31("dailyfree",1))
assert len(r.winter_state(77)["items"])==46
play31("bonus",kind="ice8")
fail31(lambda:play31("bonus",kind="ice8"))
assert r.winter_state(77)["profile"]["balance"]==100000
sql("INSERT INTO fp_chat_keys VALUES(77,'common',7)")
with patch.object(wp.cc,"boosted",side_effect=AssertionError("Telegram luck")):
    assert not r.winter_mutate(77,["fp","open","common"],"open:qa31")[2]
    with tg.transaction(DB) as c:
        ref=tg.intent(c,77,"casebuy",["phantom",season.COSTS["phantom"]])
    sql("UPDATE users SET balance=balance+30000000 WHERE user_id=77")
    assert r.winter_mutate(77,["fp","paid",ref])[2]
    assert not r.winter_mutate(77,["fp","paid",ref])[2]
nonce=secrets.token_hex(16)
fail31(lambda:play31("batch",tier="common",count=5,nonce=nonce))
assert "common" not in r.winter_state(77)["keys"]
assert set(r.winter_state(77)["catalog"])==set(season.COSTS)|{"dailyfree"}
sql("INSERT INTO fp_chat_keys VALUES(77,'iceking',1)")
with tg.transaction(DB) as c:
    for item in wp.cc.snapshot(c)[1]["common"]["items"][:5]:
        season.mint(c,77,item["slug"],item["name"],item["price"],"common","Зима")
items=r.winter_state(77)["items"][:5]
a,b=items[:2]
play31("protect",id=a["id"],locked=True)
assert r.winter_state(77)["items"][0]["locked"]
r.winter_mutate(77,["fp","sell",a["id"]])
r.winter_mutate(77,["fp","list",a["id"],500])
assert sql("SELECT sold,market_price FROM fp_chat_items WHERE id=%s",(a['id'],))==[(False,None)]
goal=max(season.CASES['cats'],key=lambda i:i['price'])
def roll31(items):
    return play31("upgrade",ids=[x["id"] for x in items],slug=goal["slug"],cost=goal["price"],stake=sum(x["price"] for x in items),nonce=secrets.token_hex(16))[1]
fail31(lambda:roll31([a,b]))
fail31(lambda:roll31([b,b]))
with patch.object(wp.secrets,"randbelow",return_value=9999):
    assert not roll31([b])['prize']
fail31(lambda:roll31([b]))
with patch.object(wp.secrets,"randbelow",return_value=0):
    assert roll31(items[2:])['prize']['slug']==goal['slug']
assert len(r.winter_state(77)['workshop']['history'])==2
# Random drops can fall on either side of the new cap. Exercise both deterministically.
sellable="uid=77 AND NOT sold AND NOT locked AND market_price IS NULL"
assert len(sql("UPDATE fp_chat_items SET price=600000000 WHERE "+sellable+" RETURNING id"))>=2
before=sql("SELECT balance FROM users WHERE user_id=77"),sql("SELECT id FROM fp_chat_items WHERE "+sellable+" ORDER BY id")
quote=r.winter_state(77)['bulk_sale']
assert "1 млрд" in r.winter_mutate(77,["fp","sell_all",quote["token"]])[0]
assert before==(sql("SELECT balance FROM users WHERE user_id=77"),sql("SELECT id FROM fp_chat_items WHERE "+sellable+" ORDER BY id"))
sql("UPDATE fp_chat_items SET price=2000000 WHERE "+sellable)
quote=r.winter_state(77)['bulk_sale']
r.winter_mutate(77,["fp","sell_all",quote["token"]])
assert [item["id"] for item in r.winter_state(77)['items']]==[a['id']]
play31('protect',id=a["id"],locked=False)
fail31(lambda:play31("lab"))
from nft_art import preview_for
admin=r.plus(1,dict(op="lab"))[1]
ownerlab=r.plus(1,dict(op="lab"),True)[1]
assert len(ownerlab["limited"])==10 and not admin["limited"]
assert not any(row[0]=="BLACK28" for row in admin["codes"])
assert any(row[0]=="BLACK28" for row in ownerlab["codes"])
for item in ownerlab["limited"]:
    assert preview_for(item["slug"]).startswith(b"RIFF")
    assert item["slug"] not in str(ownerlab["gifts"])
bad=dict(op="lab",task="limited",limit=1,slug="durovblackcap",code="TESTLIMIT")
fail31(lambda:r.plus(1,bad))
fail31(lambda:r.plus(1,dict(bad,task="code"),True))
fail31(lambda:r.plus(1,dict(bad,limit=0),True))
fail31(lambda:r.plus(1,dict(bad,code="BLACK28"),True))
receipt=r.plus(1,dict(op="lab",task="code",limit=2,slug=goal["slug"],code=" WINTER31 ",receipt=True))[1]
assert receipt["created"][0]=="WINTER31" and receipt["created"][2]==2
play31("redeem_code",code="winter31")
fail31(lambda:play31("redeem_code",code="WINTER31"))
assert sql("SELECT remaining FROM fp_codes WHERE code='WINTER31'")==[(1,)]
schedule=dict(op="lab",task="schedule",label="QA",days=20,starts=int(time.time())+5000)
fail31(lambda:r.plus(1,schedule))
r.plus(1,schedule,True)
r.plus(1,dict(op="lab",task="cancel",starts=schedule['starts']),True)
print("WORKSHOP BATCH PROTECTION UPGRADE BONUS ADMIN PASS")

async def workshop_api_tests():
    from types import SimpleNamespace
    original=bot.api_uid
    async def req31(uid, payload):
        async def body():return payload
        bot.api_uid=lambda request:uid
        return await bot.winter_api(SimpleNamespace(method="POST",json=body))
    try:
        bot.api_uid=lambda request:77
        for endpoint in (bot.api_music_state,bot.api_get_data,bot.api_get_inventory,bot.api_battles_list):
            reply=await endpoint(SimpleNamespace(query={}))
            assert reply.status==200, endpoint.__name__
        print("BACKGROUND READS PASS")
        assert (await req31(77,{"op":"lab"})).status==403
        assert (await req31(1,{"op":"lab"})).status==200
        request=dict(op="batch",tier="iceking",count=1,tickets=1,cost=0,nonce=secrets.token_hex(16))
        result=await req31(77,request)
        assert result.status==200,result.text
        assert len(json.loads(result.text)["winner"])==1
        assert (await req31(77,request)).status==400
        async def xp_claim(k):
            response=await req31(77,dict(op="quest",kind=k))
            assert response.status==200,response.text[:100]
            return json.loads(response.text)
        sql("UPDATE fp_chat_players SET xp=500,premium=false WHERE uid=77")
        sql("UPDATE fp_chat_events SET n=70 WHERE uid=77 AND kind='open'")
        assert (await xp_claim("premium_open"))["state"]["xp"]==500
        assert (await xp_claim("open"))["state"]["xp"]==620
        assert (await xp_claim("open"))["state"]["xp"]==620
        assert (await xp_claim("weekMaster"))["state"]["xp"]==770
        assert (await xp_claim("level_5"))["state"]["xp"]==920
        remaining=r.winter_state(77)["workshop"]["quest_xp"]
        assert remaining>=260
        assert (await xp_claim("all"))["state"]["xp"]==920+remaining
        assert (await xp_claim("all"))["state"]["xp"]==920+remaining
        assert r.winter_state(77)["workshop"]["quest_xp"]==0
        sql("UPDATE fp_chat_players SET xp=10000 WHERE uid=77")
        for payload in [dict(op="quest",kind="all"),dict(op="sell_all",token="f"*32)]:
            with patch.object(r,"winter_state",side_effect=AssertionError("Receipt must not wait for profile")):
                response=await req31(77,dict(payload,receipt=True))
                assert json.loads(response.text)["receipt"]
        print("WEB XP PASS")
        current=r.winter_state(77)['profile']['game_id']
        sql("UPDATE users SET balance=555000000 WHERE user_id=77")
        for tier,n in (('rare',7),('epic',6),('legendary',5)):
            request=dict(op="roll_id",tier=tier,expected=str(current))
            result=await req31(77,request)
            current=json.loads(result.text)['state']['profile']['game_id']
            assert len(str(current))==n
            retry=json.loads((await req31(77,request)).text)
            assert retry['state']['profile']['game_id']==current
            assert retry['state']['profile']['balance']==json.loads(result.text)['state']['profile']['balance']
        assert r.winter_state(77)['profile']['balance']==0
    finally:
        bot.api_uid=original
asyncio.run(workshop_api_tests())
print('WORKSHOP API AND ID PASS')
with tg.transaction(DB) as c:
    wp.lab(c,1,schedule,True)
    c.execute("UPDATE fp_next SET starts=extract(epoch FROM now())::bigint-1")
    c.execute("SELECT count(*) FROM fp_chat_items")
    before_items=c.fetchone()[0]
    wp.tick(c)
    c.execute("SELECT count(*) FROM fp_chat_items")
    assert c.fetchone()[0]==before_items
    c.execute("SELECT count(*) FROM fp_past")
    assert c.fetchone()[0]==1
    c.execute("SELECT sum(xp) FROM fp_chat_players")
    assert c.fetchone()[0]==0
    c.execute("SELECT count(*) FROM fp_next")
    assert c.fetchone()[0]==0
print("SCHEDULED SEASON PASS")

import mines
from math import comb
for n in range(3,25):
    for k in range(1,26-n):
        factor=mines.factor(n,k)
        assert factor>mines.factor(n,k-1)
        assert factor*comb(25-n,k)<=95*comb(25,k)<(factor+1)*comb(25-n,k)
        assert mines.limit(n)*factor//100<=tg.MAX_BALANCE
sql("UPDATE users SET balance=1000,banned=0 WHERE user_id=3")
def wallet3():
    return sql("SELECT balance FROM users WHERE user_id=3")[0][0]
def start3(key,n=3,amount="100"):
    return mines.play(DB,3,request=key,args=(amount,str(n)))
for n in [0,2,25,100]:
    assert start3("bad",n)[1] is None
assert all(start3("bad",amount=a)[1] is None for a in ("0","-1","1001","1e10"))
assert wallet3()==1000
start3("first")
token,hazards=sql("SELECT token,hazards FROM fp_mines WHERE uid=3")[0]
assert hazards.bit_count()==3
safe=[str(i) for i in range(25) if not hazards&(1<<i)]
def click3(rev,key):
    return mines.play(DB,3,move=(token,str(rev),key))
start3("second")
assert wallet3()==900
assert not mines.play(DB,2,move=(token,"0","take"))[1]
click3(0,safe[0])
click3(0,safe[1])
click3(0,"take")
assert wallet3()==900
assert sql("SELECT opened FROM fp_mines WHERE uid=3")==[(1<<int(safe[0]),)]
click3(1,"take")
expected=900+mines.factor(3,1)
assert wallet3()==expected
assert not click3(1,"take")[1] and not start3("first")[1]
assert wallet3()==expected
start3("loss")
token,hazards=sql("SELECT token,hazards FROM fp_mines WHERE uid=3")[0]
assert "💥" in click3(0,str(hazards.bit_length()-1))[0]
assert wallet3()==expected-100
start3("final",24)
token,hazards=sql("SELECT token,hazards FROM fp_mines WHERE uid=3")[0]
pos=next(i for i in range(25) if not hazards&(1<<i))
assert "Зачислено" in click3(0,str(pos))[0]
assert wallet3()==expected-200+2375
assert not sql("SELECT uid FROM fp_mines WHERE uid=3")
print("MINES PASS")

import auctions as au
owner=lambda u:u==1
def lot31(g):
    with tg.transaction(DB) as c:
        k=tg.intent(c,1,"auction",[g,1000000,100000,1])
        return au.publish(c,1,k,owner)
def trybid(u,l,p):
    with tg.transaction(DB) as c:au.bid(c,u,l,p)
def close31(l):
    sql("UPDATE fp_auction_lots SET ends=now() WHERE id=%s",(l,))
    au.settle(DB)
    au.settle(DB)
sql("UPDATE users SET balance=10000000,banned=0 WHERE user_id in (1,2,3)")
fail31(lambda:au.screen(DB,2,owner,"new"))
with tg.transaction(DB) as c:
    gift=au.groups(c)["exclusive"]["items"][0]
    old=au.groups(c)["common"]["items"][0]
    old=season.mint(c,1,old["slug"],old["name"],old["price"],"common","Зима")
lot=lot31(gift)
fail31(lambda:trybid(1,lot,1000000))
trybid(2,lot,1000000)
fail31(lambda:trybid(2,lot,1000000))
fail31(lambda:trybid(3,lot,1000000))
fail31(lambda:au.screen(DB,1,owner,"cancel",lot))
trybid(3,lot,1100000)
async def test_announcements():
    from types import SimpleNamespace
    class Recorder:
        def __init__(self):self.sent=[]
        async def send_photo(self,uid,photo,caption,reply_markup,**kw):
            self.sent.append((uid,caption,reply_markup))
            return SimpleNamespace(photo=[SimpleNamespace(file_id="mocked")])
        async def send_message(self,uid,text,reply_markup,**kw):
            self.sent.append((uid,text,reply_markup))
    async def run(f,*args):return f(*args)
    recipients={uid for uid, in sql("SELECT user_id FROM users WHERE user_id>0 AND user_id<>1 AND coalesce(banned,0)=0")}
    assert recipients=={uid for uid, in sql("SELECT uid FROM fp_auction_notices WHERE lot=%s",(lot,))}
    fake=Recorder()
    cache={}
    await au.announce_batch(DB,run,fake,r.case_art,cache)
    assert cache[lot]=="mocked"
    assert {uid for uid,_,_ in fake.sent}==recipients
    for uid,text,markup in fake.sent:
        assert gift["name"] in text and "Минимальная ставка · 1 200 000 ¢" in text and "UTC+6" in text
        assert markup.inline_keyboard[0][0].callback_data==f"auc:view:{lot}"
    assert not au.reserve_announcements(DB)
    assert len(fake.sent)==len(recipients)
    print("AUCTION ANNOUNCEMENTS PASS")
asyncio.run(test_announcements())
assert sql("SELECT balance FROM users WHERE user_id=2")==[(10000000,)]
close31(lot)
assert sql("SELECT balance FROM users WHERE user_id=3")==[(8900000,)]
assert sql("SELECT count(*) FROM fp_chat_items WHERE uid=3 AND slug=%s",(gift["slug"],))==[(1,)]
lot=lot31(old)
fail31(lambda:lot31(old))
r.winter_mutate(1,["fp","sell",old["id"]])
close31(lot)
lot=lot31(old)
trybid(2,lot,1000000)
close31(lot)
assert sql("SELECT uid,serial,background FROM fp_chat_items WHERE id=%s AND NOT sold",(old["id"],))==[(2,old["serial"],"Зима")]
assert sql("SELECT balance FROM users WHERE user_id=1")==[(11000000,)]
assert not sql("SELECT uid FROM fp_auction_notices")
lot=lot31(gift)
au.screen(DB,1,owner,"cancel",lot)
assert not au.reserve_announcements(DB)
lot=lot31(gift)
sql("UPDATE users SET balance=10000000 WHERE user_id IN(2,3)")
fail31(lambda:au.screen(DB,1,owner,"custom",lot))
assert au.screen(DB,2,owner,"custom",lot,"990000")[1] is None
assert au.screen(DB,2,owner,"custom",lot,"10010000")[1] is None
text,buttons=au.screen(DB,2,owner,"custom",lot,"1250000")
assert buttons[0][0][1]==f"auc:bid:{lot}:1250000"
assert "¢ 1 250 000" in text
assert au.screen(DB,2,owner,"custom",lot,"abc")[1] is None
assert sql("SELECT balance FROM users WHERE user_id=2")==[(10000000,)]
trybid(2,lot,1250000)
fail31(lambda:trybid(2,lot,2000000))
assert "Минимум" in au.screen(DB,3,owner,"custom",lot,"1340000")[0]
trybid(3,lot,2780000)
fail31(lambda:trybid(2,lot,2750000))
assert sql("SELECT balance FROM users WHERE user_id IN(2,3) ORDER BY user_id")==[(10000000,),(7220000,)]
trybid(2,lot,2880000)
assert sql("SELECT balance FROM users WHERE user_id=3")==[(10000000,)]
close31(lot)
fail31(lambda:trybid(3,lot,4000000))
print("CUSTOM BID PASS")
print("AUCTIONS PASS")
sql("UPDATE users SET balance=1000000000000000123,bank_balance=0 WHERE user_id=2")
sql("UPDATE users SET balance=0 WHERE user_id=3")
assert json.loads(bot._api_get_data(2).text)["balance_exact"]=="1000000000000000123"
assert r.winter_state(2)["profile"]["balance_exact"]=="1000000000000000123"
huge=bot.parse_sum("1кккккк")
assert huge==10**18
text,buttons=tg.transfer(DB,2,"large",3,huge)
assert "1 000 000 000 000 000 000" in text
key=buttons.inline_keyboard[0][0].callback_data.split(":")[-1]
tg.transfer(DB,2,"large_ok",token=key)
assert sql("SELECT balance FROM users WHERE user_id=2")==[(123,)]
assert sql("SELECT balance FROM users WHERE user_id=3")==[(huge,)]
print("LARGE TRANSFER PASS")
# Keep large player balances and transfers, but bound new game credits.
cap=tg.MAX_CASINO_PAYOUT
grant_cap=tg_admin.MAX_GRANT
assert tg.MAX_PAYOUT==10**9
assert cap==grant_cap==10**14
sql("UPDATE users SET balance=0 WHERE user_id=3")
with tg.transaction(DB) as c:
    key=tg.intent(c,3,"grant",[3,"balance",grant_cap+1,""])
    assert "Выдано" not in tg_admin.award(c,3,key,True)
    key=tg.intent(c,3,"grant",[3,"balance",grant_cap,""])
    assert "Выдано" in tg_admin.award(c,3,key,False)
    assert "использовано" in tg_admin.award(c,3,key,False)
    c.execute("UPDATE users SET balance=%s WHERE user_id=3",(tg.MAX_BALANCE,))
    key=tg.intent(c,3,"grant",[3,"balance",1,""])
    assert "лимит" in tg_admin.award(c,3,key,False)
assert wallet3()==tg.MAX_BALANCE
assert "Максимальная ставка" in tg.instant_game(DB,3,"large36","all",36,None)
assert "максимальная ставка" in mines.play(DB,3,request="unsafe",args=("1квин","3"))[0]
assert wallet3()==tg.MAX_BALANCE
sql("UPDATE users SET balance=1000000000000000000 WHERE user_id=3")
for mult in (2,3,36):
    assert tg.wager_error(huge,cap//mult,mult) is None
    assert tg.wager_error(huge,cap//mult+1,mult)
for n in range(3,25):
    assert mines.limit(n)*mines.factor(n,25-n)//100<=cap
assert tg.reserve_roll(DB,3,"roll:3:big",huge,3)
assert wallet3()==huge
def win(n):return n*2,True
assert tg.instant_game(DB,3,"large2",cap//2,2,win)[2]==huge+cap//2
assert "обработана" in tg.instant_game(DB,3,"large2",cap//2,2,win)
assert tg.reserve_roll(DB,3,"roll:3:larger",100,3) is None
assert tg.settle_roll(DB,3,"roll:3:larger",3)==huge+cap//2+200
assert tg.reserve_roll(DB,3,"roll:3:race",cap//2,2) is None
sql("UPDATE users SET balance=%s WHERE user_id=3",(tg.MAX_BALANCE,))
assert tg.settle_roll(DB,3,"roll:3:race",2) is None
assert sql("SELECT amount FROM tg_holds WHERE uid=3 AND ref='credit:roll:3:race'")==[(cap,)]
sql("UPDATE users SET balance=0 WHERE user_id=3")
sql("UPDATE tg_holds SET started=now()-interval '4 minutes'")
tg.recover(DB)
assert wallet3()==cap
sx=bot.parse_sum("1ккккккк")
assert sx==10**21
stake=3*sx+123
sql("UPDATE users SET balance=%s WHERE user_id=3",(stake*2,))
assert "Максимальная ставка" in tg.instant_game(DB,3,"sx36","all",36,None)
assert "максимальная ставка" in mines.play(DB,3,request="sxmines",args=("3секст","3"))[0]
assert wallet3()==2*stake
text,buttons=tg.transfer(DB,3,"sx-transfer",2,stake)
key=buttons.inline_keyboard[0][0].callback_data.split(":")[-1]
tg.transfer(DB,3,"sx-ok",token=key)
assert wallet3()==stake
assert r.winter_state(3)["profile"]["balance_exact"]==str(stake)
print("SEXTILLION PASS")
print("LARGE GRANTS AND WAGERS PASS")

import progress_reset
import economy_migration
sql("UPDATE users SET is_creator=1,banned=1,custom_name='Test' WHERE user_id=2")
sql("CREATE TABLE unrelated(user_id bigint)")
sql("INSERT INTO unrelated VALUES (5)")
sql("INSERT INTO game_metric_samples VALUES(123,1,1,1,5,1400,20)")
people = sql("SELECT user_id,username,custom_name,banned,is_creator FROM users ORDER BY user_id")
stats = bot.admin_economy()["players"]
assert len(people) == stats
assert sql("SELECT count(*) FROM fp_chat_items")[0][0]
def verify_reset():
    assert bot.admin_economy()["players"] == stats
    assert sql("SELECT user_id,username,custom_name,banned,is_creator FROM users ORDER BY user_id")==people
    assert sql("SELECT * FROM unrelated")==[(5,)]
    assert sql("SELECT players FROM game_metric_samples WHERE bucket=123")==[(5,)]
    assert sql("SELECT count(*) FROM users WHERE balance=0 AND coins=0")==[(stats,)]
    for t in progress_reset.CLEAR:
        if sql("SELECT to_regclass(%s)",(t,))[0][0]:
            assert not sql("SELECT 1 FROM "+t+" LIMIT 1"),t
# Verify recovery after a committed reset in this isolated, in-memory database.
with tg.transaction(DB) as c:
    count, snapshot, tables=economy_migration.migrate(c, 1)
verify_reset()
with tg.transaction(DB) as c:
    for t in tables:
        if t=="users":
            c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='users'",(snapshot,))
            columns={r[0] for r in c.fetchall()}
            names=','.join(f'{k}=b.{k}' for k in progress_reset.DEFAULTS if k in columns)
            c.execute(f"UPDATE users u SET {names} FROM {snapshot}.users b WHERE b.user_id=u.user_id")
        else:
            c.execute('DELETE FROM '+t)
    for t in reversed(tables):
        if t!='users':
            c.execute(f'INSERT INTO {t} SELECT * FROM {snapshot}.{t}')
        c.execute(f'SELECT EXISTS((TABLE {t} EXCEPT ALL TABLE {snapshot}.{t}) UNION ALL (TABLE {snapshot}.{t} EXCEPT ALL TABLE {t}))')
        assert not c.fetchone()[0], t
print("RESTORE PASS",len(tables))
# Verify forced rollback including the snapshot schema.
try:
    with tg.transaction(DB) as c:
        _, failed_copy, _=economy_migration.migrate(c, 1)
        raise RuntimeError("rollback test")
except RuntimeError as exc:
    assert str(exc)=="rollback test"
assert sql("SELECT to_regnamespace(%s)",(failed_copy,))==[(None,)]
assert sql("SELECT 1 FROM fp_chat_items LIMIT 1")
with tg.transaction(DB) as c:
    assert economy_migration.migrate(c, 1)[0]==stats
verify_reset()
progress_reset.require_millions(DB)
try:
    with tg.transaction(DB) as c:
        economy_migration.migrate(c, 1)
except RuntimeError as e:
    assert 'already applied' in str(e)
else:
    raise AssertionError('Conversion ran twice')
post_prices=sql("SELECT id,uid,price FROM fp_chat_items ORDER BY id")
assert bot.run_owner_reset(1)[0]==stats
assert sql("SELECT id,uid,price FROM fp_chat_items ORDER BY id")==post_prices
verify_reset()
print("RESET PASS", stats, bot.admin_economy()["players"])

p.stdin.close()
assert p.wait(timeout=40)==0
print("RESTART AND ROLES PASS")

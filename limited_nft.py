"""Owner-issued promo rewards. Keep separate from the case and upgrade catalogs."""
import logging
import re
import secrets
import time

MODELS = {
    "durovblackcap": ("Кепка Дурова", 35),
    "durovblackbag": ("Сумка Дурова · Reptile Noir", 34),
    "durovblackglasses": ("Очки Дурова", 32),
    "durovblacksocks": ("Носки · Black Panther", 20),
    "durovblackboots": ("Кроссовки Дурова", 27),
    "durovblackshirt": ("Кофта Дурова", 28),
    "durovblackcase": ("Чёрный чемодан", 30),
    "durovblackbow": ("Бантик · Classic", 22),
    "durovblackwatch": ("Часы · Outer Space", 37),
    "durovblackfigure": ("Фигурка Дурова", 40),
}


def catalog():
    return [dict(slug=k,name="Black Edition · "+name,price=trillions*10**12,
                 tier="secret",limited=True) for k,(name,trillions) in MODELS.items()]


def install(dp,owner,run,issue):
    from aiogram import F
    from aiogram.fsm.state import State, StatesGroup
    from aiogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup
    from aiogram.exceptions import TelegramAPIError

    class Draft(StatesGroup):
        details=State()
        confirm=State()

    def keyboard(rows):
        return InlineKeyboardMarkup(inline_keyboard=[
            [Button(text=title,callback_data=key)] for title,key in rows])

    back=[("‹ К моделям","lim:menu"),("‹ Админ-панель","admin_back")]

    async def show(m,text,rows):
        markup=keyboard(rows)
        try:
            return await m.edit_text(text,reply_markup=markup,parse_mode=None)
        except TelegramAPIError as exc:
            if "message is not modified" not in str(exc).lower():
                return await m.answer(text,reply_markup=markup,parse_mode=None)

    @dp.callback_query(F.data.startswith("lim:"))
    async def choose(q,state):
        uid=q.from_user.id
        if not owner(uid) or not q.message or q.message.chat.type!="private":
            return await q.answer("Только для владельца",show_alert=True)
        await q.answer()
        key=q.data[4:]
        if key=="menu":
            await state.clear()
            rows=[(f"{name} · {price} трлн","lim:"+slug) for slug,(name,price) in MODELS.items()]
            return await show(q.message,"🖤 BLACK EDITION • 10 NFT\nВыберите модель для промокода. Каждый получатель получит свой номер.",rows+back[1:])
        if key in MODELS:
            await state.clear()
            await state.set_state(Draft.details)
            await state.set_data(dict(slug=key,expires=time.time()+600))
            name,price=MODELS[key]
            return await show(q.message,f"🖤 {name} · {price} трлн\n\nНапишите код и число игроков одним сообщением. Например, BLACK28 10\nКод — 4–32 латинские буквы, цифры, _ или -. От 1 до 1000 игроков.",back)
        d=await state.get_data()
        if (await state.get_state()!=Draft.confirm.state or key!="ok:"+d.get("nonce","")
            or time.time()>d.get("expires",0)):
            return await q.message.answer("Подтверждение устарело.",reply_markup=keyboard(back))
        await state.clear()
        try:
            await run(issue,uid,dict(op="lab",task="limited",code=d["code"],limit=d["limit"],slug=d["slug"]))
        except (ValueError,PermissionError) as exc:
            return await show(q.message,str(exc),back)
        except Exception:
            logging.exception("Limited promo creation failed")
            return await show(q.message,"Не удалось проверить результат. Проверьте коды в лаборатории.",back)
        await show(q.message,f"✅ Промокод создан\n{MODELS[d['slug']][0]} · {d['limit']} игроков\n\nНфтпромо {d['code']}",back)

    @dp.message(Draft.details,F.chat.type=="private",F.text)
    async def details(m,state):
        if not owner(m.from_user.id):
            return await state.clear()
        d=await state.get_data()
        if time.time()>d.get("expires",0):
            await state.clear()
            return await m.answer("Время ввода истекло.",reply_markup=keyboard(back))
        match=re.fullmatch(r"([a-zA-Z0-9_-]{4,32})\s+([1-9][0-9]{0,3})",m.text.strip())
        if not match or int(match[2])>1000:
            return await m.answer("Пример — BLACK28 10. Лимит от 1 до 1000.",reply_markup=keyboard(back))
        code,limit,nonce=match[1].upper(),int(match[2]),secrets.token_hex(8)
        await state.update_data(code=code,limit=limit,nonce=nonce)
        await state.set_state(Draft.confirm)
        name,price=MODELS[d["slug"]]
        await m.answer(f"🖤 {name} · {price} трлн\nКод · {code}\nПолучателей · {limit}\nОдин NFT на игрока. Создать?",parse_mode=None,
                       reply_markup=keyboard([("✅ Создать","lim:ok:"+nonce)]+back))

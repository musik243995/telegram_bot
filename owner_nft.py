"""Private self-grants of existing virtual collectibles for the configured owner only."""
import logging
import re
import secrets
import time
from dataclasses import dataclass
from html import escape
import case_catalog as cc
import daily_case as dc
import season


@dataclass(frozen=True)
class Selection:
    tier: str
    slug: str
    name: str
    price: int


def require_owner(actor, is_owner):
    if type(actor) is not int or not is_owner(actor):
        raise PermissionError("Команда доступна только владельцу бота.")


def selections(cases):
    """All presently configured models, including temporary case definitions."""
    return [Selection(tier,i["slug"],i["name"],int(i["price"]))
            for tier,case in cases.items() for i in case["items"]]


def find_choice(cases, query):
    q=query.strip().casefold()
    if not q:return None
    matches=[i for i in selections(cases) if q in
             (i.slug.casefold(),i.name.casefold(),re.split(" • | · ",i.name)[-1].casefold())]
    return matches[0] if len(matches)==1 else None


def mint_self(c, actor, is_owner, choice, nonce):
    """Use only the authenticated owner ID; audit, serial and item share one transaction."""
    require_owner(actor,is_owner)
    if not isinstance(choice,Selection) or not isinstance(nonce,str) or not re.fullmatch(r"[0-9a-f]{24}",nonce):
        raise ValueError("Подтверждение устарело.")
    # A locked user row serializes issuance for the same owner, including retry
    # of the exact confirmation token. No keys, quest events, or wallet writes.
    c.execute("SELECT COALESCE(banned,0) FROM users WHERE user_id=%s FOR UPDATE",(actor,))
    user=c.fetchone()
    if not user or user[0]:
        raise ValueError("Аккаунт недоступен. Сначала откройте /start.")
    prefix=f"token={nonce};"
    c.execute("SELECT 1 FROM game_admin_audit WHERE actor=%s AND action='owner_nft_grant' AND detail LIKE %s LIMIT 1",(actor,prefix+"%"))
    if c.fetchone():
        raise ValueError("Эта выдача уже выполнена. Проверьте инвентарь.")
    cases=season.gift_catalog(cc.snapshot(c)[1])
    case=cases.get(choice.tier)
    item=next((i for i in case["items"] if i["slug"]==choice.slug),None) if case else None
    if not item or Selection(choice.tier,item["slug"],item["name"],int(item["price"]))!=choice:
        raise ValueError("Каталог изменился. Выберите NFT заново.")
    gift=season.gift_template(choice.tier,item)
    serial=season.next_serial(c,choice.slug)
    background="Радужный" if gift["rainbow"] else dc.choose_background()
    background=season.model_background(choice.slug,background)
    price=choice.price if choice.tier in (*season.CASES,"pass") else dc.mint_price(item,choice.tier,serial,background)
    c.execute("INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id",(actor,item["slug"],item["name"],serial,price,gift["tier"],background))
    item_id=c.fetchone()[0]
    c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",
              (actor,"owner_nft_grant",f"{prefix} ID {actor}; {item['slug']} #{serial}; NFT ID {item_id}; {price} ¢"))
    return dict(id=item_id,slug=item["slug"],name=item["name"],serial=serial,price=price,background=background,tier=gift["tier"])


class OwnerNFTService:
    def __init__(self, get_db, init_cases, init_audit, is_owner):
        self.get_db=get_db
        self.init_cases=init_cases
        self.init_audit=init_audit
        self.is_owner=is_owner

    def catalog(self, uid):
        require_owner(uid,self.is_owner)
        self.init_cases()
        with self.get_db() as conn:
            return season.gift_catalog(cc.snapshot(conn.cursor())[1])

    def grant(self, uid, choice, nonce):
        require_owner(uid,self.is_owner)
        self.init_cases()
        self.init_audit()
        with self.get_db() as conn:
            try:
                item=mint_self(conn.cursor(),uid,self.is_owner,choice,nonce)
                conn.commit()
                return item
            except Exception:
                conn.rollback()
                raise


class Confirmation:
    """One active selection per owner; expires after five minutes and is single-use."""
    def __init__(self, now=time.monotonic):
        self.now=now
        self.pending={}

    def clear(self, uid):
        self.pending.pop(uid,None)

    def open(self, uid, choice):
        nonce=secrets.token_hex(12)
        self.pending[uid]=(nonce,choice,self.now()+300)
        return nonce

    def take(self, uid, nonce):
        row=self.pending.get(uid)
        if not row or row[0]!=nonce:return None
        self.clear(uid)
        return row[1] if self.now()<=row[2] else None


def install_owner_nft(dp, service, run_db, plus=None):
    """Register on the dispatcher before stateful child routers consume commands."""
    from aiogram import F
    from aiogram.filters import Command
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    from aiogram.exceptions import TelegramAPIError

    confirms=Confirmation()

    def kb(rows):
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label,callback_data=data)
                                                        for label,data in row] for row in rows])

    async def render(m,text,rows,edit=False):
        markup=kb(rows)
        if edit:
            try:
                await m.edit_text(text,reply_markup=markup,parse_mode="HTML")
                return
            except TelegramAPIError as exc:
                if "message is not modified" in str(exc).lower():return
        await m.answer(text,reply_markup=markup,parse_mode="HTML")

    async def menu(m,uid,cases,edit=False):
        confirms.clear(uid)
        rows=[[(case["label"],"onft:t:"+tier)] for tier,case in cases.items() if case["items"]]
        rows.append([("← Админ-панель","admin_back")])
        await render(m,"🎁 <b>Выдать NFT себе</b>\nВыберите кейс или коллекцию. Предмет попадёт только в ваш инвентарь.",rows,edit)

    async def category(m,uid,cases,tier,page=0):
        confirms.clear(uid)
        case=cases.get(tier)
        if not case:return await menu(m,uid,cases,True)
        start=page*20
        rows=[[(i["name"],"onft:i:"+tier+":"+i["slug"])] for i in case["items"][start:start+20]]
        nav=[]
        if page:nav.append(("←",f"onft:t:{tier}:{page-1}"))
        if start+20<len(case["items"]):nav.append(("→",f"onft:t:{tier}:{page+1}"))
        if nav:rows.append(nav)
        rows.append([("← Выбрать кейс","onft:menu")])
        await render(m,f"🎁 <b>{escape(case['label'])}</b>\nВыберите NFT для выдачи себе.",rows,True)

    async def confirm(m,uid,choice,edit=False):
        nonce=confirms.open(uid,choice)
        price=f"{choice.price:,}".replace(","," ")
        bg=season.model_background(choice.slug,"Радужный" if choice.tier=="pass" and choice.slug not in ("winterring","wintercup") else "случайный")
        await render(m,f"Вы точно хотите получить этот NFT?\n\n💎 <b>{escape(choice.name)}</b>\nБазовая цена: {price} ¢"+
                     f"\nФон · {bg} · Новый серийный номер\n\nПример создания промокода на 10 игроков\n<code>/nftpromo WINTER 10 {escape(choice.slug)}</code>",
                     [[("✅ Получить NFT","onft:yes:"+nonce)],[("❌ Отмена","onft:menu")]],edit)

    @dp.message(Command("nftpromo"),F.chat.type=="private")
    @dp.message(F.text.regexp(r"(?i)^(?:нфт\s*промо|промо\s+нфт)(?:\s|$)"),F.chat.type=="private")
    async def promo(message):
        uid=message.from_user.id
        args=re.sub(r"(?i)^(?:нфт\s*промо|промо\s+нфт|/\S+)","",message.text).split(maxsplit=2)
        try:
            if len(args)==1:
                _,items=await run_db(plus,uid,dict(op="redeem_code",code=args[0]))
                item=items[0]
                await render(message,f"🎁 <b>Подарок получен</b>\n{escape(item['name'])} #{item['serial']}\nФон · {escape(item['background'])}",
                             [[("💎 Открыть NFT","fp:item:"+str(item["id"]))]])
                return
            if not service.is_owner(uid):
                raise ValueError("Создавать промокоды в боте может только владелец. Активация — /nftpromo КОД")
            if len(args)!=3 or not re.fullmatch("[0-9]{1,4}",args[1]) or not 1<=int(args[1])<=1000:
                raise ValueError("Пример — /nftpromo WINTER 10 winterpepe\nОт 1 до 1000 игроков. Выберите модель в /nftme.")
            code,limit,query=args
            choice=find_choice(await run_db(service.catalog,uid),query)
            if not choice:
                raise ValueError("Уточните модель. В /nftme выберите NFT и скопируйте пример команды.")
            await run_db(plus,uid,dict(op="lab",task="code",code=code,limit=int(limit),slug=choice.slug))
            await message.answer(f"✅ Промокод создан · {choice.name}\nИгроков · {int(limit)} · по одному NFT с новым номером\n/nftpromo {code.upper()}",parse_mode=None)
        except (ValueError,PermissionError) as exc:
            await message.answer(str(exc),parse_mode=None)
        except Exception:
            logging.exception("NFT promo failed")
            await message.answer("Не удалось проверить операцию. Проверьте инвентарь или список кодов.")

    @dp.message(Command("nftme"),F.chat.type=="private")
    async def nftme(message):
        uid=message.from_user.id if message.from_user else None
        if not service.is_owner(uid):
            await message.answer("Команда недоступна.")
            return
        confirms.clear(uid)
        try:
            cases=await run_db(service.catalog,uid)
            parts=(message.text or "").split(maxsplit=1)
            choice=find_choice(cases,parts[1]) if len(parts)==2 else None
            if choice:await confirm(message,uid,choice)
            else:await menu(message,uid,cases)
        except (ValueError,PermissionError) as exc:
            await message.answer(str(exc),parse_mode=None)
        except Exception:
            logging.exception("Owner NFT menu failed")
            await message.answer("Не удалось загрузить каталог. Попробуйте позже.")

    @dp.callback_query(F.data.startswith("onft:"))
    async def owner_nft_callback(q):
        uid=q.from_user.id if q.from_user else None
        if not service.is_owner(uid) or not q.message or q.message.chat.type!="private":
            await q.answer("Недоступно.",show_alert=True)
            return
        await q.answer()
        data=(q.data or "").split(":")
        action=data[1] if len(data)>1 else ""
        if action=="yes" and len(data)==3:
            choice=confirms.take(uid,data[2])
            if choice is None:
                await render(q.message,"Подтверждение устарело. Если NFT уже выдан, он будет в инвентаре.",
                             [[("🎒 Инвентарь","fp:inv"),("Выбрать NFT","onft:menu")]],True)
                return
            try:
                item=await run_db(service.grant,uid,choice,data[2])
            except (ValueError,PermissionError) as exc:
                await render(q.message,escape(str(exc)),[[("← Выбрать NFT","onft:menu")]],True)
                return
            except Exception:
                logging.exception("Owner NFT grant failed")
                await render(q.message,"Не удалось подтвердить выдачу. Проверьте инвентарь перед повтором.",
                             [[("🎒 Инвентарь","fp:inv"),("← Выбрать NFT","onft:menu")]],True)
                return
            price=f"{item['price']:,}".replace(","," ")
            await render(q.message,f"✅ <b>NFT выдан в ваш инвентарь!</b>\n\n{escape(item['name'])} #{item['serial']}\nФон: {escape(item['background'])}\nЦена: {price} ¢",
                         [[("💎 Открыть NFT","fp:item:"+str(item["id"]))],[("🎒 Инвентарь","fp:inv"),("Выдать ещё","onft:menu")]],True)
            return
        confirms.clear(uid)
        try:
            cases=await run_db(service.catalog,uid)
            if action=="t" and (len(data)==3 or len(data)==4 and data[3].isdigit()):
                await category(q.message,uid,cases,data[2],int(data[3]) if len(data)==4 else 0)
            elif action=="i" and len(data)==4:
                choice=next((i for i in selections(cases) if i.tier==data[2] and i.slug==data[3]),None)
                if choice:await confirm(q.message,uid,choice,True)
                else:await menu(q.message,uid,cases,True)
            else:await menu(q.message,uid,cases,True)
        except (ValueError,PermissionError) as exc:
            await q.message.answer(str(exc),parse_mode=None)
        except Exception:
            logging.exception("Owner NFT selection failed")
            await q.message.answer("Не удалось загрузить каталог. Попробуйте позже.")

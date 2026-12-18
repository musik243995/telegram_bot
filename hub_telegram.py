"""Telegram UI for the community hub; all private messages use plain text."""
import asyncio
from datetime import datetime, timezone
from aiogram import Router, F
from aiogram.filters import Command, CommandObject
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.exceptions import TelegramAPIError

from community_hub import parse_news, valid_id, money, TicketBusy


class HubStates(StatesGroup):
    support=State()
    reply=State()


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=d) for t,d in row] for row in rows])


def fmt_time(at):
    return datetime.fromtimestamp(at,timezone.utc).strftime("%d.%m %H:%M UTC")


def summary_text(d,yesterday=False):
    lines=[f"📅 {'Вчерашняя сводка' if yesterday else 'Сегодняшняя сводка'} · {d['day']} (UTC)",
           f"🔑 Открыто коллекционных кейсов: {d['opened']}",f"💎 Редких NFT и выше: {d['rare']}",
           f"📅 Календарь: {'получен' if d['daily'] else 'не получен'}",f"🤝 Сделки NFT: {d['sales']}"]
    if d["tracked"]:
        net=int(d["net"]);coins=int(d["coins"])
        lines.extend([f"📋 Операций с балансом: {d['operations']}",
            f"💵 Изменение наличных: {'+' if net>0 else ''}{money(net)} ¢",
            f"🪙 Изменение коинов: {'+' if coins>0 else ''}{money(coins)}"])
    else:lines.append("История баланса пока недоступна.")
    return "\n".join(lines)


def records_text(d):
    return ("🏆 ВАШИ РЕКОРДЫ\n\n"
        f"🎁 Открыто обычных кейсов: {d['cases']}\n"
        f"🔑 Открыто коллекционных кейсов: {d['opened']}\n"
        f"💎 NFT в коллекции: {d['nft']} · уникальных {d['unique']}\n"
        f"👑 Самый ценный NFT сейчас: {money(d['best_nft'])} ¢\n"
        f"🛒 Продаж на NFT-маркете: {d['sold']}\n"
        f"📈 Рекордная продажа: {money(d['best_sale'])} ¢\n"
        f"💰 Зафиксированный максимум баланса: {money(d['peak'])} ¢\n"
        f"🤝 Крупнейший зафиксированный перевод: {money(d['largest_transfer'])} ¢\n\n"
        "Исторические максимумы учитываются с появления журнала операций.")


def install_hub(hub,admin_ids,run_db,allowed,audit):
    r=Router(name="community_hub")
    private=F.chat.type=="private"

    async def show(target,text,rows,edit=False):
        markup=kb(rows)
        if edit and getattr(target,"text",None):
            try:
                await target.edit_text(text,reply_markup=markup)
                return
            except TelegramAPIError as exc:
                if "message is not modified" in str(exc).lower():return
        await target.answer(text,reply_markup=markup)

    async def active(m,uid):
        if await run_db(allowed,uid):return True
        await m.answer("Откройте /start или проверьте доступ к игре.")
        return False

    async def support_menu(m,uid,edit=False):
        if not await run_db(hub.registered,uid):
            return await m.answer("Сначала откройте /start.")
        tickets=await run_db(hub.tickets,uid)
        rows=[[("✍️ Написать в поддержку","hub:swrite")]]
        rows.extend([[(f"{'✅' if t['closed'] else '💬'} Обращение #{t['id']}",f"hub:ticket:{t['id']}")] for t in tickets])
        await show(m,"🛟 ПОДДЕРЖКА\n\nНапишите вопрос или опишите ошибку. Администратор сможет ответить здесь. Не отправляйте пароли и токены.",rows,edit)

    async def admin_support_menu(m,edit=False,page=0):
        tickets=await run_db(hub.tickets,None,page)
        rows=[[(f"{'✅' if t['answered'] else '🟡' if t['assignee'] else '🟢'} #{t['id']} · {t['name'][:35]}",f"hub:aticket:{t['id']}")] for t in tickets]
        pager=[]
        if page>0:pager.append(("← Ранее",f"hub:admin:{page-1}"))
        if len(tickets)==20:pager.append(("Ещё →",f"hub:admin:{page+1}"))
        if pager:rows.append(pager)
        rows.append([("🔄 Обновить",f"hub:admin:{page}")])
        await show(m,f"📥 ПОДДЕРЖКА · страница {page+1}\n{'Выберите обращение.' if tickets else 'Нет открытых обращений.'}",rows,edit)

    async def ticket_view(m,uid,tid,is_admin,edit=False,page=0):
        t=await run_db(hub.ticket,uid,tid,is_admin,page)
        lines=[f"🛟 Обращение #{t['id']} · {'закрыто' if t['closed'] else 'открыто'}"]
        if is_admin:
            lines.append("ID игрока: "+t["uid"])
            if not t["closed"]:
                assigned=t["assignee"]
                if assigned:
                    if assigned==str(uid):lines.append("✅ Вы уже ответили" if t["answered"] else "🟡 В работе у вас")
                    else:lines.append(("✅ Ответил администратор ID " if t["answered"] else "🟡 В работе у администратора ID ")+assigned)
                else:lines.append("🟢 Свободно — можно ответить.")
        # Two complete messages fit Telegram even with multi-unit emoji.
        page=t["page"]
        for msg in t["messages"]:
            lines.append(f"\n{'Администратор' if msg['admin'] else 'Игрок'} · {fmt_time(msg['at'])}\n{msg['body']}")
        rows=[]
        route="aticket" if is_admin else "ticket"
        pager=[]
        if page>0:pager.append(("↑ Новые",f"hub:{route}:{tid}:{page-1}"))
        if t["older"]:pager.append(("Ранее →",f"hub:{route}:{tid}:{page+1}"))
        if pager:rows.append(pager)
        if not t["closed"]:
            if is_admin:
                if not t["assignee"] or t["assignee"]==str(uid):
                    rows.append([("✍️ Ответить",f"hub:reply:{tid}"),("✅ Закрыть",f"hub:close:{tid}")])
                    if t["assignee"]==str(uid) and not t["answered"]:
                        rows.append([("↩️ Освободить обращение",f"hub:release:{tid}")])
                else:
                    rows.append([("🔄 Обновить статус",f"hub:aticket:{tid}:{page}")])
            else:rows.append([("✍️ Дополнить","hub:swrite")])
        rows.append([("← К списку","hub:admin" if is_admin else "hub:support")])
        await show(m,"\n".join(lines),rows,edit)

    async def notify_team(bot,actor,tid,text):
        # Sent only to the configured support team, not the player/public chats.
        await asyncio.gather(*(bot.send_message(a,text,
            reply_markup=kb([[("Открыть обращение",f"hub:aticket:{tid}")]]))
            for a in set(admin_ids) if a!=actor),return_exceptions=True)

    def admin_label(user):
        return "@"+user.username if user.username else f"ID {user.id}"

    async def release_assignment(m,tid):
        if m.from_user.id not in admin_ids:return False
        released=await run_db(hub.release_ticket,m.from_user.id,tid)
        if released:
            await notify_team(m.bot,m.from_user.id,tid,f"🟢 Обращение #{tid} снова свободно. Можно ответить.")
        return released

    async def send_ticket(m,text):
        result=await run_db(hub.user_message,m.from_user.id,text)
        tid=result["id"]
        await m.answer(f"✅ Сообщение сохранено в обращении #{tid}. Ответ придёт сюда.",
                       reply_markup=kb([[("Открыть обращение",f"hub:ticket:{tid}")]]))
        assigned=result["assignee"]
        status=f"\n🟡 В работе у администратора ID {assigned}." if assigned else ""
        await asyncio.gather(*(m.bot.send_message(a,f"🛟 {'Новое обращение' if result['new'] else 'Дополнение'} #{tid} от ID {m.from_user.id}.\n{text[:300]}"+status,
            reply_markup=kb([[("Открыть",f"hub:aticket:{tid}")]])) for a in set(admin_ids)),return_exceptions=True)

    async def send_reply(m,tid,text):
        if m.from_user.id not in admin_ids:return
        reply=await run_db(hub.admin_reply,m.from_user.id,tid,text)
        await audit(m.from_user.id,"support_reply",f"Обращение #{tid}")
        delivered=True
        try:await m.bot.send_message(reply["uid"],f"🛟 Ответ поддержки · #{tid}\n\n{reply['body']}",reply_markup=kb([[("Открыть обращение",f"hub:ticket:{tid}")]]))
        except TelegramAPIError:delivered=False
        if reply["first_answer"]:
            await notify_team(m.bot,m.from_user.id,tid,
                f"✅ На обращение #{tid} уже ответил другой администратор — {admin_label(m.from_user)}. Дополнительный ответ не требуется.")
        await m.answer("✅ Ответ сохранён." if delivered else "✅ Ответ сохранён, но игроку не удалось отправить уведомление.")

    @r.message(Command("support"),private)
    async def cmd_support(m,command:CommandObject,state:FSMContext):
        if await state.get_state() in (HubStates.support.state,HubStates.reply.state):await state.clear()
        try:
            if command.args:await send_ticket(m,command.args)
            else:await support_menu(m,m.from_user.id)
        except ValueError as e:await m.answer(str(e))

    @r.message(F.text=="🛟 Поддержка",private)
    async def menu_support(m):await support_menu(m,m.from_user.id)

    @r.message(Command("support_admin"),private)
    async def cmd_admin_support(m):
        if m.from_user.id in admin_ids:await admin_support_menu(m)

    @r.message(Command("support_reply"),private)
    async def cmd_reply(m,command:CommandObject):
        if m.from_user.id not in admin_ids:return
        try:
            tid,text=(command.args or "").split(maxsplit=1)
            await send_reply(m,valid_id(tid),text)
        except TicketBusy as e:await m.answer(str(e))
        except ValueError as e:await m.answer("Формат: /support_reply ID текст\n"+str(e)[:100])

    @r.message(Command("cancel"),HubStates.support,private)
    @r.message(Command("cancel"),HubStates.reply,private)
    async def cancel_hub(m,state:FSMContext):
        if await state.get_state()==HubStates.reply.state and m.from_user.id in admin_ids:
            tid=(await state.get_data()).get("ticket_id")
            if tid:await release_assignment(m,tid)
        await state.clear();await m.answer("Отменено.")

    @r.message(HubStates.support,private,F.text,~F.text.startswith("/"))
    async def support_message(m,state:FSMContext):
        try:await send_ticket(m,m.text)
        except ValueError as e:return await m.answer(str(e))
        await state.clear()

    @r.message(HubStates.reply,private,F.text,~F.text.startswith("/"))
    async def admin_reply_message(m,state:FSMContext):
        if m.from_user.id not in admin_ids:return await state.clear()
        data=await state.get_data()
        try:await send_reply(m,data["ticket_id"],m.text)
        except TicketBusy as e:
            await state.clear()
            return await m.answer(str(e))
        except ValueError as e:return await m.answer(str(e))
        await state.clear()

    async def news_menu(m,uid,edit=False):
        if not await active(m,uid):return
        articles,sub=await asyncio.gather(run_db(hub.news,6),run_db(hub.subscriptions,uid))
        lines=["📰 НОВОСТИ"]
        for a in articles[:1]:lines.append(f"\n{a['title']} · {fmt_time(a['at'])}\n{a['body']}")
        if not articles:lines.append("\nНовостей пока нет.")
        rows=[[(a["title"][:45],f"hub:article:{a['id']}")] for a in articles]
        rows.extend([[("🔕 Отключить уведомления" if sub["news"] else "🔔 Подписаться на новости",f"hub:sub:news:{int(not sub['news'])}")],
              [("🗳 Голосования","hub:polls"),("📅 Сводка","hub:daily")]])
        await show(m,"\n".join(lines),rows,edit)

    @r.message(Command("news"),private)
    @r.message(F.text=="📰 Новости",private)
    async def cmd_news(m):await news_menu(m,m.from_user.id)

    async def polls_menu(m,uid,edit=False):
        if not await active(m,uid):return
        polls=await run_db(hub.polls,uid)
        rows=[[(f"{'✓' if p['closed'] else '🗳'} {p['question'][:45]}",f"hub:poll:{p['id']}")] for p in polls]
        rows.append([("← Новости","hub:news")])
        await show(m,"🗳 ГОЛОСОВАНИЯ\n\nВыберите опрос. До закрытия свой голос можно изменить." if polls else "🗳 Голосований пока нет.",rows,edit)

    async def poll_view(m,uid,pid,edit=False):
        found=await run_db(hub.polls,uid,pid)
        if not found:raise ValueError("Опрос не найден")
        p=found[0]
        rows=[]
        lines=[f"🗳 Опрос #{p['id']}\n{p['question']}",f"Всего голосов: {p['total']} · {'завершён' if p['closed'] else 'активен'}"]
        for i,o in enumerate(p["options"]):
            selected=p["own"]==i
            lines.append(f"\n{'✓ ' if selected else ''}{o['label']}: {o['votes']} ({o['percent']}%)")
            if not p["closed"]:rows.append([(("✓ " if selected else "")+o["label"],f"hub:vote:{pid}:{i}")])
        if not p["closed"] and uid in admin_ids:rows.append([("Закрыть опрос",f"hub:pclose:{pid}")])
        rows.append([("← Все опросы","hub:polls")])
        await show(m,"\n".join(lines),rows,edit)

    @r.message(Command("polls"),private)
    @r.message(F.text=="🗳 Голосования",private)
    async def cmd_polls(m):await polls_menu(m,m.from_user.id)

    @r.message(Command("poll"),private)
    async def create_poll(m,command:CommandObject):
        if m.from_user.id not in admin_ids:return
        try:
            pid=await run_db(hub.create_poll,m.from_user.id,command.args or "")
            await audit(m.from_user.id,"poll_create",f"Опрос #{pid}")
            await m.answer(f"✅ Опрос #{pid} опубликован для игроков.")
            await poll_view(m,m.from_user.id,pid)
        except ValueError as e:await m.answer(str(e))

    @r.message(Command("poll_close"),private)
    async def close_poll(m,command:CommandObject):
        if m.from_user.id not in admin_ids:return
        try:
            pid=valid_id(command.args or "")
            ok=await run_db(hub.close_poll,pid)
            if ok:await audit(m.from_user.id,"poll_close",f"Опрос #{pid}")
            await m.answer("✅ Опрос закрыт." if ok else "Опрос не найден или уже закрыт.")
        except ValueError:await m.answer("Формат: /poll_close ID")

    @r.message(Command("publish_news"),private)
    async def publish_news(m,command:CommandObject):
        if m.from_user.id not in admin_ids:return
        try:
            title,body=parse_news(command.args or "")
            nid=await run_db(hub.publish,m.from_user.id,title,body)
            await audit(m.from_user.id,"news_publish",f"Новость #{nid}")
            await m.answer("✅ Новость опубликована.")
        except ValueError as e:await m.answer(str(e))

    async def daily_menu(m,uid,edit=False,yesterday=False):
        if not await active(m,uid):return
        d,sub=await asyncio.gather(run_db(hub.activity,uid,yesterday),run_db(hub.subscriptions,uid))
        rows=[[("Сегодня" if yesterday else "Вчера","hub:daily" if yesterday else "hub:yesterday")],
              [("🔕 Отключить ежедневную сводку" if sub["digest"] else "🔔 Получать сводку ежедневно",f"hub:sub:digest:{int(not sub['digest'])}")]]
        await show(m,summary_text(d,yesterday),rows,edit)

    @r.message(Command("daily_stats"),private)
    @r.message(F.text=="📅 Сводка",private)
    async def cmd_daily(m):await daily_menu(m,m.from_user.id)

    @r.message(Command("daily_admin"),private)
    async def cmd_daily_admin(m):
        if m.from_user.id not in admin_ids:return
        d=await run_db(hub.global_activity)
        text=(f"📊 Сводка игры · {d['day']} UTC\n"
              f"Игроков с событиями Флипи-пасса: {d['event_users']}\n"
              f"Коллекционных кейсов открыто: {d['opens']}\n"
              f"Сделок NFT: {d['sales']} · оборот {money(d['turnover'])} ¢")
        if d["tracked"]:text+=f"\nИгроков с изменениями баланса: {d['ledger_users']}\nОпераций: {d['ops']} · изменение наличных {money(d['net'])} ¢"
        await m.answer(text)

    @r.message(Command("records"),private)
    @r.message(F.text=="🏅 Рекорды",private)
    async def cmd_records(m):
        if await active(m,m.from_user.id):await m.answer(records_text(await run_db(hub.records,m.from_user.id)))

    @r.callback_query(F.data.startswith("hub:"),F.message.chat.type=="private")
    async def hub_callback(q,state:FSMContext):
        u=q.from_user.id;parts=q.data.split(":");op=parts[1]
        admin=u in admin_ids
        if op in ("admin","aticket","reply","release","close","pclose","manage") and not admin:return await q.answer("Только для админов",show_alert=True)
        if op not in ("support","swrite","ticket","admin","aticket","reply","release","close","manage") and not await run_db(allowed,u):return await q.answer("Нет доступа",show_alert=True)
        await q.answer()
        try:
            if op=="support":return await support_menu(q.message,u,True)
            if op=="swrite":
                if not await run_db(hub.registered,u):return await q.message.answer("Сначала откройте /start.")
                await state.set_state(HubStates.support);return await q.message.answer("Напишите сообщение (до 700 символов). /cancel — отменить.")
            if op=="ticket":return await ticket_view(q.message,u,valid_id(parts[2]),False,True,int(parts[3]) if len(parts)>3 else 0)
            if op=="admin":return await admin_support_menu(q.message,True,max(0,min(10000,int(parts[2]))) if len(parts)>2 else 0)
            if op=="aticket":return await ticket_view(q.message,u,valid_id(parts[2]),True,True,int(parts[3]) if len(parts)>3 else 0)
            if op=="reply":
                tid=valid_id(parts[2])
                claim=await run_db(hub.claim_ticket,u,tid)
                if await state.get_state()==HubStates.reply.state:
                    previous=(await state.get_data()).get("ticket_id")
                    if previous and previous!=tid:
                        # Messages belong to the clicking admin; callback.message.from_user is the bot.
                        if await run_db(hub.release_ticket,u,previous):
                            await notify_team(q.bot,u,previous,f"🟢 Обращение #{previous} снова свободно. Можно ответить.")
                await state.set_state(HubStates.reply);await state.update_data(ticket_id=tid)
                if claim["claimed"]:
                    await notify_team(q.bot,u,tid,f"🟡 Обращением #{tid} уже занялся другой администратор — {admin_label(q.from_user)}.")
                return await q.message.answer(f"Напишите ответ на обращение #{tid}. Оно закреплено за вами на 10 минут. /cancel — освободить.")
            if op=="release":
                tid=valid_id(parts[2])
                if await run_db(hub.release_ticket,u,tid):
                    await notify_team(q.bot,u,tid,f"🟢 Обращение #{tid} снова свободно. Можно ответить.")
                if await state.get_state()==HubStates.reply.state and (await state.get_data()).get("ticket_id")==tid:
                    await state.clear()
                return await ticket_view(q.message,u,tid,True,True)
            if op=="close":
                tid=valid_id(parts[2]);target=await run_db(hub.close_ticket,u,tid)
                if target:
                    await audit(u,"support_close",f"Обращение #{tid}")
                    try:await q.bot.send_message(target,f"✅ Обращение #{tid} закрыто.")
                    except TelegramAPIError:pass
                return await admin_support_menu(q.message,True)
            if op=="news":return await news_menu(q.message,u,True)
            if op=="article":
                a=await run_db(hub.news_item,valid_id(parts[2]))
                if not a:raise ValueError("Новость не найдена")
                return await show(q.message,a["title"]+"\n"+fmt_time(a["at"])+"\n\n"+a["body"],[[("← Новости","hub:news")]],True)
            if op=="polls":return await polls_menu(q.message,u,True)
            if op=="poll":return await poll_view(q.message,u,valid_id(parts[2]),True)
            if op=="vote":
                pid=valid_id(parts[2]);await run_db(hub.vote,u,pid,int(parts[3]))
                return await poll_view(q.message,u,pid,True)
            if op=="pclose":
                pid=valid_id(parts[2]);ok=await run_db(hub.close_poll,pid)
                if ok:await audit(u,"poll_close",f"Опрос #{pid}")
                return await poll_view(q.message,u,pid,True)
            if op in ("daily","yesterday"):return await daily_menu(q.message,u,True,op=="yesterday")
            if op=="sub":
                k=parts[2];v=parts[3]
                if v not in ("0","1"):raise ValueError("Некорректная настройка")
                await run_db(hub.set_subscription,u,k,v=="1")
                if k=="news":return await news_menu(q.message,u,True)
                return await daily_menu(q.message,u,True)
            if op=="manage":
                return await q.message.answer("📰 Новости: /publish_news Заголовок | Текст\n🗳 Опрос: /poll Вопрос | Вариант 1 | Вариант 2\nЗакрыть: /poll_close ID\n🛟 Поддержка: /support_admin\n📊 Сводка игры: /daily_admin")
        except (ValueError,IndexError) as exc:await q.message.answer(str(exc)[:150] or "Некорректный запрос")
    return r

"""Owner-only changes. A database denial overrides a Railway bootstrap grant."""
from tg_core import transaction, intent, take


def restore(db, admins, owner_id):
    with transaction(db) as c:
        c.execute("SELECT uid,enabled FROM game_admin_access")
        overrides = dict(c.fetchall())
    result = dict.fromkeys(admins)
    for uid, enabled in overrides.items():
        if uid == owner_id:
            continue
        if enabled:
            result[uid] = None
        else:
            result.pop(uid, None)
    admins[:] = list(result)


def manage(db, admins, owner, actor, op, value="0"):
    if actor not in admins or not owner(actor):
        raise ValueError("Только для владельца.")
    back = [[("‹ Администраторы", "mg:staff:0")]]
    with transaction(db) as c:
        if op == "staff":
            ids = sorted(u for u in admins if u != actor)
            page = max(0, min(int(value), (len(ids)-1)//8))
            shown = ids[page*8:page*8+8]
            c.execute("SELECT user_id,username FROM users WHERE user_id=ANY(%s::bigint[])", (shown,))
            names = dict(c.fetchall())
            rows = [[(f"Снять · {names.get(u) or 'ID'} · {u}", f"mg:demote:{u}")] for u in shown]
            pages = [(label, f"mg:staff:{n}") for n,label in ((page-1,"‹"), (page+1,"›")) if 0<=n and n*8<len(ids)]
            if pages:
                rows.append(pages)
            rows.extend([[("＋ Найти игрока", "mg:search")],[("‹ Админ-панель","admin_back")]])
            return f"🛡 Администраторы · {len(ids)}\nВыберите игрока. Для изменения прав потребуется подтверждение.", rows
        if op == "cancelaccess":
            cancelled = take(c,actor,"access",value)
            return "Изменение отменено." if cancelled else "Подтверждение уже недействительно.", back
        if op == "access":
            payload = take(c, actor, "access", value)
            if not payload:
                return "Подтверждение устарело или уже использовано.", back
            uid, enable, version = payload
        elif op in ("promote", "demote"):
            uid, enable = int(value), op=="promote"
        else:
            raise ValueError("Неизвестное действие.")
        if uid == actor or owner(uid) or not 0 < uid < 2**63:
            return "Права владельца изменить нельзя.", back
        c.execute("SELECT username,coalesce(banned,0) FROM users WHERE user_id=%s FOR UPDATE",(uid,))
        row=c.fetchone()
        if enable and (not row or row[1]):
            return "Игрок не найден или заблокирован.", back
        c.execute("SELECT revision FROM game_admin_access WHERE uid=%s FOR UPDATE",(uid,))
        rev=(c.fetchone() or (0,))[0]
        if enable == (uid in admins) or (op=="access" and rev!=version):
            return "Права изменились. Обновите список.", back
        target=f"Telegram ID · {uid}"
        if row and row[0]:
            target=f"@{row[0]} · {target}"
        if op != "access":
            token=intent(c,actor,"access",[uid,enable,rev])
            action="Назначить администратором" if enable else "Снять права администратора"
            note="Откроются выдачи, баны и управление игрой." if enable else "Доступ к админке и служебная должность будут сняты."
            return f"{action}?\n{target}\n\n{note}", [[("Подтвердить","mg:access:"+token),("Отмена","mg:cancelaccess:"+token)]]
        c.execute("""INSERT INTO game_admin_access(uid,enabled,revision) VALUES(%s,%s,1)
            ON CONFLICT(uid) DO UPDATE SET enabled=excluded.enabled,revision=game_admin_access.revision+1
            WHERE game_admin_access.revision=%s RETURNING revision""",(uid,enable,rev))
        if not c.fetchone():
            return "Права уже изменились.",back
        if not enable:
            c.execute("DELETE FROM team_duties WHERE uid=%s",(uid,))
            c.execute("UPDATE tg_intents SET used=true WHERE uid=%s AND kind IN ('grant','unban','staff') AND NOT used",(uid,))
        c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",
                  (actor, "admin_grant" if enable else "admin_revoke", target))
    # Publish only after commit, preserving references held by every Telegram and Web handler.
    if enable:
        if uid not in admins:
            admins.append(uid)
    else:
        admins[:] = [u for u in admins if u!=uid]
    return ("✅ Администратор назначен" if enable else "✅ Права сняты")+"\n"+target,back

"""Administrative access to the current Flippy-pass, not the legacy battle_pass."""
import re

from community_hub import valid_id


def resolve_player(c, target):
    if not isinstance(target, str):
        raise ValueError("Укажите @username или Telegram ID")
    target = target.strip()
    if re.fullmatch(r"#[0-9]{1,18}",target):
        c.execute("SELECT u.user_id,u.username FROM users u JOIN fp_identity i ON i.uid=u.user_id WHERE i.game_id=%s",(int(target[1:]),))
    elif target.isascii() and target.isdigit():
        c.execute("SELECT user_id,username FROM users WHERE user_id=%s", (valid_id(target),))
    else:
        name = target.lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
            raise ValueError("Укажите @username или Telegram ID")
        c.execute("SELECT user_id,username FROM users WHERE LOWER(username)=%s ORDER BY user_id LIMIT 2", (name.lower(),))
    rows = c.fetchall()
    if not rows:
        raise ValueError("Игрок не найден. Пусть сначала запустит бота.")
    if len(rows) != 1:
        raise ValueError("Найдено несколько игроков. Укажите точный Telegram ID.")
    return rows[0]


def premium_status(c, target):
    uid, username = resolve_player(c, target)
    c.execute("""SELECT COALESCE(p.premium,FALSE), COALESCE(bp.donate_pass,0)=1, COALESCE(u.banned,0)=1
        FROM users u LEFT JOIN fp_chat_players p ON p.uid=u.user_id
        LEFT JOIN battle_pass bp ON bp.user_id=u.user_id WHERE u.user_id=%s""", (uid,))
    premium, legacy, banned = c.fetchone()
    return dict(uid=str(uid), username=username, premium=bool(premium), legacy=bool(legacy), banned=bool(banned))


def grant_premium(c, actor, target):
    """Caller owns the transaction and initializes the audit/Flippy schemas first."""
    uid, username = resolve_player(c, target)
    # Ensure only the current pass row; keep XP, calendar and claims unchanged.
    c.execute("INSERT INTO fp_chat_players(uid) VALUES(%s) ON CONFLICT(uid) DO NOTHING", (uid,))
    c.execute("SELECT premium FROM fp_chat_players WHERE uid=%s FOR UPDATE", (uid,))
    already = bool(c.fetchone()[0])
    if not already:
        c.execute("UPDATE fp_chat_players SET premium=TRUE WHERE uid=%s RETURNING premium", (uid,))
        if not c.fetchone()[0]:
            raise RuntimeError("Premium activation could not be verified")
        c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",
                  (actor, "flippy_pass_grant", f"ID {uid}; Флипи-пасс выдан"))
    else:
        c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",
                  (actor, "flippy_pass_check", f"ID {uid}; Флипи-пасс уже активен"))
    return dict(uid=str(uid), username=username, premium=True, already=already)


def grant_history(c):
    # Older admin-button events contain a committed legacy grant. The old
    # owner command's generic log is only evidence of an attempt, not a grant.
    c.execute("""SELECT actor,action,detail,EXTRACT(EPOCH FROM at)::bigint FROM game_admin_audit
        WHERE (action='admin_donate_pass_process' AND detail ~ '^ID [0-9]+; донат-пасс выдан$')
           OR (action='flippy_pass_grant' AND detail ~ '^ID [0-9]+; Флипи-пасс выдан$')
           OR (action='grant' AND detail ~ ' · [0-9]+$')
        ORDER BY id DESC LIMIT 15""")
    rows=[]
    for actor,action,detail,at in c.fetchall():
        match=re.search(r" · ([0-9]+)$" if action=='grant' else r"^ID ([0-9]+);",detail)
        if not match:
            continue
        try:
            uid=valid_id(match.group(1))
        except ValueError:
            continue
        rows.append(dict(actor=str(actor),uid=str(uid),kind={"grant":"attempt","admin_donate_pass_process":"legacy","flippy_pass_grant":"flippy"}[action],at=at))
    if not rows:
        return rows
    c.execute("""SELECT u.user_id,u.username,COALESCE(p.premium,FALSE),COALESCE(bp.donate_pass,0)=1
        FROM users u LEFT JOIN fp_chat_players p ON p.uid=u.user_id LEFT JOIN battle_pass bp ON bp.user_id=u.user_id
        WHERE u.user_id=ANY(%s)""", ([int(r["uid"]) for r in rows],))
    states={str(uid):(username,bool(premium),bool(legacy)) for uid,username,premium,legacy in c.fetchall()}
    for row in rows:
        username,premium,legacy=states.get(row["uid"],(None,None,None))
        row.update(username=username, premium=premium, legacy=legacy)
    return rows

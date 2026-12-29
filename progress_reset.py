"""Owner reset. The caller commits only after backup, checks and audit succeed."""
import secrets
import time

# Children before parents. Never infer ownership from a column name.
CLEAR = tuple("""
fp_mines fp_auction_notices fp_auction_bids fp_auction_lots fp_upgrades fp_code_uses fp_codes fp_next fp_keydrop_claims fp_keydrops tg_drop_claims tg_drops tg_intents tg_holds tg_mail
fp_market_sales fp_case_feed fp_album_claims fp_chat_calendar fp_chat_claims
fp_chat_events fp_chat_quests fp_chat_keys fp_chat_items fp_chat_serial fp_chat_players
fp_free_case_quota fp_profile_style fp_profiles fp_reserved_ids fp_identity
battle_pass_boosts battle_pass_daily battle_pass case_battles
creator_promo_used user_promo promo_codes creator_promo_codes user_achievements
user_inventory user_quests market_sims pending_sims user_sims property_detail
user_apartments user_companies savings district staff_pay
""".split())
DEFAULTS = dict(balance=10000, bank_balance=0, nyachka=0, invested=0,
                bottles=0, metal=0, coins=0, cases_opened=0, last_case_open_ts=0,
                last_bank_calc=0, last_bonus=0, last_salary=0, referrer_id=0,
                ref_count=0, stolen=0, has_pet=0, has_connections=0, has_phone=0,
                gang_name=None, level=1, xp=0)
CHANGES = ('users','staff_grants','tg_season','battle_pass_settings')
PROTECTED = ('game_admin_access','tg_history','game_metric_samples','team_roles','team_duties',
             'feature_hold','game_ops_transfer_blocks','game_admin_audit')
_pending = {}


def confirmation(uid, text):
    """Two distinct challenges, actor-bound, short lived and consumed on use."""
    now = time.monotonic()
    record = _pending.pop(uid, None)
    if text == 'обнулить всех':
        step = 1
    elif record and record[0] > now and record[1] == text:
        if record[2] == 2:
            return None
        step = 2
    else:
        return "Сброс не выполнен. Подтверждение неверно или истекло. Начните заново."
    phrase = 'обнулить всех ' + str(step) + ' ' + str(secrets.randbelow(900000)+100000)
    _pending[uid] = (now+90, phrase, step)
    warning = (
        "⚠️ Сброс всех игроков · 1/2\nБаланс станет 10 000, коины — 0. Исчезнут NFT, открытия, "
        "премиум, прогресс обоих пассов, игровые ID, промокоды, имущество и прочие игровые ресурсы. "
        "Сохранятся аккаунты, история статистики, баны, роли и журналы."
        if step == 1 else
        "⚠️ Последнее подтверждение · 2/2\nПосле проверки резервной копии начнётся сброс всей игры."
    )
    return warning + "\n\nЕсли точно уверен, отправь в течение 90 секунд\n<code>" + phrase + "</code>\nДля отмены — /cancel"


def cancel(uid):
    _pending.pop(uid, None)


def scalar(c, sql):
    c.execute(sql)
    return c.fetchone()[0]


def reset(c):
    c.execute("SET LOCAL lock_timeout='5s'")
    c.execute("SET LOCAL statement_timeout='90s'")
    c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
    present = {r[0] for r in c.fetchall()}
    targets = [t for t in CLEAR if t in present]
    tables = targets + [t for t in CHANGES if t in present]
    locked = tables + [t for t in PROTECTED if t in present]
    c.execute("LOCK TABLE " + ",".join("public."+t for t in sorted(locked)) + " IN SHARE ROW EXCLUSIVE MODE")
    if scalar(c, "SELECT to_regclass('public.tg_holds') IS NOT NULL") and scalar(c, "SELECT EXISTS(SELECT 1 FROM public.tg_holds)"):
        raise ValueError("Остались незавершённые операции. Дождитесь их завершения.")
    schema = "fl_reset_" + secrets.token_hex(10)
    c.execute("CREATE SCHEMA " + schema)
    c.execute("REVOKE ALL ON SCHEMA "+schema+" FROM PUBLIC")
    for t in tables:
        c.execute(f"CREATE TABLE {schema}.{t} AS TABLE public.{t}")
        c.execute(f"REVOKE ALL ON {schema}.{t} FROM PUBLIC")
        if not scalar(c, f"SELECT (SELECT count(*) FROM {schema}.{t})=(SELECT count(*) FROM public.{t})"):
            raise RuntimeError("Incomplete snapshot: "+t)
    before = scalar(c, f"SELECT count(*) FROM {schema}.users")
    protected = {t:scalar(c,"SELECT count(*) FROM public."+t) for t in PROTECTED if t in present}
    for t in targets:
        c.execute("DELETE FROM public."+t)
    if 'staff_grants' in present:
        c.execute("UPDATE public.staff_grants SET revoked=true WHERE NOT revoked")
    if 'tg_season' in present:
        c.execute("INSERT INTO public.tg_season(id,ends) VALUES(1,now()+interval '20 days') ON CONFLICT(id) DO UPDATE SET ends=excluded.ends")
    if 'battle_pass_settings' in present:
        c.execute("UPDATE public.battle_pass_settings SET started_at=extract(epoch FROM now())")
    c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='users'")
    columns = {r[0] for r in c.fetchall()}
    values = {k:v for k,v in DEFAULTS.items() if k in columns}
    c.execute("UPDATE public.users SET "+",".join(k+"=%s" for k in values),tuple(values.values()))
    checks = ' OR '.join("u."+k+" IS DISTINCT FROM %s" for k in values)
    c.execute(f"""SELECT count(*) FROM public.users u FULL JOIN {schema}.users b USING(user_id)
        WHERE u.user_id IS NULL OR b.user_id IS NULL OR
        (u.username,u.custom_name,u.banned,u.is_creator) IS DISTINCT FROM
        (b.username,b.custom_name,b.banned,b.is_creator) OR {checks}""",tuple(values.values()))
    if c.fetchone()[0] or scalar(c,"SELECT count(*) FROM public.users") != before:
        raise RuntimeError("Account verification failed")
    for t,n in protected.items():
        if scalar(c,"SELECT count(*) FROM public."+t) != n:
            raise RuntimeError("Protected data changed: "+t)
    for t in targets:
        if scalar(c,"SELECT EXISTS(SELECT 1 FROM public."+t+")"):
            raise RuntimeError("Incomplete reset: "+t)
    return before, schema, tables

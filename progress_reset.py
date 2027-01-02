"""Owner reset. The caller commits only after backup, checks and audit succeed."""
import json
import secrets
import time
from economy_limits import MIN_NFT_PRICE, MAX_PAYOUT

# Children before parents. Never infer ownership from a column name.
CLEAR = tuple("""
fp_mines fp_auction_notices fp_auction_bids fp_auction_lots fp_upgrades fp_code_uses fp_codes fp_next fp_keydrop_claims fp_keydrops tg_drop_claims tg_drops tg_intents tg_holds tg_mail
fp_market_sales fp_case_feed fp_album_claims fp_chat_calendar fp_chat_claims
fp_chat_events fp_chat_quests fp_chat_keys
fp_free_case_quota
battle_pass_boosts battle_pass_daily case_battles
creator_promo_used user_promo promo_codes creator_promo_codes user_achievements
user_quests market_sims pending_sims user_sims property_detail
user_apartments user_companies savings district staff_pay
""".split())
DEFAULTS = dict(balance=0, bank_balance=0, nyachka=0, invested=0,
                bottles=0, metal=0, coins=0, cases_opened=0, last_case_open_ts=0,
                last_bank_calc=0, last_bonus=0, last_salary=0, referrer_id=0,
                ref_count=0, stolen=0, has_pet=0, has_connections=0, has_phone=0,
                gang_name=None, level=1, xp=0)
VERSION_KEY = 'economy_millions_v1'
DIVISOR = 1_000_000
# Freeze the nine affected models for this migration, independent of future rotations.
DAILY_BOOST = frozenset("""
dailyhorsegzhel dailyhorsechromium dailyhorseamethyst dailyhorseemerald
dailyhorsecrystal dailyhorsegoldrush dailyhorseprismatic dailyhorseborealis
dailyhorsedarksteed
""".split())
CHANGES = ('users', 'staff_grants', 'tg_season', 'battle_pass_settings', 'service_window',
           'fp_chat_items', 'fp_chat_serial', 'fp_case_settings', 'app_settings',
           'fp_chat_players', 'battle_pass', 'user_inventory')
REQUIRED = {'users', 'fp_chat_items', 'fp_chat_serial', 'fp_case_settings', 'app_settings',
            'fp_auction_lots', 'game_admin_audit', 'tg_holds'}
PROTECTED = ('game_admin_access','tg_history','game_metric_samples','team_roles','team_duties',
             'feature_hold','game_ops_transfer_blocks','game_admin_audit',
             'fp_identity','fp_reserved_ids','fp_profile_style','fp_profiles')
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
        "⚠️ Сброс всех игроков · 1/2\nБаланс и коины станут нулевыми. Сбросятся открытия, "
        "уровни обоих пассов, все старые промокоды, имущество и прочие ресурсы. Торги и объявления закроются. "
        "Сохранятся NFT с текущими ценами, номера, премиум, аккаунты, игровые ID, баны, роли и журналы."
        if step == 1 else
        "⚠️ Последнее подтверждение · 2/2\nПосле проверки резервной копии начнётся сброс всей игры."
    )
    return warning + "\n\nЕсли точно уверен, отправь в течение 90 секунд\n<code>" + phrase + "</code>\nДля отмены — /cancel"


def cancel(uid):
    _pending.pop(uid, None)


def scalar(c, sql):
    c.execute(sql)
    return c.fetchone()[0]


def applied(c):
    c.execute("SELECT value FROM public.app_settings WHERE key=%s", (VERSION_KEY,))
    row = c.fetchone()
    if row and not (row[0] or "").startswith("fl_reset_"):
        raise RuntimeError("Invalid economy version marker")
    return row[0] if row else None


def require_millions(get_db):
    # No automatic conversion, even on a fresh deploy or a restart.
    with get_db() as db:
        if not applied(db.cursor()):
            raise RuntimeError("Pending economy conversion. Keep the previous release active.")


def convert_catalog(c):
    # The editor saves full overrides, including retired owner gifts.
    c.execute("SELECT definitions FROM public.fp_case_settings WHERE id=1")
    row = c.fetchone()
    if not row or not isinstance(row[0], dict):
        raise RuntimeError("Missing case definitions")
    definitions = row[0]
    for tier, case in definitions.items():
        for item in case["items"] + case.get("retired", []):
            if type(item["price"]) is not int or item["price"] <= 0:
                raise ValueError("Invalid catalog price")
            item["price"] = max(1, item["price"] // DIVISOR)
            if tier == "dailyfree" and item.get("slug") in DAILY_BOOST:
                item["price"] *= 10
            item["price"]=max(MIN_NFT_PRICE,item["price"])
            if item["price"]>MAX_PAYOUT:
                raise ValueError("Catalog valuation exceeds the payout limit")
    c.execute("""UPDATE public.fp_case_settings SET definitions=%s::jsonb, revision=revision+1
                 WHERE id=1 RETURNING definitions""", (json.dumps(definitions),))
    if c.fetchone()[0] != definitions:
        raise RuntimeError("Catalog conversion failed")


def keep_nfts(c, schema, divisor):
    # Inventory auctions temporarily record the owner as minus the lot number.
    # Catalog auctions have no existing NFT. They must never mint one on reset.
    c.execute("""UPDATE public.fp_chat_items i SET uid=a.seller
        FROM public.fp_auction_lots a JOIN public.users u ON u.user_id=a.seller
        WHERE a.status='active' AND a.seller>0 AND i.uid=-a.id AND NOT i.sold
          AND a.gift->>'id'=i.id::text AND a.gift->>'slug'=i.slug""")
    if scalar(c, """SELECT EXISTS(SELECT 1 FROM public.fp_chat_items i
            LEFT JOIN public.users u ON u.user_id=i.uid
            WHERE u.user_id IS NULL OR i.uid<=0 OR i.price IS NULL OR i.price<=0)
            OR EXISTS(SELECT 1 FROM public.fp_auction_lots a
              LEFT JOIN public.fp_chat_items i ON i.uid=a.seller AND i.id::text=a.gift->>'id'
              AND i.slug=a.gift->>'slug' AND NOT i.sold
              WHERE a.status='active' AND a.gift ? 'id' AND i.id IS NULL)"""):
        raise RuntimeError("Unresolved NFT owner, auction or value")
    boost = sorted(DAILY_BOOST) if divisor == DIVISOR else []
    c.execute("""UPDATE public.fp_chat_items SET market_price=NULL, listed_at=NULL,
              price=greatest(%s, (price/%s::bigint) *
              CASE WHEN tier='dailyfree' AND slug=ANY(%s::text[]) THEN 10 ELSE 1 END)""",
              (MIN_NFT_PRICE, divisor, boost))


def verify_nfts(c, schema, divisor):
    boost = sorted(DAILY_BOOST) if divisor == DIVISOR else []
    c.execute(f"""SELECT EXISTS(
        SELECT 1 FROM {schema}.fp_chat_items b FULL JOIN public.fp_chat_items i USING(id)
        LEFT JOIN {schema}.fp_auction_lots a ON b.uid=-a.id AND a.status='active'
        WHERE b.id IS NULL OR i.id IS NULL
           OR i.uid IS DISTINCT FROM CASE WHEN b.uid<0 THEN a.seller ELSE b.uid END
           OR i.price NOT BETWEEN {MIN_NFT_PRICE} AND {MAX_PAYOUT}
           OR i.price IS DISTINCT FROM greatest({MIN_NFT_PRICE}, (b.price/%s::bigint) *
              CASE WHEN b.tier='dailyfree' AND b.slug=ANY(%s::text[]) THEN 10 ELSE 1 END)
           OR i.market_price IS NOT NULL OR i.listed_at IS NOT NULL
           OR (to_jsonb(i)-ARRAY['uid','price','market_price','listed_at'])
              IS DISTINCT FROM (to_jsonb(b)-ARRAY['uid','price','market_price','listed_at']))""", (divisor, boost))
    if c.fetchone()[0]:
        raise RuntimeError("NFT verification failed")


def verify_passes(c, schema, present):
    # Compare per user. A count cannot detect two players swapping entitlements.
    for table, key, access, dirty in (
        ("fp_chat_players", "uid", "premium", "p.last_day IS NOT NULL"),
        ("battle_pass", "user_id", "donate_pass",
         "p.free_cases IS DISTINCT FROM 0 OR p.claimed_normal IS DISTINCT FROM '' OR p.claimed_donate IS DISTINCT FROM ''"),
    ):
        if table not in present:
            continue
        if scalar(c, f"""SELECT EXISTS(
                SELECT 1 FROM {schema}.{table} b FULL JOIN public.{table} p USING({key})
                WHERE b.{key} IS NULL OR p.{key} IS NULL
                   OR b.{access} IS DISTINCT FROM p.{access}
                   OR p.xp IS DISTINCT FROM 0 OR {dirty})"""):
            raise RuntimeError("Pass access or progress mismatch: " + table)


def retire_promos(c, present, schema):
    # All channels share the reserved names, even after a second reset.
    for table in ("promo_codes", "creator_promo_codes", "fp_codes"):
        if table not in present:
            continue
        c.execute(f"""INSERT INTO public.app_settings(key,value)
            SELECT 'retired_promo:' || upper(btrim(code)), %s FROM {schema}.{table}
            ON CONFLICT(key) DO NOTHING""", (schema,))
        if scalar(c, f"""SELECT EXISTS(SELECT 1 FROM {schema}.{table} p
              WHERE NOT EXISTS(SELECT 1 FROM public.app_settings a
                   WHERE a.key='retired_promo:' || upper(btrim(p.code))))"""):
            raise RuntimeError("Promo retirement failed: " + table)


def reset(c, *, reprice=False):
    """Under one transaction. Only the offline migration may convert legacy prices."""
    c.execute("SET LOCAL row_security=off")
    c.execute("SET LOCAL search_path=pg_catalog,public")
    c.execute("SET LOCAL lock_timeout='5s'")
    c.execute("SET LOCAL statement_timeout='90s'")
    c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
    present = {r[0] for r in c.fetchall()}
    if REQUIRED - present:
        raise RuntimeError("Missing game tables: " + ", ".join(sorted(REQUIRED - present)))
    targets = [t for t in CLEAR if t in present]
    tables = targets + [t for t in CHANGES if t in present]
    locked = tables + [t for t in PROTECTED if t in present]
    c.execute("LOCK TABLE " + ",".join("public."+t for t in sorted(locked)) + " IN SHARE ROW EXCLUSIVE MODE")
    previous = applied(c)
    if reprice and previous:
        raise RuntimeError("Economy conversion already applied")
    if not reprice and not previous:
        raise RuntimeError("Run the offline conversion first")
    if not scalar(c, "SELECT EXISTS(SELECT 1 FROM public.users)"):
        raise RuntimeError("Empty game database")
    if scalar(c, "SELECT EXISTS(SELECT 1 FROM public.tg_holds)"):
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
    divisor = DIVISOR if reprice else 1
    keep_nfts(c, schema, divisor)
    if reprice:
        convert_catalog(c)
    if "user_inventory" in present:
        # Legacy case goods and SIM electronics are separate from the NFT collection.
        c.execute("DELETE FROM public.user_inventory WHERE lower(coalesce(item_type,'')) <> 'nft'")
        c.execute("UPDATE public.user_inventory SET price=greatest(%s,price/%s::bigint)", (MIN_NFT_PRICE,divisor))
        c.execute(f"""SELECT EXISTS(
            SELECT 1 FROM (SELECT * FROM {schema}.user_inventory WHERE lower(item_type)='nft') b
            FULL JOIN public.user_inventory i USING(id)
            WHERE b.id IS NULL OR i.id IS NULL OR b.price IS NULL OR b.price<=0
               OR i.price IS DISTINCT FROM greatest({MIN_NFT_PRICE},b.price/%s::bigint)
               OR (to_jsonb(i)-'price') IS DISTINCT FROM (to_jsonb(b)-'price'))""", (divisor,))
        if c.fetchone()[0]:
            raise RuntimeError("Legacy NFT verification failed")
    if "fp_chat_players" in present:
        c.execute("UPDATE public.fp_chat_players SET xp=0,last_day=NULL")
    if "battle_pass" in present:
        c.execute("UPDATE public.battle_pass SET xp=0,free_cases=0,claimed_normal='',claimed_donate=''")
    if "service_window" in present:
        c.execute("UPDATE public.service_window SET done=true WHERE NOT done")
    retire_promos(c, present, schema)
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
    verify_nfts(c, schema, divisor)
    verify_passes(c, schema, present)
    if scalar(c, f"""SELECT EXISTS(
        (TABLE public.fp_chat_serial EXCEPT ALL TABLE {schema}.fp_chat_serial)
        UNION ALL (TABLE {schema}.fp_chat_serial EXCEPT ALL TABLE public.fp_chat_serial))"""):
        raise RuntimeError("NFT serial counters changed")
    if reprice:
        c.execute("INSERT INTO public.app_settings(key,value) VALUES(%s,%s)", (VERSION_KEY, schema))
    return before, schema, tables

"""One-time, offline conversion. Default mode reads only aggregate counts."""
import argparse
import os
import re
from contextlib import closing

import progress_reset as reset


def plan(c):
    existing = reset.applied(c)
    c.execute("""SELECT (SELECT count(*) FROM public.users), count(*),
              count(*) FILTER (WHERE uid<0), count(*) FILTER (WHERE market_price IS NOT NULL),
              count(*) FILTER (WHERE price<%s), (SELECT count(*) FROM public.tg_holds)
              FROM public.fp_chat_items""", (reset.DIVISOR,))
    users, items, escrow, listed, small, holds = c.fetchone()
    return dict(snapshot=existing, players=users, nft=items, auction=escrow,
                listed=listed, below_divisor=small, pending_holds=holds)


def migrate(c, owner):
    if type(owner) is not int or owner <= 0:
        raise ValueError("Missing owner ID")
    c.execute("SELECT set_config('flippy.source',%s,true),set_config('flippy.actor',%s,true)",
              (reset.VERSION_KEY, str(owner)))
    count, schema, tables = reset.reset(c, reprice=True)
    c.execute("""INSERT INTO public.game_admin_audit(actor,action,detail)
                 VALUES(%s,%s,%s)""", (owner, reset.VERSION_KEY, f"Игроков {count}, копия {schema}"))
    return count, schema, tables


def authorized_owner():
    owner = int(os.environ["FLIPPY_OWNER_ID"])
    keys = ("FLIPE_ADMIN_IDS", "FLIPE_EXTRA_ADMIN_IDS", "FLIPE_ADDITIONAL_ADMIN_IDS")
    admins = {int(x) for key in keys for x in os.getenv(key, "").split(",")
              if x.strip().isascii() and x.strip().isdigit()}
    if owner not in admins:
        raise RuntimeError("Owner is not a configured administrator")
    return owner


def require_paused(c):
    if reset.scalar(c, "SELECT maintenance FROM public.game_ops_settings WHERE id=1") is not True:
        raise RuntimeError("Maintenance required")


def verify_snapshot(c, schema):
    if not re.fullmatch(r"fl_safe_[0-9a-f]{16}", schema or ""):
        raise RuntimeError("Provide a verified backup schema")
    c.execute("SET LOCAL lock_timeout='5s'")
    c.execute("LOCK TABLE public.game_ops_settings IN SHARE ROW EXCLUSIVE MODE")
    require_paused(c)
    if reset.applied(c):
        raise RuntimeError("Economy conversion already applied")
    c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
    tables = {r[0] for r in c.fetchall()} & set(reset.CLEAR + reset.CHANGES + reset.PROTECTED)
    c.execute("LOCK TABLE " + ",".join("public."+t for t in sorted(tables)) + " IN SHARE ROW EXCLUSIVE MODE")
    for name in sorted(tables):
        if reset.scalar(c, f"""SELECT EXISTS(
            (SELECT to_jsonb(t) FROM public.{name} t EXCEPT ALL SELECT to_jsonb(t) FROM {schema}.{name} t)
            UNION ALL
            (SELECT to_jsonb(t) FROM {schema}.{name} t EXCEPT ALL SELECT to_jsonb(t) FROM public.{name} t))"""):
            raise RuntimeError("Snapshot differs from live table: " + name)


def main():
    import psycopg2
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", choices=[reset.VERSION_KEY], help="Apply once with all game processes stopped")
    parser.add_argument("--snapshot", help="Verified pre-conversion backup schema")
    args = parser.parse_args()
    with closing(psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=10)) as db:
        db.set_session(readonly=not args.apply)
        with db, db.cursor() as c:
            if args.apply:
                owner = authorized_owner()
                verify_snapshot(c, args.snapshot)
                migrate(c, owner)
            report = plan(c)
    print(report)


if __name__ == "__main__":
    main()

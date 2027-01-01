"""One-time, offline conversion. Default mode reads only aggregate counts."""
import argparse
import os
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


def main():
    import psycopg2
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", choices=[reset.VERSION_KEY], help="Apply once with all game processes stopped")
    args = parser.parse_args()
    with closing(psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=10)) as db:
        db.set_session(readonly=not args.apply)
        with db, db.cursor() as c:
            if args.apply:
                owner = int(os.environ["FLIPPY_OWNER_ID"])
                keys = ("FLIPE_ADMIN_IDS", "FLIPE_EXTRA_ADMIN_IDS", "FLIPE_ADDITIONAL_ADMIN_IDS")
                admins = {int(x) for key in keys for x in os.getenv(key, "").split(",")
                          if x.strip().isascii() and x.strip().isdigit()}
                if owner not in admins:
                    raise RuntimeError("Owner is not a configured administrator")
                migrate(c, owner)
            report = plan(c)
    print(report)


if __name__ == "__main__":
    main()

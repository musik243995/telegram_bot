"""Extra migration tests on telegram_check.py's disposable PGlite database."""
from unittest import TestCase

import economy_migration as migration
import progress_reset as reset
import season
import tg_core as tg


def check(DB):
    t = TestCase()

    def query(sql):
        c.execute(sql)
        return c.fetchall()

    with tg.transaction(DB) as c:
        c.execute("""
            INSERT INTO users(user_id,username,balance,coins,bank_balance,banned,is_creator)
              SELECT n,'user'||n,10^12,500,600,n%2,n%2 FROM generate_series(1,300) n;
            INSERT INTO fp_chat_players(uid,xp,premium) SELECT user_id,6000,user_id%2=0 FROM users;
            INSERT INTO fp_identity(uid) SELECT user_id FROM users;
            INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background,locked,sold)
              SELECT (n-1)%300+1,'test','Original',n,1000000000000::bigint+n*13579,'secret',
                     'Зима',n%7=0,n%13=0 FROM generate_series(1,3000) n;
            INSERT INTO fp_chat_serial VALUES ('test',3000);
            UPDATE fp_chat_items SET market_price=7000000000000,listed_at=now() WHERE serial=2;
            UPDATE fp_chat_items SET price=5000000000000 WHERE serial=3;
            UPDATE fp_chat_items SET price=77 WHERE serial=4;
            INSERT INTO fp_auction_lots(seller,gift,start_price,step,ends,leader,amount)
              SELECT uid,to_jsonb(i),1000000000000,100,now()+interval '1 day',2,1200000000000
              FROM fp_chat_items i WHERE serial=1;
            UPDATE fp_chat_items SET uid=-1 WHERE serial=1;
            INSERT INTO fp_auction_bids VALUES (1,2,1200000000000);
            INSERT INTO user_inventory(user_id,item_name,price,item_type)
              VALUES (5,'old',1500000000000,'nft'),(6,'normal',800,'normal');
            INSERT INTO user_companies(user_id,level) VALUES (1,5);
            INSERT INTO district(uid,vault,staff) VALUES (1,7,2);
            INSERT INTO service_window(actor,ends,amount) VALUES (1,now(),1000000000000);
            UPDATE fp_case_settings SET definitions='{"evt":{"items":[{"price":1000000000000,"weight":7}],
                   "retired":[{"price":5500000999999}]}}'::jsonb;
        """)
        ids = query("SELECT * FROM fp_identity ORDER BY uid")
        assert len(ids) == 300
    with tg.transaction(DB) as c:
        c.execute("SET TRANSACTION READ ONLY")
        report = migration.plan(c)
        assert report == dict(snapshot=None, players=300, nft=3000, auction=1,
                              listed=1, below_divisor=1, pending_holds=0)
    with t.assertRaisesRegex(RuntimeError, "Pending"):
        reset.require_millions(DB)

    # Unsettled operations and damaged escrow must prevent any changes.
    with t.assertRaisesRegex(ValueError, "незавершённые"), tg.transaction(DB) as c:
        c.execute("INSERT INTO tg_holds(uid,ref,amount) VALUES (1,'pending',1)")
        migration.migrate(c, 1)
    with t.assertRaisesRegex(RuntimeError, "Unresolved"), tg.transaction(DB) as c:
        c.execute("UPDATE fp_chat_items SET uid=-900 WHERE serial=1")
        migration.migrate(c, 1)
    with t.assertRaisesRegex(RuntimeError, "simulated"), tg.transaction(DB) as c:
        _, backup, _ = migration.migrate(c, 1)
        raise RuntimeError("simulated failure before commit")
    with tg.transaction(DB) as c:
        assert query(f"SELECT to_regnamespace('{backup}')") == [(None,)]
        assert query("SELECT uid,price FROM fp_chat_items WHERE serial=1") == [(-1, 1000000013579)]
        assert query("SELECT count(*) FROM users WHERE balance>0") == [(300,)]
        assert not reset.applied(c)
    print("Preview and rollback checks passed")
    with tg.transaction(DB) as c:
        count, backup, _ = migration.migrate(c, 1)
        assert count == 300 and migration.plan(c)["snapshot"] == backup
    reset.require_millions(DB)
    with tg.transaction(DB) as c:
        backup = reset.applied(c)
        assert query("SELECT * FROM fp_identity ORDER BY uid") == ids
        assert query("SELECT count(*) FROM users WHERE balance=0 AND coins=0 AND bank_balance=0") == [(300,)]
        assert query("SELECT count(*) FROM fp_chat_players WHERE xp=0 AND premium") == [(150,)]
        assert not query("SELECT 1 FROM user_companies UNION ALL SELECT 1 FROM district")
        assert not query("SELECT 1 FROM service_window WHERE NOT done")
        assert not query("SELECT 1 FROM fp_auction_lots")
        assert query("SELECT user_id,price FROM user_inventory") == [(5,1500000)]
        assert query("SELECT count(*) FROM fp_chat_items") == [(3000,)]
        assert query("SELECT price FROM fp_chat_items WHERE serial<=4 ORDER BY serial") == [
            (1000000,), (1000000,), (5000000,), (1,)]
        assert not query(f"""SELECT i.id FROM fp_chat_items i JOIN {backup}.fp_chat_items b USING(id)
            WHERE i.uid<>(i.serial-1)%300+1 OR i.price<>greatest(1,b.price/1000000)
            OR i.market_price IS NOT NULL OR i.listed_at IS NOT NULL
            OR (i.slug,i.serial,i.tier,i.name,i.background,i.sold,i.locked) IS DISTINCT FROM
               (b.slug,b.serial,b.tier,b.name,b.background,b.sold,b.locked)""")
        assert query("SELECT definitions,revision FROM fp_case_settings") == [
            ({"evt":{"items":[{"price":1000000,"weight":7}],"retired":[{"price":5500000}]}},1)]
        assert season.next_serial(c,'test') == 3001
        c.execute("UPDATE users SET balance=111 WHERE user_id=2")
    with t.assertRaisesRegex(RuntimeError, "already applied"), tg.transaction(DB) as c:
        migration.migrate(c, 1)
    with tg.transaction(DB) as c:
        assert query("SELECT balance FROM users WHERE user_id=2") == [(111,)]
        assert query("SELECT count(*) FROM game_admin_audit WHERE action='economy_millions_v1'") == [(1,)]
    print("Verified 300 accounts, 3000 NFTs, custom catalogs, counters and duplicate prevention")

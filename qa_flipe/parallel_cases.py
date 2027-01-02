"""Run with python qa_flipe/parallel_cases.py and dev-only pgserver. No production DSN."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import pgserver
import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import winter_plus as wp
import season

SCHEMA = """
CREATE TABLE users(user_id bigint primary key,balance bigint,banned int default 0);
CREATE TABLE fp_chat_keys(uid bigint,tier text,n int, primary key(uid,tier));
CREATE TABLE fp_chat_serial(slug text primary key,n bigint not null);
CREATE TABLE fp_chat_items(id bigserial primary key,uid bigint,slug text,name text,serial bigint,
  price bigint,tier text,background text,unique(slug,serial));
CREATE TABLE tg_once(uid bigint,ref text,at timestamptz default now(),primary key(uid,ref));
"""
WORKERS = 6


def exercise(uri):
    state = threading.local()
    tier = "cats"
    a,b,c = season.PAID_CASES[tier][:3]
    order = [a,b,c,b,a]
    cost = season.COSTS[tier] * len(order)
    mint = season.mint
    barrier = threading.Barrier(WORKERS, timeout=12)

    def delayed_mint(*args):
        result = mint(*args)
        if state.first:
            state.first=False
            time.sleep(.08)  # force overlap between transactions with opposite draw orders
        return result

    def open_batch(uid):
        state.first=True
        draws=order if uid%2 else [c,b,a,b,a]
        state.draws=iter(draws)
        conn=psycopg2.connect(uri)
        try:
            with conn, conn.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='10s'")
                barrier.wait()
                _,items=wp.batch(cursor,uid,dict(tier=tier,count=len(order),tickets=0,cost=cost,
                                                nonce=f"{uid:032x}"),lambda *args:None)
                assert [item["slug"] for item in items]==[d["slug"] for d in draws]
        finally:
            conn.close()

    db=psycopg2.connect(uri)
    try:
        with db, db.cursor() as cursor:
            cursor.execute(SCHEMA)
            cursor.execute("INSERT INTO users SELECT i,%s FROM generate_series(1,%s) i",(2*cost,2*WORKERS))
        with (patch.object(wp,"available",return_value=season.CASES),
              patch.object(wp.cc,"luck_state",return_value={"x":1}),
              patch.object(wp.RNG,"choices",side_effect=lambda *args,**kw:[next(state.draws)]),
              patch.object(season,"mint",side_effect=delayed_mint),
              ThreadPoolExecutor(WORKERS) as pool):
            for start in [1,WORKERS+1]:  # missing and existing serial counters
                list(pool.map(open_batch,range(start,start+WORKERS)))
        with db, db.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM users WHERE balance=%s",(cost,))
            assert cursor.fetchone()==(2*WORKERS,)
            for model in [a,b,c]:
                expected=2*WORKERS*order.count(model)
                cursor.execute("SELECT serial FROM fp_chat_items WHERE slug=%s ORDER BY serial",(model["slug"],))
                assert [r[0] for r in cursor.fetchall()]==list(range(1,expected+1))
                cursor.execute("SELECT n FROM fp_chat_serial WHERE slug=%s",(model["slug"],))
                assert cursor.fetchone()==(expected,)
        print(f"PostgreSQL OK: {2*WORKERS} batches, {len(order)*2*WORKERS} unique NFTs, exact debits and draw order")
    finally:
        db.close()


def run_local():
    # Dedicated loopback-only cluster. Also works where UNIX sockets are disabled.
    binaries=Path(pgserver.__file__).parent/"pginstall"/"bin"
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        password=secrets.token_hex(24)
        (root/"pw").write_text(password)
        data=["-D",root/"data"]
        subprocess.run([binaries/"initdb",*data,"-A","scram-sha-256","-U","tester",
                        "--pwfile",root/"pw","--no-sync"],check=True,stdout=subprocess.DEVNULL)
        ctl=[binaries/"pg_ctl",*data,"-w"]
        subprocess.run([*ctl,"-l",root/"log","-o",f"-h 127.0.0.1 -p {port} -k ''","start"],check=True)
        try:
            exercise(f"host=127.0.0.1 port={port} user=tester dbname=postgres password={password}")
        finally:
            subprocess.run([*ctl,"stop","-m","fast"],check=True)


if __name__=="__main__":
    run_local()

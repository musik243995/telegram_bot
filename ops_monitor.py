"""Lightweight process-local operational statistics, no private log contents."""
import logging
import threading
import time
from collections import deque


class OpsMonitor:
    def __init__(self, now=time.time):
        self.now=now
        self.started=now()
        self.lock=threading.Lock()
        self.activity={}
        self.errors=deque(maxlen=30)
        self.total_errors=0
        self.last_cleanup=0
        self.latencies={source:deque(maxlen=2000) for source in ("bot","web")}
        self.db_health={"status":"pending","ms":None,"at":None}
        self.db_probe_lock=threading.Lock()

    def touch(self, uid, source):
        now=self.now()
        with self.lock:
            if now-self.last_cleanup>=60:
                self.activity={u:v for u,v in self.activity.items() if max(v.values())>=now-86400}
                self.last_cleanup=now
            if uid not in self.activity and len(self.activity)>=100000:
                return
            self.activity.setdefault(uid,{})[source]=now

    def error(self,source,kind):
        with self.lock:
            self.total_errors+=1
            # Never store raw exception messages, URLs, user identifiers or tokens.
            self.errors.append(dict(at=int(self.now()),source=str(source)[:80],kind=str(kind)[:80]))

    def duration(self,source,seconds,ok=True):
        if source not in self.latencies:return
        with self.lock:
            self.latencies[source].append((self.now(),round(max(0,seconds)*1000,1),bool(ok)))

    def performance(self):
        now=self.now()
        with self.lock:
            result={}
            for source,rows in self.latencies.items():
                recent=[(ms,ok) for at,ms,ok in rows if at>=now-300]
                timings=sorted(ms for ms,_ in recent)
                n=len(timings)
                result[source]={"count":n,"avg":round(sum(timings)/n,1) if n else None,
                                "p95":timings[max(0,(95*n+99)//100-1)] if n else None,
                                "max":timings[-1] if n else None,"errors":sum(not ok for _,ok in recent)}
            return {"window_seconds":300,"latency":result,"database":dict(self.db_health),"uptime":max(0,int(now-self.started))}

    def probe_database(self,get_db):
        if not self.db_probe_lock.acquire(blocking=False):return
        started=time.monotonic()
        status="unavailable"
        try:
            with get_db() as db:
                c=db.cursor()
                c.execute("SET LOCAL statement_timeout='1500ms'")
                c.execute("SELECT 1")
                status="ok" if c.fetchone()==(1,) else "unavailable"
        except Exception:
            # Do not expose raw DB errors, credentials, hostnames or query text.
            pass
        finally:
            with self.lock:
                self.db_health={"status":status,"ms":round((time.monotonic()-started)*1000,1),"at":int(self.now())}
            self.db_probe_lock.release()

    def snapshot(self):
        now=self.now()
        with self.lock:
            active=[v for v in self.activity.values() if max(v.values())>=now-300]
            return dict(active_5m=len(active),bot_5m=sum(v.get("bot",float("-inf"))>=now-300 for v in active),
                        web_5m=sum(v.get("web",float("-inf"))>=now-300 for v in active),
                        active_24h=sum(max(v.values())>=now-86400 for v in self.activity.values()),
                        uptime=max(0,int(now-self.started)),errors=self.total_errors,
                        recent_errors=list(reversed(self.errors))[:10],started=int(self.started))


def error_category(record):
    if record.exc_info and record.exc_info[1]:
        message=str(record.exc_info[1]).lower()
    elif record.name=="aiogram.dispatcher" and isinstance(record.msg,str):
        message=record.msg.lower()
    else:
        return ""
    for pattern,category in (
        ("message is not modified","unchanged"), ("query is too old","expired_callback"),
        ("query id is invalid","expired_callback"), ("can't parse entities","entities"),
        ("message to edit not found","missing_message"), ("too long","too_long"),
        ("button_data_invalid","button_data"), ("conflict","polling_conflict"),
        ("network error","network"), ("failed to fetch updates","polling_failed"),
    ):
        if pattern in message:
            return category
    return ""


class ErrorMonitorHandler(logging.Handler):
    def __init__(self,monitor):
        super().__init__(logging.ERROR)
        self.monitor=monitor

    def emit(self,record):
        kind=record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else record.levelname
        self.monitor.error(record.name,kind)
        # Railway receives only bounded metadata, never Telegram content or DB parameters.
        tb=record.exc_info[2] if record.exc_info else None
        where=caller=""
        while tb:
            if "/site-packages/" not in tb.tb_frame.f_code.co_filename:
                name=tb.tb_frame.f_code.co_name
                where=f"{name[:48]}:{tb.tb_lineno}"
                if name not in {"display","make_request","emit"}:
                    caller=where
            tb=tb.tb_next
        print("runtime error",record.name[:60],kind,error_category(record),caller if caller!=where else "",where,flush=True)

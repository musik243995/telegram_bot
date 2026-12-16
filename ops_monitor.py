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

    def snapshot(self):
        now=self.now()
        with self.lock:
            active=[v for v in self.activity.values() if max(v.values())>=now-300]
            return dict(active_5m=len(active),bot_5m=sum(v.get("bot",float("-inf"))>=now-300 for v in active),
                        web_5m=sum(v.get("web",float("-inf"))>=now-300 for v in active),
                        active_24h=sum(max(v.values())>=now-86400 for v in self.activity.values()),
                        uptime=max(0,int(now-self.started)),errors=self.total_errors,
                        recent_errors=list(reversed(self.errors))[:10],started=int(self.started))


class ErrorMonitorHandler(logging.Handler):
    def __init__(self,monitor):
        super().__init__(logging.ERROR)
        self.monitor=monitor

    def emit(self,record):
        kind=record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else record.levelname
        self.monitor.error(record.name,kind)

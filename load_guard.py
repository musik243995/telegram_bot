"""Process-local admission control. Only refuse work before a transaction starts."""
import asyncio
import threading
from functools import partial
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from time import monotonic, process_time

background = ContextVar("background_read", default=False)
hits = deque(maxlen=10000)
cpu = deque(maxlen=64)
readers = Counter()
workers = ThreadPoolExecutor(max_workers=7, thread_name_prefix="game-db")


class Admission:
    def __init__(self, slots=7, capacity=120, timeout=5):
        self.limit = slots
        self.capacity = capacity
        self.timeout = timeout
        self.active = self.waiting = self.rejected = 0
        self.slots = asyncio.Semaphore(slots)
        self.low = asyncio.Semaphore(2)

    async def run(self, fn, *args, **kwargs):
        low = background.get()
        if self.waiting >= (min(12, self.capacity) if low else self.capacity):
            self.rejected += 1
            raise TimeoutError("queue full")
        self.waiting += 1
        held_low = False
        try:
            if low:
                await asyncio.wait_for(self.low.acquire(), 1.5)
                held_low = True
            await asyncio.wait_for(self.slots.acquire(), self.timeout)
        except BaseException as exc:
            if held_low:
                self.low.release()
            if isinstance(exc, TimeoutError):
                self.rejected += 1
            raise
        finally:
            self.waiting -= 1

        self.active += 1
        def release(future):
            self.active -= 1
            self.slots.release()
            if held_low:
                self.low.release()
            if future is not None and not future.cancelled():
                future.exception()  # also consume errors after HTTP client disconnects

        try:
            future = asyncio.get_running_loop().run_in_executor(workers, copy_context().run, partial(fn,*args,**kwargs))
        except BaseException:
            release(None)
            raise
        # Cancelling a client does not cancel or repeat an already running SQL write.
        future.add_done_callback(release)
        return await asyncio.shield(future)


db = Admission()


def sample():
    now = monotonic()
    if not cpu or now - cpu[-1][0] >= 1:
        cpu.append((now, process_time()))
    hits.append(now)


def stats():
    now = monotonic()
    first = cpu[0] if cpu else (now, process_time())
    usage = max(0, process_time() - first[1]) / max(1, now - first[0])
    try:
        with open("/proc/self/status") as f:
            rss = round(int(next(s for s in f if s.startswith("VmRSS:")).split()[1])/1024)
    except (OSError, StopIteration):
        rss = None
    return dict(active=db.active, limit=db.limit, waiting=db.waiting, rejected=db.rejected,
                rps=round(sum(now-t < 10 for t in hits)/10, 1), ram=rss,
                cpu=round(usage*100, 1), busy=db.waiting>=8 or db.active>=db.limit)

writing = set()
crash_locks = [threading.Lock() for _ in range(32)]
serial_routes = {
    "/api/winter","/api/creator_promo",
    "/api/roll_sim","/api/save_sim","/api/sell_sim","/api/buy_phone","/api/exchange_sim_coins",
    "/api/market/list_sim","/api/market/buy_sim","/api/market/cancel_sim","/api/crash",
    "/api/open_case","/api/sell_item","/api/sell_items","/api/sell_all",
    "/api/battle_pass/claim","/api/battle_pass/claim_quest",
}

import asyncio
import threading
import unittest
from contextvars import ContextVar

from load_guard import Admission, background


class AdmissionTest(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_keeps_slot_until_completion(self):
        gate = Admission(slots=1, timeout=.08)
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        writes = []

        def transfer():
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            writes.append(1)

        task = asyncio.create_task(gate.run(transfer))
        try:
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            with self.assertRaises(TimeoutError):
                await gate.run(writes.append, 2)
            self.assertEqual(gate.active, 1)
        finally:
            release.set()
        self.assertEqual(await gate.run(list, writes), [1])
        self.assertEqual((gate.active, gate.waiting, gate.rejected), (0, 0, 1))

    async def test_background_limit_leaves_capacity_for_players(self):
        gate = Admission(slots=3, capacity=2)
        release = threading.Event()
        actor = ContextVar('actor')
        actor.set(42)
        token = background.set(True)
        tasks = [asyncio.create_task(gate.run(release.wait, 3)) for _ in range(3)]
        background.reset(token)
        try:
            for _ in range(100):
                if gate.active == 2 and gate.waiting == 1:
                    break
                await asyncio.sleep(.005)
            self.assertEqual((gate.active, gate.waiting), (2, 1))
            self.assertEqual(await asyncio.wait_for(gate.run(actor.get), 1), 42)
            self.assertFalse(await gate.run(background.get))
        finally:
            release.set()
            await asyncio.gather(*tasks)
        self.assertEqual((gate.active, gate.waiting), (0, 0))

    async def test_error_releases_slot(self):
        gate = Admission(slots=1)
        with self.assertRaises(ValueError):
            await gate.run(int, "invalid")
        self.assertEqual(await gate.run(int, "7"), 7)

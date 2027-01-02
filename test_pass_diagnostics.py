import asyncio
from contextlib import redirect_stdout
from io import StringIO
import logging
import unittest
from unittest.mock import patch

from aiogram.methods import SendMessage
from aiogram.types import MessageEntity
from ops_monitor import ErrorMonitorHandler, OpsMonitor
import control


class Diagnostics(unittest.TestCase):
    def test_private_message_does_not_reach_logs(self):
        output=StringIO()
        handler=ErrorMonitorHandler(OpsMonitor())
        with redirect_stdout(output):
            try:
                raise ValueError("can't parse entities: PRIVATE")
            except ValueError as exc:
                handler.emit(logging.LogRecord("aiogram.event",40,"",1,"PRIVATE",(),(type(exc),exc,exc.__traceback__)))
            handler.emit(logging.LogRecord("aiogram.dispatcher",40,"",1,"Failed to fetch updates PRIVATE",(),None))
        self.assertIn("entities",output.getvalue())
        self.assertIn("polling_failed",output.getvalue())
        self.assertNotIn("PRIVATE",output.getvalue())

    def test_compact_amounts_preserve_entity_offsets(self):
        async def send(bot,method):
            return method.text
        text="1 000 000 ¢ test"
        msg=SendMessage(chat_id=1,text=text,entities=[MessageEntity(type="bold",offset=12,length=4)])
        with patch.object(control,"enabled",return_value=False):
            self.assertEqual(asyncio.run(control.display(send,None,msg)),text)
            plain=msg.model_copy(update={"entities":None})
            self.assertEqual(asyncio.run(control.display(send,None,plain)),"1 млн ¢ test")

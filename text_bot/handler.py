"""
Text Bot Handler — processes incoming text messages and orchestrates responses.

Flow:
  1. Receive message from ЧтоCRM webhook
  2. Classify intent
  3. Check for opt-out
  4. Auto-reply or escalate
  5. Update deal status
  6. Trigger cascade if needed
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional

from middleware.database import deal_repo, message_repo
from middleware.models import Deal, DealStatus, MessageRecord
from middleware.classifier import text_classifier, TextIntent
from middleware.whatcrm import whatcrm_client, WhatCRMMessage
from .cascade import cascade_manager
from .channel_router import channel_router

logger = logging.getLogger(__name__)


@dataclass
class IncomingMessage:
    """Parsed incoming message."""
    phone: str
    text: str
    channel: str
    message_id: Optional[str] = None
    timestamp: float = 0.0


class TextBotHandler:
    """
    Handles incoming text messages from ЧтоCRM.

    Processes the message, classifies intent, auto-replies,
    updates deals, and manages cascades.
    """

    def __init__(self):
        self._processed_ids: set[str] = set()  # Dedup by message_id

    async def handle(self, msg: IncomingMessage):
        """
        Process an incoming text message.

        Args:
            msg: The parsed incoming message
        """
        # Dedup check
        if msg.message_id and msg.message_id in self._processed_ids:
            logger.debug("Duplicate message: %s", msg.message_id)
            return

        if msg.message_id:
            self._processed_ids.add(msg.message_id)
            # Keep set from growing unbounded
            if len(self._processed_ids) > 10000:
                self._processed_ids = set(list(self._processed_ids)[-5000:])

        logger.info("Incoming message from %s via %s: %s",
                     msg.phone, msg.channel, msg.text[:100])

        # 1. Classify intent
        classification = text_classifier.classify(msg.text)
        logger.info("Classified as: %s (confidence: %.2f)",
                     classification.intent.value, classification.confidence)

        # 2. Find or create deal
        deal = deal_repo.get_by_phone(msg.phone)
        if not deal:
            deal = Deal(
                phone=msg.phone,
                source="message",
                status=DealStatus.NEW.value,
            )
            deal.id = deal_repo.create(deal)

        # 3. Record the message
        record = MessageRecord(
            deal_id=deal.id,
            channel=msg.channel,
            direction="inbound",
            phone=msg.phone,
            text=msg.text,
            sent_at=msg.timestamp or time.time(),
        )
        message_repo.create(record)

        # 4. Check for opt-out
        if cascade_manager.check_opt_out(deal.id, msg.text):
            logger.info("Customer opted out: %s", msg.phone)
            # Still send a polite farewell
            await self._send_reply(msg.phone, "Понимаю, больше не буду беспокоить. Хорошего дня! 🙂", msg.channel)
            return

        # 5. Handle by intent
        if classification.suggested_action == "auto_reply" and classification.confidence >= 0.4:
            reply_text = text_classifier.get_auto_reply(classification.intent)
            await self._send_reply(msg.phone, reply_text, msg.channel)

        elif classification.suggested_action == "schedule":
            # Customer wants to book an appointment
            deal.status = DealStatus.APPOINTMENT_SET.value
            deal_repo.update(deal)
            cascade_manager.stop_cascade(deal.id, "appointment")
            reply = "Отлично! Записываю. Наш специалист свяжется для подтверждения времени. 📅"
            await self._send_reply(msg.phone, reply, msg.channel)

        elif classification.suggested_action == "callback":
            deal.status = DealStatus.CALLBACK_SCHEDULED.value
            deal_repo.update(deal)
            reply = "Хорошо, перезвоним! Укажите удобное время: утро / день / вечер?"
            await self._send_reply(msg.phone, reply, msg.channel)

        elif classification.suggested_action == "escalate":
            # Escalate to human — for now, send a holding message
            reply = "Спасибо за сообщение! Передам специалисту — он ответит в ближайшее время."
            await self._send_reply(msg.phone, reply, msg.channel)
            # TODO: Notify operator via Bitrix24 / Telegram

        # 6. Update deal with latest interaction
        deal.notes = f"Last msg: {msg.text[:100]}"
        deal_repo.update(deal)

    async def _send_reply(self, phone: str, text: str, channel: str):
        """Send a reply message."""
        msg = WhatCRMMessage(
            phone=phone,
            text=text,
            channel=channel,
        )
        msg_id = await whatcrm_client.send_message(msg)

        # Record outbound message
        record = MessageRecord(
            channel=channel,
            direction="outbound",
            phone=phone,
            text=text,
            sent_at=time.time(),
        )
        message_repo.create(record)


# Singleton
text_bot_handler = TextBotHandler()

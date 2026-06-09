"""
Cascade Delivery — automated message sequence for deal follow-up.

After a call (or when a new deal is created), the cascade system
sends a series of messages across channels (MAX / Telegram) to
nurture the lead.

Cascade steps:
  1. Immediately: Summary message (call result / intro)
  2. +2 hours: Follow-up message with offer details
  3. +24 hours: Reminder with urgency
  4. +48 hours: Last chance / alternative offer

Each step respects:
  - Channel routing (DEF-code: МТС → MAX, others → Telegram)
  - Opt-out detection (stop sending if customer says "нет")
  - Deal status changes (stop cascade if appointment booked)
"""

import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from middleware.database import deal_repo, message_repo, def_code_repo
from middleware.models import Deal, DealStatus, MessageRecord
from middleware.whatcrm import whatcrm_client, WhatCRMMessage, determine_channel
from middleware.classifier import text_classifier, TextIntent

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
CASCADE_ENABLED = os.getenv("CASCADE_ENABLED", "true").lower() == "true"
CASCADE_STEP_INTERVALS = [
    0,           # Step 0: Immediately
    7200,        # Step 1: +2 hours
    86400,       # Step 2: +24 hours
    172800,      # Step 3: +48 hours
]

MAX_CASCADE_STEPS = len(CASCADE_STEP_INTERVALS)


class CascadeStatus(Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    OPTED_OUT = "opted_out"


@dataclass
class CascadeState:
    """State of a cascade for a specific deal."""
    deal_id: int
    phone: str
    current_step: int = 0
    status: CascadeStatus = CascadeStatus.ACTIVE
    started_at: float = field(default_factory=time.time)
    next_step_at: float = 0.0
    channel: str = "max"


# ---------------------------------------------------------------------------
# Message templates
# ---------------------------------------------------------------------------
CASCADE_TEMPLATES = {
    # After cold call — appointment not reached
    "cold_call_no_answer": [
        "Здравствуйте! Это Женя из Про Климат. Звонили по поводу кондиционеров — сейчас сезон скидок до 20%! 🎁",
        "Напоминаю — бесплатный замер и рассрочка до 12 месяцев. Хотите записаться?",
        "Последний шанс: скидка 15% действует до конца месяца. Запишитесь на замер — это бесплатно!",
        "Понимаю, что сейчас не время. Наш каталог: proklimat-vlk.ru. Обращайтесь, когда будете готовы! 🙂",
    ],
    # After call with interest — follow-up
    "cold_call_interest": [
        "Спасибо за интерес! Вот наши лучшие предложения: Daikin от 35 000, Mitsubishi от 40 000, установка включена. 📋",
        "Кстати, добавили рассрочку 0% на 12 месяцев. Хотите расчёт для вашей площади?",
        "Запись на замер закрывается через 3 дня — успейте закрепить скидку!",
        "Если есть вопросы — просто ответьте на это сообщение. Мы на связи! 😊",
    ],
    # After follow-up call
    "follow_up": [
        "Напомним — за вами закреплена скидка 15%. Действует ещё неделю! ⏰",
        "Скидка скоро сгорит. Запишитесь на замер — это бесплатно и без обязательств.",
        "Последнее предложение: скидка 15% + бесплатная диагностика при установке. Согласны?",
        "Понимаю. Если решите позже — мы всегда на связи. Хорошего дня! 🙂",
    ],
    # Appointment confirmation
    "confirmation": [
        "Подтверждаем встречу завтра. Наш специалист приедет в назначенное время. Будем ждать! 🤝",
        "Напоминаем о встрече завтра. Если нужно перенести — просто напишите.",
        "Встреча через час! Готовы? Если что-то изменилось — сообщите.",
    ],
}


class CascadeManager:
    """
    Manages cascade delivery sequences for deals.

    Creates, tracks, and processes message cascades.
    Respects opt-outs and deal status changes.
    """

    def __init__(self):
        self._cascades: dict[int, CascadeState] = {}  # deal_id → state

    def start_cascade(self, deal: Deal, template_key: str = "cold_call_no_answer"):
        """Start a cascade for a deal."""
        channel = determine_channel(deal.phone)
        state = CascadeState(
            deal_id=deal.id,
            phone=deal.phone,
            channel=channel,
            next_step_at=time.time(),  # Start immediately
        )
        self._cascades[deal.id] = state
        logger.info("Cascade started for deal %d (%s) via %s",
                     deal.id, deal.phone, channel)

    def stop_cascade(self, deal_id: int, reason: str = "manual"):
        """Stop a cascade for a deal."""
        if deal_id in self._cascades:
            self._cascades[deal_id].status = CascadeStatus.COMPLETED
            logger.info("Cascade stopped for deal %d: %s", deal_id, reason)

    def opt_out(self, deal_id: int):
        """Mark a cascade as opted out (customer said stop)."""
        if deal_id in self._cascades:
            self._cascades[deal_id].status = CascadeStatus.OPTED_OUT
            logger.info("Cascade opted out for deal %d", deal_id)

    async def process_due(self) -> int:
        """
        Process all cascade steps that are due.

        Returns the number of messages sent.
        """
        if not CASCADE_ENABLED:
            return 0

        now = time.time()
        sent_count = 0

        for deal_id, state in list(self._cascades.items()):
            # Skip non-active cascades
            if state.status != CascadeStatus.ACTIVE:
                continue

            # Check if next step is due
            if now < state.next_step_at:
                continue

            # Check deal status — stop if appointment booked or deal closed
            deal = deal_repo.get_by_id(deal_id)
            if not deal:
                self.stop_cascade(deal_id, "deal_not_found")
                continue

            if deal.status in (DealStatus.APPOINTMENT_SET.value,
                               DealStatus.CLOSED_WON.value):
                self.stop_cascade(deal_id, "appointment_set")
                continue

            # Determine template key
            template_key = self._get_template_key(deal, state)
            templates = CASCADE_TEMPLATES.get(template_key, [])

            # Send current step message
            if state.current_step < len(templates):
                text = templates[state.current_step]
                msg = WhatCRMMessage(
                    phone=state.phone,
                    text=text,
                    channel=state.channel,
                )
                msg_id = await whatcrm_client.send_message(msg)

                # Record the message
                record = MessageRecord(
                    deal_id=deal_id,
                    channel=state.channel,
                    direction="outbound",
                    phone=state.phone,
                    text=text,
                    cascade_step=state.current_step,
                    sent_at=now,
                )
                message_repo.create(record)

                sent_count += 1
                logger.info("Cascade step %d sent to %s via %s",
                            state.current_step, state.phone, state.channel)

            # Advance to next step
            state.current_step += 1
            if state.current_step >= MAX_CASCADE_STEPS:
                state.status = CascadeStatus.COMPLETED
                logger.info("Cascade completed for deal %d", deal_id)
            else:
                interval = CASCADE_STEP_INTERVALS[
                    min(state.current_step, len(CASCADE_STEP_INTERVALS) - 1)
                ]
                state.next_step_at = now + interval

        return sent_count

    def check_opt_out(self, deal_id: int, text: str) -> bool:
        """
        Check if a customer message is an opt-out.

        Returns True if the message indicates the customer wants to stop
        receiving messages.
        """
        result = text_classifier.classify(text)
        if result.intent == TextIntent.REFUSAL:
            self.opt_out(deal_id)
            return True
        return False

    @staticmethod
    def _get_template_key(deal: Deal, state: CascadeState) -> str:
        """Determine which template set to use."""
        if deal.scenario == "cold_call":
            if deal.last_call_outcome in ("callback", "busy"):
                return "cold_call_interest"
            return "cold_call_no_answer"
        elif deal.scenario == "follow_up":
            return "follow_up"
        elif deal.scenario == "confirmation":
            return "confirmation"
        return "cold_call_no_answer"

    @property
    def active_cascade_count(self) -> int:
        return sum(1 for s in self._cascades.values()
                   if s.status == CascadeStatus.ACTIVE)

    @property
    def stats(self) -> dict:
        status_counts = {}
        for state in self._cascades.values():
            status = state.status.value
            status_counts[status] = status_counts.get(status, 0) + 1
        return {
            "total": len(self._cascades),
            "by_status": status_counts,
        }


# Singleton
cascade_manager = CascadeManager()

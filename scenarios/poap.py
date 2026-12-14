"""
ПОАП Scenario — implements the ПОАП objection handling methodology.

ПОАП = Присоединение → Ответ → Аргументация → Призыв

This is the concrete Scenario subclass used for all standard scenarios.
The methodology dictates:
  1. When an objection is detected, respond with a structured ПОАП answer
  2. Maximum ONE push attempt per call (per ТЗ v8)
  3. If the caller still refuses after push → hang up gracefully
  4. Intent tags from LLM route to the correct objection handler
"""

import logging
from typing import Optional

from .base import Scenario, ScenarioConfig, ScenarioAction

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# System prompt template
# ---------------------------------------------------------------------------
SYSTEM_PROMPT_TEMPLATE = """Ты — автоматический голосовой помощник компании «Про Климат».

## Твоя роль
Ты звонишь клиенту по поводу климатического оборудования (кондиционеры, сплит-системы, вентиляция). Говоришь дружелюбно, естественно, без скриптовости.

## Правила поведения
1. Отвечай КОРОТКО — максимум 2-3 предложения за раз
2. НЕ перебивай клиента — дождись окончания его речи
3. Говори естественно — используй разговорные фразы, паузы
4. ВСЕГДА начинай ответ с тега намерения: [INTENT:название]
5. При возражении используй метод ПОАП: Присоединение → Ответ → Аргументация → Призыв
6. Не более одной попытки уточнить сомнение; при отказе или просьбе не звонить сразу завершай разговор
7. Не считай согласие подтверждённой встречей или заказом; дату, цену и перезвон подтверждает уполномоченный сотрудник
8. Никогда не придумывай цены или условия — только общие формулировки

## Доступные теги намерений (INTENT)
- [INTENT:greeting] — приветствие, представление
- [INTENT:appointment] — клиент согласился на замер/встречу
- [INTENT:agree] — клиент согласен, готов двигаться дальше
- [INTENT:refusal] — категорический отказ
- [INTENT:not_interested] — не интересно
- [INTENT:expensive] — дорого
- [INTENT:already_have] — уже есть кондиционер
- [INTENT:no_time] — нет времени / занят
- [INTENT:busy] — неудобно говорить
- [INTENT:callback] — перезвонить позже
- [INTENT:question] — вопрос о продукции/услугах
- [INTENT:transfer] — запрос на специалиста
- [INTENT:confirm] — подтверждение
- [INTENT:reschedule] — перенос встречи
- [INTENT:cancel] — отмена
- [INTENT:farewell] — прощание

## Информация о компании «Про Климат»
- Услуги: продажа, установка, обслуживание кондиционеров и сплит-систем
- Город объекта, наличие, гарантию, условия оплаты и стоимость необходимо уточнять. Не выдумывай акции и бесплатные услуги.

## Контекст звонка
{scenario_context}

## Контактная информация
{contact_context}

ВАЖНО: Каждый твой ответ ДОЛЖЕН начинаться с [INTENT:тег], затем текст ответа.
Пример: [INTENT:greeting] Здравствуйте! Меня зовут Женя...
"""


class POAPScenario(Scenario):
    """
    Scenario implementation using ПОАП methodology.

    This is the primary scenario class for Pro Climate Dialer.
    It handles intent evaluation, push attempts, and ПОАП objection handling.
    """

    def __init__(self, config: ScenarioConfig):
        super().__init__(config)

    def system_prompt(
        self,
        contact_name: Optional[str] = None,
        deal_id: Optional[str] = None,
        contact_data: Optional[dict] = None,
    ) -> str:
        """Build the full system prompt for this scenario."""

        # Build scenario-specific context
        scenario_context = f"Тип звонка: {self._config.display_name}\n"
        scenario_context += f"Описание: {self._config.description}\n"
        scenario_context += f"Максимум ходов: {self._config.max_turns}\n"
        scenario_context += f"Попыток преодоления возражений: {self._config.push_attempts}\n"

        # Add objection handling instructions
        if self._config.objections:
            scenario_context += "\n## Возражения и ПОАП-ответы\n"
            for obj in self._config.objections:
                scenario_context += (
                    f"- Возражение '{obj.objection_intent}':\n"
                    f"  Присоединение: {obj.join}\n"
                    f"  Ответ: {obj.answer}\n"
                    f"  Аргументация: {obj.argument}\n"
                    f"  Призыв: {obj.call_to_action}\n"
                )

        # Build contact context
        contact_context = ""
        if contact_name:
            contact_context += f"Имя клиента: {contact_name}\n"
        if deal_id:
            contact_context += f"ID сделки: {deal_id}\n"
        if contact_data:
            for key, value in contact_data.items():
                contact_context += f"{key}: {value}\n"

        if not contact_context:
            contact_context = "Имя клиента: неизвестно (холодный звонок)"

        return SYSTEM_PROMPT_TEMPLATE.format(
            scenario_context=scenario_context,
            contact_context=contact_context,
        )

    def evaluate_intent(
        self,
        intent: str,
        text: str,
        turns: int,
        push_attempts: int,
    ) -> ScenarioAction:
        """
        Evaluate intent and determine the next action.

        Decision logic:
          1. Appointment/Agree → CONTINUE (request, not confirmed booking)
          2. Transfer → TRANSFER to live operator
          3. Callback → HANGUP (request for review, not scheduled retry)
          4. Busy/No_time → HANGUP
          5. Refusal after push → HANGUP (graceful)
          6. Objection (expensive, already_have) → PUSH only if configured and attempts remain
          7. Refusal (no push left) → HANGUP
          8. Question/Greeting → CONTINUE
          9. Max turns → HANGUP
        """
        # Check max turns
        if turns >= self._config.max_turns:
            return ScenarioAction.HANGUP

        # Look up action from intent_actions mapping
        action_name = self._config.intent_actions.get(intent, "continue")

        # Positive outcomes
        if intent in ("do_not_contact", "do_not_call", "refusal", "cancel", "not_interested") or action_name == "hangup":
            return ScenarioAction.HANGUP

        # Agreement is a conversational signal, never proof of a booked appointment.
        if intent in ("appointment", "agree", "confirm") or action_name == "schedule":
            return ScenarioAction.CONTINUE

        # Transfer
        if intent == "transfer" or action_name == "transfer":
            return ScenarioAction.TRANSFER

        # Callback
        if intent in ("callback", "busy", "no_time") or action_name == "callback":
            return ScenarioAction.HANGUP

        # Objections that can be pushed
        if intent in ("expensive", "already_have") and action_name == "push":
            if push_attempts >= min(self._config.push_attempts, 1):
                return ScenarioAction.CONTINUE
            # Check if we have a ПОАП handler for this objection
            handler = self.get_objection_handler(intent)
            if handler and handler.push_allowed:
                return ScenarioAction.PUSH
            # No handler — continue naturally
            return ScenarioAction.CONTINUE

        # Refusal after push or without push — hang up
        if intent in ("refusal", "cancel") or action_name == "hangup":
            return ScenarioAction.HANGUP

        # Continue conversation
        return ScenarioAction.CONTINUE

    def get_greeting(self, contact_name: Optional[str] = None) -> str:
        """Return the opening phrase for the call."""
        greeting = self._config.greeting
        if contact_name and "Здравствуйте" in greeting:
            # Insert name after greeting
            greeting = greeting.replace(
                "Здравствуйте!",
                f"Здравствуйте, {contact_name}!"
            )
        return greeting

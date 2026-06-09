"""
Scenario Engine — loads YAML scenarios and routes intents.

Responsibilities:
  - Load scenario definitions from YAML files in config/scenarios/
  - Parse YAML into ScenarioConfig + Scenario instances
  - Build system prompts with scenario context
  - Evaluate intents and return actions
  - Manage ПОАП objection handling
"""

import logging
import os
from typing import Optional

import yaml

from .base import Scenario, ScenarioConfig, ScenarioAction, ObjectionHandler
from .poap import POAPScenario

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Scenario directory
# ---------------------------------------------------------------------------
SCENARIOS_DIR = os.getenv("SCENARIOS_DIR", os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "config", "scenarios"
))


class ScenarioEngine:
    """
    Central engine for scenario management.

    Loads all YAML scenario files at startup and provides:
      - load(name): Get a scenario by name
      - build_system_prompt(): Build the LLM system prompt
      - evaluate(): Evaluate an intent and return an action
    """

    def __init__(self, scenarios_dir: Optional[str] = None):
        self._scenarios_dir = scenarios_dir or SCENARIOS_DIR
        self._scenarios: dict[str, Scenario] = {}
        self._load_all()

    def _load_all(self):
        """Load all YAML scenario files from the scenarios directory."""
        if not os.path.isdir(self._scenarios_dir):
            logger.warning("Scenarios directory not found: %s", self._scenarios_dir)
            # Create default scenarios in memory
            self._create_defaults()
            return

        for filename in os.listdir(self._scenarios_dir):
            if not filename.endswith((".yaml", ".yml")):
                continue
            filepath = os.path.join(self._scenarios_dir, filename)
            try:
                self._load_yaml(filepath)
            except Exception:
                logger.exception("Error loading scenario: %s", filepath)

        if not self._scenarios:
            logger.warning("No scenarios loaded from %s, using defaults",
                           self._scenarios_dir)
            self._create_defaults()

        logger.info("Loaded %d scenarios: %s",
                     len(self._scenarios), list(self._scenarios.keys()))

    def _load_yaml(self, filepath: str):
        """Parse a YAML scenario file into a Scenario instance."""
        with open(filepath, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        if not data or "name" not in data:
            logger.warning("Invalid scenario file (missing 'name'): %s", filepath)
            return

        config = ScenarioConfig(
            name=data["name"],
            display_name=data.get("display_name", data["name"]),
            description=data.get("description", ""),
            voice=data.get("voice", "jane"),
            emotion=data.get("emotion", "cheerful"),
            max_turns=data.get("max_turns", 20),
            max_duration_s=data.get("max_duration_s", 180),
            push_attempts=data.get("push_attempts", 1),
            greeting=data.get("greeting", ""),
            reprompt_phrase=data.get("reprompt_phrase", ""),
            farewell_positive=data.get("farewell_positive", ""),
            farewell_negative=data.get("farewell_negative", ""),
            transfer_phrase=data.get("transfer_phrase", ""),
            system_prompt_template=data.get("system_prompt_template", ""),
            intent_actions=data.get("intent_actions", {}),
            keywords=data.get("keywords", {}),
        )

        # Parse objections (ПОАП)
        objections_data = data.get("objections", [])
        for obj_data in objections_data:
            handler = ObjectionHandler(
                objection_intent=obj_data.get("intent", ""),
                join=obj_data.get("join", ""),
                answer=obj_data.get("answer", ""),
                argument=obj_data.get("argument", ""),
                call_to_action=obj_data.get("call_to_action", ""),
                push_allowed=obj_data.get("push_allowed", True),
            )
            config.objections.append(handler)

        # Create POAPScenario instance
        scenario = POAPScenario(config)
        self._scenarios[config.name] = scenario
        logger.debug("Loaded scenario: %s", config.name)

    def _create_defaults(self):
        """Create default scenarios when no YAML files are available."""
        # Cold call scenario
        cold_call = ScenarioConfig(
            name="cold_call",
            display_name="Холодный звонок",
            description="Холодный обзвон базы клиентов с предложением климатического оборудования",
            voice="jane",
            emotion="cheerful",
            max_turns=20,
            max_duration_s=180,
            push_attempts=1,
            greeting="Здравствуйте! Меня зовут Женя, компания Про Климат. Вас беспокою по поводу специальных условий на климатическое оборудование. Удобно говорить?",
            reprompt_phrase="Вас не слышно. Вы ещё на линии?",
            farewell_positive="Отлично! Наш специалист свяжется с вами для подтверждения. До свидания!",
            farewell_negative="Понимаю, спасибо за ваше время. Хорошего дня!",
            transfer_phrase="Соединяю со специалистом, он поможет подробнее.",
            system_prompt_template="",
            intent_actions={
                "appointment": "schedule",
                "refusal": "hangup",
                "busy": "callback",
                "not_interested": "push",
                "expensive": "push",
                "already_have": "push",
                "no_time": "callback",
                "callback": "callback",
                "transfer": "transfer",
                "question": "continue",
                "agree": "schedule",
            },
            keywords={
                "appointment": ["записать", "приехать", "встретить", "замер", "установить"],
                "refusal": ["нет", "не нужно", "не интересно", "отказываюсь"],
                "expensive": ["дорого", "стоимость", "цена", "бюджет"],
                "already_have": ["уже есть", "установлено", "кондиционер есть"],
                "busy": ["занят", "неудобно", "перезвоните"],
                "callback": ["перезвонить", "позже", "другое время"],
            },
            objections=[
                ObjectionHandler(
                    objection_intent="expensive",
                    join="Понимаю, стоимость — важный фактор.",
                    answer="При этом мы предлагаем рассрочку до 12 месяцев и сезонную скидку до 20%.",
                    argument="Наши клиенты в среднем окупают установку за 2 сезона за счёт экономии на ремонте.",
                    call_to_action="Давайте я запишу вас на бесплатный замер — специалист приедет и рассчитает точную стоимость?",
                ),
                ObjectionHandler(
                    objection_intent="already_have",
                    join="Отлично, что у вас уже есть кондиционер!",
                    answer="А вы знаете, что специалисты рекомендуют обслуживание минимум раз в 2 года?",
                    argument="Без своевременного обслуживания срок службы сокращается в 2 раза, а расход электричества растёт на 30%.",
                    call_to_action="Могу записать вас на бесплатную диагностику — мастер проверит состояние оборудования?",
                ),
                ObjectionHandler(
                    objection_intent="not_interested",
                    join="Понимаю, сейчас может быть не самый подходящий момент.",
                    answer="Но хочу отметить — сейчас сезон скидок, такие цены не будут осенью.",
                    argument="Наши клиенты в Приморье уже сэкономили в среднем 40 000 рублей на установке.",
                    call_to_action="Могу просто отправить вам каталог с ценами на мессенджер — без обязательств?",
                ),
                ObjectionHandler(
                    objection_intent="no_time",
                    join="Конечно, ценю ваше время!",
                    answer="Займу буквально 30 секунд.",
                    argument="У нас сейчас акция — бесплатный замер и скидка 15% при установке до конца месяца.",
                    call_to_action="Когда вам удобнее перезвонить — сегодня вечером или завтра утром?",
                ),
            ],
        )
        self._scenarios["cold_call"] = POAPScenario(cold_call)

        # Follow-up scenario
        follow_up = ScenarioConfig(
            name="follow_up",
            display_name="Дожим (Follow-up)",
            description="Повторный звонок клиентам, которые ранее интересовались",
            voice="jane",
            emotion="cheerful",
            max_turns=15,
            max_duration_s=120,
            push_attempts=1,
            greeting="Здравствуйте! Это Женя из Про Климат. Вы ранее интересовались нашим оборудованием, звоню узнать — есть ли вопросы?",
            reprompt_phrase="Вас не слышно. Вы ещё на линии?",
            farewell_positive="Отлично, договорились! До встречи!",
            farewell_negative="Понимаю. Если что — мы всегда на связи. Хорошего дня!",
            transfer_phrase="Переключаю на специалиста, он ответит на все вопросы.",
            system_prompt_template="",
            intent_actions={
                "appointment": "schedule",
                "refusal": "hangup",
                "busy": "callback",
                "question": "continue",
                "callback": "callback",
                "transfer": "transfer",
                "agree": "schedule",
            },
            keywords={
                "appointment": ["записать", "приехать", "встретить"],
                "refusal": ["нет", "не нужно", "передумал"],
                "question": ["сколько", "как", "когда", "какой"],
                "callback": ["перезвонить", "позже"],
            },
            objections=[
                ObjectionHandler(
                    objection_intent="refusal",
                    join="Понимаю, решение может занять время.",
                    answer="Хочу напомнить — за вами закреплена скидка 15%, она действует ещё неделю.",
                    argument="Это реальная экономия — от 10 000 рублей на стандартной установке.",
                    call_to_action="Могу продлить скидку ещё на неделю, если вам нужно больше времени?",
                ),
            ],
        )
        self._scenarios["follow_up"] = POAPScenario(follow_up)

        # Confirmation scenario
        confirmation = ScenarioConfig(
            name="confirmation",
            display_name="Подтверждение встречи",
            description="Звонок для подтверждения назначенной встречи / замера",
            voice="jane",
            emotion="friendly",
            max_turns=8,
            max_duration_s=60,
            push_attempts=0,
            greeting="Здравствуйте! Это Женя, Про Климат. Звоню подтвердить нашу встречу на завтра. Вы готовы?",
            reprompt_phrase="Вас не слышно. Подскажите, вы на линии?",
            farewell_positive="Отлично, до завтра!",
            farewell_negative="Жаль. Перенесём на другое время — наш специалист свяжется с вами.",
            transfer_phrase="Переключаю на специалиста для уточнения деталей.",
            system_prompt_template="",
            intent_actions={
                "confirm": "schedule",
                "reschedule": "callback",
                "cancel": "hangup",
                "question": "continue",
                "transfer": "transfer",
            },
            keywords={
                "confirm": ["да", "подтверждаю", "конечно", "приду", "жду"],
                "reschedule": ["перенести", "другое время", "не могу"],
                "cancel": ["отмена", "не нужно", "отказ"],
            },
            objections=[],
        )
        self._scenarios["confirmation"] = POAPScenario(confirmation)

        logger.info("Created %d default scenarios", len(self._scenarios))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def load(self, name: str) -> Scenario:
        """Load a scenario by name. Raises KeyError if not found."""
        if name not in self._scenarios:
            logger.warning("Scenario '%s' not found, using 'cold_call'", name)
            name = "cold_call"
        return self._scenarios[name]

    def list_scenarios(self) -> list[str]:
        """List all available scenario names."""
        return list(self._scenarios.keys())

    def build_system_prompt(
        self,
        scenario: Scenario,
        contact_name: Optional[str] = None,
        deal_id: Optional[str] = None,
        contact_data: Optional[dict] = None,
    ) -> str:
        """Build the full system prompt for the LLM."""
        return scenario.system_prompt(
            contact_name=contact_name,
            deal_id=deal_id,
            contact_data=contact_data,
        )

    def evaluate(
        self,
        intent_result,
        turns: int,
        push_attempts: int,
    ) -> ScenarioAction:
        """
        Evaluate an intent result and return the action to take.

        Args:
            intent_result: IntentResult from realtime_client
            turns: Current turn count
            push_attempts: Number of push attempts used so far

        Returns:
            ScenarioAction to execute
        """
        # Find the active scenario
        # For now, default to cold_call; in production this would be
        # tracked per call
        scenario_name = "cold_call"
        scenario = self._scenarios.get(scenario_name)
        if not scenario:
            return ScenarioAction.CONTINUE

        action = scenario.evaluate_intent(
            intent=intent_result.intent,
            text=intent_result.text,
            turns=turns,
            push_attempts=push_attempts,
        )
        return action

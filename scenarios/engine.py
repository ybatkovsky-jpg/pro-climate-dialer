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
        """Conservative fallback; never offer unapproved financial terms."""
        for name, display, turns, duration in (
            ("cold_call", "Первичный звонок", 20, 180),
            ("follow_up", "Повторный контакт", 15, 120),
            ("confirmation", "Уточнение встречи", 8, 60),
        ):
            config = ScenarioConfig(
                name=name, display_name=display,
                description="Уточнение потребности без неподтверждённых обязательств",
                max_turns=turns, max_duration_s=duration, push_attempts=0,
                greeting="Здравствуйте! Это автоматический помощник компании Про Климат. Вам удобно говорить?",
                farewell_positive="Спасибо за разговор. До свидания!",
                farewell_negative="Спасибо за ваше время. До свидания!",
                transfer_phrase="Попробую соединить со специалистом.",
                intent_actions={"refusal": "hangup", "not_interested": "hangup",
                                "cancel": "hangup", "busy": "hangup",
                                "callback": "hangup", "transfer": "transfer"},
            )
            self._scenarios[name] = POAPScenario(config)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def load(self, name: str) -> Scenario:
        """Load a scenario by name. Raises KeyError if not found."""
        # A misspelled scenario must not silently change the purpose of a call.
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
        *,
        scenario_name: str,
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
        scenario = self.load(scenario_name)

        action = scenario.evaluate_intent(
            intent=intent_result.intent,
            text=intent_result.text,
            turns=turns,
            push_attempts=push_attempts,
        )
        return action

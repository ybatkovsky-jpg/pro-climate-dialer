"""
Base Scenario — abstract base class for call scenarios.

All scenarios inherit from Scenario and implement:
  - system_prompt(): Build the system prompt for the LLM
  - evaluate_intent(): Decide what action to take based on intent
  - get_greeting(): Return the opening phrase for the call

Scenarios are loaded from YAML files and parsed into Scenario instances.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class ScenarioAction(Enum):
    """Actions that can be taken after evaluating an intent."""
    CONTINUE = "continue"        # Normal conversation flow
    PUSH = "push"                # ПОАП: push (attempt at overcoming objection)
    REPROMPT = "reprompt"        # Re-ask the question (caller silent / unclear)
    HANGUP = "hangup"            # End the call gracefully
    TRANSFER = "transfer"        # Transfer to live operator
    SCHEDULE = "schedule"        # Appointment scheduled successfully
    CALLBACK = "callback"        # Schedule a callback


@dataclass
class ObjectionHandler:
    """
    Handler for a specific objection type in ПОАП methodology.

    ПОАП: Присоединение → Ответ → Аргументация → Призыв
    Each objection has a prepared response following this structure.
    """
    objection_intent: str          # e.g. "expensive", "no_time", "already_have"
    join: str                      # Присоединение — acknowledge the concern
    answer: str                    # Ответ — address the concern
    argument: str                  # Аргументация — provide supporting evidence
    call_to_action: str            # Призыв — propose next step
    push_allowed: bool = True      # Whether a push attempt is allowed for this objection


@dataclass
class ScenarioConfig:
    """Configuration loaded from YAML scenario file."""
    name: str = ""
    display_name: str = ""
    description: str = ""
    voice: str = "jane"
    emotion: str = "cheerful"
    max_turns: int = 20
    max_duration_s: int = 180
    push_attempts: int = 1         # ПОАП: max push attempts (default 1)
    greeting: str = ""
    reprompt_phrase: str = ""
    farewell_positive: str = ""
    farewell_negative: str = ""
    transfer_phrase: str = ""
    system_prompt_template: str = ""
    objections: list[ObjectionHandler] = field(default_factory=list)
    intent_actions: dict[str, str] = field(default_factory=dict)
    # e.g. {"appointment": "schedule", "refusal": "hangup", "busy": "callback"}
    keywords: dict[str, list[str]] = field(default_factory=dict)
    # e.g. {"appointment": ["записать", "приехать", "встретить"], ...}


class Scenario(ABC):
    """
    Abstract base class for call scenarios.

    Provides the interface and common logic for all scenarios.
    Subclasses may override methods for scenario-specific behavior.
    """

    def __init__(self, config: ScenarioConfig):
        self._config = config

    @property
    def config(self) -> ScenarioConfig:
        return self._config

    @property
    def name(self) -> str:
        return self._config.name

    @property
    def display_name(self) -> str:
        return self._config.display_name

    @property
    def voice(self) -> str:
        return self._config.voice

    @property
    def emotion(self) -> str:
        return self._config.emotion

    @property
    def objections(self) -> list[ObjectionHandler]:
        return self._config.objections

    @abstractmethod
    def system_prompt(
        self,
        contact_name: Optional[str] = None,
        deal_id: Optional[str] = None,
        contact_data: Optional[dict] = None,
    ) -> str:
        """Build the full system prompt for this scenario."""
        ...

    @abstractmethod
    def evaluate_intent(
        self,
        intent: str,
        text: str,
        turns: int,
        push_attempts: int,
    ) -> ScenarioAction:
        """
        Evaluate the detected intent and decide what action to take.

        Args:
            intent: The intent tag (e.g., "appointment", "refusal", "expensive")
            text: The full LLM response text (after intent tag)
            turns: Current conversation turn count
            push_attempts: Number of push attempts already used

        Returns:
            ScenarioAction indicating what to do next
        """
        ...

    @abstractmethod
    def get_greeting(self, contact_name: Optional[str] = None) -> str:
        """Return the opening phrase for the call."""
        ...

    def get_reprompt(self) -> str:
        """Return a reprompt phrase when caller is silent."""
        return self._config.reprompt_phrase or "Вас не слышно. Вы ещё на линии?"

    def get_farewell(self, positive: bool = True) -> str:
        """Return a farewell phrase."""
        if positive:
            return self._config.farewell_positive or "Отлично! До свидания!"
        return self._config.farewell_negative or "Понимаю. Хорошего дня!"

    def get_transfer_phrase(self) -> str:
        """Return a phrase before transferring to operator."""
        return self._config.transfer_phrase or "Соединяю со специалистом."

    def get_objection_handler(self, intent: str) -> Optional[ObjectionHandler]:
        """Find an objection handler for the given intent."""
        for obj in self._config.objections:
            if obj.objection_intent == intent:
                return obj
        return None

    def build_push_prompt(self, intent: str) -> Optional[str]:
        """
        Build a ПОАП push prompt for the given objection intent.

        Returns None if no objection handler found or push not allowed.
        """
        handler = self.get_objection_handler(intent)
        if not handler or not handler.push_allowed:
            return None

        push = (
            f"[СИСТЕМА: Возражение '{intent}'. "
            f"ПОАП-ответ: "
            f"Присоединение: {handler.join}. "
            f"Ответ: {handler.answer}. "
            f"Аргументация: {handler.argument}. "
            f"Призыв: {handler.call_to_action}]"
        )
        return push

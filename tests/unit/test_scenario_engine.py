"""
Unit tests for ScenarioEngine.

Tests cover:
- State transitions
- ПОАП block execution
- Intent processing
- Global transitions
- Terminal states
- Serialization/deserialization
- POAP retry limit (ONE push only)
"""

import pytest
import time

from scenarios.base import Scenario, ScenarioState, ScenarioTransition
from scenarios.poap import POAPBlock, POAPStep, POAPExecutor
from scenarios.engine import ScenarioEngine


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

def _make_simple_scenario():
    """Create a simple scenario for testing without ПОАП."""
    states = {
        "greeting": ScenarioState(
            name="greeting",
            prompt="Приветствие",
            transitions=[
                ScenarioTransition(intent_tag="удобно", target_state="offer"),
                ScenarioTransition(intent_tag="неудобно", target_state="callback"),
                ScenarioTransition(intent_tag="нейтрально", target_state="offer"),
            ],
        ),
        "offer": ScenarioState(
            name="offer",
            prompt="Предложение",
            transitions=[
                ScenarioTransition(intent_tag="интересно", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
                ScenarioTransition(intent_tag="возражение_цена", target_state="objection_price"),
            ],
        ),
        "appointment": ScenarioState(
            name="appointment",
            prompt="Назначение встречи",
            is_terminal=True,
        ),
        "callback": ScenarioState(
            name="callback",
            prompt="Перезвонить",
            is_terminal=True,
        ),
        "farewell": ScenarioState(
            name="farewell",
            prompt="Прощание",
            is_terminal=True,
        ),
        "objection_price": ScenarioState(
            name="objection_price",
            prompt="Ценовое возражение",
            poap_block=POAPBlock(
                trigger_intent="возражение_цена",
                steps=[
                    POAPStep(name="join", prompt="Присоединение"),
                    POAPStep(name="answer", prompt="Ответ"),
                    POAPStep(name="argument", prompt="Аргументация"),
                    POAPStep(name="call_to_action", prompt="Призыв"),
                ],
                success_intent="согласен",
                failure_intent="отказ",
                retry_intent="нейтрально",
                max_retries=1,
                fallback_state="farewell",
            ),
            transitions=[
                ScenarioTransition(intent_tag="согласен", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
            ],
        ),
    }

    global_transitions = [
        ScenarioTransition(intent_tag="не_звоните", target_state="farewell"),
        ScenarioTransition(intent_tag="мат", target_state="farewell"),
    ]

    return Scenario(
        name="test_scenario",
        description="Test scenario",
        initial_state="greeting",
        states=states,
        global_transitions=global_transitions,
    )


def _make_poap_scenario():
    """Create a scenario with a ПОАП block on the initial state."""
    states = {
        "start": ScenarioState(
            name="start",
            prompt="Начало",
            poap_block=POAPBlock(
                trigger_intent="возражение",
                steps=[
                    POAPStep(name="join", prompt="Присоединяюсь"),
                    POAPStep(name="answer", prompt="Отвечаю"),
                    POAPStep(name="argument", prompt="Аргументирую"),
                    POAPStep(name="call_to_action", prompt="Призываю"),
                ],
                success_intent="согласен",
                failure_intent="отказ",
                retry_intent="нейтрально",
                max_retries=1,
                fallback_state="end_fail",
            ),
            transitions=[
                ScenarioTransition(intent_tag="согласен", target_state="end_success"),
                ScenarioTransition(intent_tag="отказ", target_state="end_fail"),
            ],
        ),
        "end_success": ScenarioState(
            name="end_success",
            prompt="Успех",
            is_terminal=True,
        ),
        "end_fail": ScenarioState(
            name="end_fail",
            prompt="Неудача",
            is_terminal=True,
        ),
    }

    return Scenario(
        name="poap_test",
        description="POAP test scenario",
        initial_state="start",
        states=states,
    )


@pytest.fixture
def simple_scenario():
    return _make_simple_scenario()


@pytest.fixture
def poap_scenario():
    return _make_poap_scenario()


@pytest.fixture
def engine(simple_scenario):
    return ScenarioEngine(simple_scenario)


@pytest.fixture
def poap_engine(poap_scenario):
    return ScenarioEngine(poap_scenario)


# ══════════════════════════════════════════════════════════════════════
#  Test: basic state transitions
# ══════════════════════════════════════════════════════════════════════

class TestStateTransitions:
    """Tests for normal FSM state transitions."""

    def test_initial_state(self, engine):
        assert engine.current_state == "greeting"

    def test_transition_to_offer(self, engine):
        state = engine.process_intent("удобно")
        assert engine.current_state == "offer"
        assert state.name == "offer"

    def test_transition_to_callback(self, engine):
        state = engine.process_intent("неудобно")
        assert engine.current_state == "callback"
        assert state.name == "callback"

    def test_multi_step_transition(self, engine):
        engine.process_intent("удобно")       # greeting → offer
        engine.process_intent("интересно")     # offer → appointment
        assert engine.current_state == "appointment"

    def test_turn_count_increments(self, engine):
        assert engine.turn_count == 0
        engine.process_intent("удобно")
        assert engine.turn_count == 1
        engine.process_intent("отказ")
        assert engine.turn_count == 2

    def test_no_matching_transition_stays(self, engine):
        """Intent with no matching transition should stay in current state."""
        engine.process_intent("удобно")  # → offer
        state = engine.process_intent("unknown_intent")
        assert engine.current_state == "offer"  # Stays in offer


# ══════════════════════════════════════════════════════════════════════
#  Test: global transitions
# ══════════════════════════════════════════════════════════════════════

class TestGlobalTransitions:
    """Tests for global transitions that apply from any state."""

    def test_global_transition_do_not_call(self, engine):
        state = engine.process_intent("не_звоните")
        assert engine.current_state == "farewell"

    def test_global_transition_swearing(self, engine):
        state = engine.process_intent("мат")
        assert engine.current_state == "farewell"

    def test_global_transition_from_mid_conversation(self, engine):
        engine.process_intent("удобно")  # → offer
        state = engine.process_intent("не_звоните")
        assert engine.current_state == "farewell"


# ══════════════════════════════════════════════════════════════════════
#  Test: terminal states
# ══════════════════════════════════════════════════════════════════════

class TestTerminalStates:
    """Tests for terminal states."""

    def test_appointment_is_terminal(self, simple_scenario, engine):
        engine.process_intent("удобно")
        engine.process_intent("интересно")
        assert simple_scenario.is_terminal(engine.current_state)

    def test_farewell_is_terminal(self, simple_scenario, engine):
        engine.process_intent("удобно")
        engine.process_intent("отказ")
        assert simple_scenario.is_terminal(engine.current_state)


# ══════════════════════════════════════════════════════════════════════
#  Test: ПОАП block execution
# ══════════════════════════════════════════════════════════════════════

class TestPOAPExecution:
    """Tests for ПОАП block handling within the engine."""

    def test_poap_activates_on_state_entry(self, engine):
        engine.process_intent("удобно")           # → offer
        engine.process_intent("возражение_цена")   # → objection_price (has POAP)
        assert engine.is_poap_active()

    def test_poap_step_advancement(self, engine):
        engine.process_intent("удобно")           # → offer
        engine.process_intent("возражение_цена")   # → objection_price, POAP activated
        # POAP step 0: join — feed success to advance
        engine.process_intent("согласен")          # advance to step 1: answer
        assert engine.current_poap_step is not None

    def test_poap_success_completes(self, engine):
        """If all POAP steps succeed, the engine should exit POAP."""
        engine.process_intent("удобно")           # → offer
        engine.process_intent("возражение_цена")   # → objection_price, POAP
        engine.process_intent("согласен")          # join → answer
        engine.process_intent("согласен")          # answer → argument
        engine.process_intent("согласен")          # argument → call_to_action
        engine.process_intent("согласен")          # call_to_action → complete
        assert not engine.is_poap_active()
        assert engine.current_state == "appointment"

    def test_poap_failure_exits(self, engine):
        """Failure intent should immediately exit POAP."""
        engine.process_intent("удобно")           # → offer
        engine.process_intent("возражение_цена")   # → objection_price, POAP
        engine.process_intent("отказ")              # POAP fails
        assert not engine.is_poap_active()
        assert engine.current_state == "farewell"


# ══════════════════════════════════════════════════════════════════════
#  Test: POAP retry limit
# ══════════════════════════════════════════════════════════════════════

class TestPOAPRetryLimit:
    """Tests for POAP retry limit — strictly ONE push per step."""

    def test_one_retry_allowed(self):
        """With max_retries=1, one neutral response should retry."""
        block = POAPBlock(
            trigger_intent="возражение",
            steps=[
                POAPStep(name="join", prompt="J"),
                POAPStep(name="answer", prompt="A"),
                POAPStep(name="argument", prompt="Ar"),
                POAPStep(name="call_to_action", prompt="C"),
            ],
            success_intent="согласен",
            failure_intent="отказ",
            retry_intent="нейтрально",
            max_retries=1,
            fallback_state="end",
        )
        executor = POAPExecutor(block)
        step, is_complete = executor.advance("нейтрально")
        assert not is_complete  # Retried, not complete
        assert step is not None

    def test_second_retry_fails(self):
        """With max_retries=1, a second neutral response should cause failure."""
        block = POAPBlock(
            trigger_intent="возражение",
            steps=[
                POAPStep(name="join", prompt="J"),
                POAPStep(name="answer", prompt="A"),
                POAPStep(name="argument", prompt="Ar"),
                POAPStep(name="call_to_action", prompt="C"),
            ],
            success_intent="согласен",
            failure_intent="отказ",
            retry_intent="нейтрально",
            max_retries=1,
            fallback_state="end",
        )
        executor = POAPExecutor(block)
        executor.advance("нейтрально")  # First retry — ok
        step, is_complete = executor.advance("нейтрально")  # Second retry — fail
        assert is_complete
        assert executor.is_failed()

    def test_zero_retries(self):
        """With max_retries=0, even one neutral response should fail."""
        block = POAPBlock(
            trigger_intent="возражение",
            steps=[
                POAPStep(name="join", prompt="J"),
                POAPStep(name="answer", prompt="A"),
                POAPStep(name="argument", prompt="Ar"),
                POAPStep(name="call_to_action", prompt="C"),
            ],
            success_intent="согласен",
            failure_intent="отказ",
            retry_intent="нейтрально",
            max_retries=0,
            fallback_state="end",
        )
        executor = POAPExecutor(block)
        step, is_complete = executor.advance("нейтрально")
        assert is_complete
        assert executor.is_failed()


# ══════════════════════════════════════════════════════════════════════
#  Test: serialization / deserialization
# ══════════════════════════════════════════════════════════════════════

class TestSerialization:
    """Tests for engine state serialization and restoration."""

    def test_to_dict_contains_required_fields(self, engine):
        data = engine.to_dict()
        assert "scenario_name" in data
        assert "current_state" in data
        assert "turn_count" in data
        assert "history" in data
        assert "poap_executor" in data

    def test_from_dict_restores_state(self, simple_scenario):
        engine1 = ScenarioEngine(simple_scenario)
        engine1.process_intent("удобно")
        data = engine1.to_dict()

        engine2 = ScenarioEngine.from_dict(data, simple_scenario)
        assert engine2.current_state == "offer"
        assert engine2.turn_count == 1

    def test_roundtrip_preserves_state(self, simple_scenario):
        engine1 = ScenarioEngine(simple_scenario)
        engine1.process_intent("удобно")
        engine1.process_intent("интересно")
        data = engine1.to_dict()

        engine2 = ScenarioEngine.from_dict(data, simple_scenario)
        assert engine2.current_state == engine1.current_state
        assert engine2.turn_count == engine1.turn_count

    def test_history_preserved(self, simple_scenario):
        engine1 = ScenarioEngine(simple_scenario)
        engine1.process_intent("удобно")
        data = engine1.to_dict()

        engine2 = ScenarioEngine.from_dict(data, simple_scenario)
        history = engine2.get_history()
        assert len(history) >= 1
        assert history[0]["from_state"] == "greeting"
        assert history[0]["to_state"] == "offer"


# ══════════════════════════════════════════════════════════════════════
#  Test: reset
# ══════════════════════════════════════════════════════════════════════

class TestReset:
    """Tests for engine reset functionality."""

    def test_reset_returns_to_initial(self, engine):
        engine.process_intent("удобно")
        assert engine.current_state == "offer"
        engine.reset()
        assert engine.current_state == "greeting"

    def test_reset_clears_turn_count(self, engine):
        engine.process_intent("удобно")
        assert engine.turn_count == 1
        engine.reset()
        assert engine.turn_count == 0

    def test_reset_clears_history(self, engine):
        engine.process_intent("удобно")
        assert len(engine.get_history()) > 0
        engine.reset()
        assert len(engine.get_history()) == 0


# ══════════════════════════════════════════════════════════════════════
#  Test: get_current_prompt
# ══════════════════════════════════════════════════════════════════════

class TestCurrentPrompt:
    """Tests for get_current_prompt."""

    def test_returns_state_prompt(self, engine):
        prompt = engine.get_current_prompt()
        assert prompt == "Приветствие"

    def test_returns_poap_prompt_when_active(self, engine):
        engine.process_intent("удобно")
        engine.process_intent("возражение_цена")
        prompt = engine.get_current_prompt()
        # Should return the POAP step prompt, not the state prompt
        assert prompt == "Присоединение"

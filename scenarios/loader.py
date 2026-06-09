"""
YAML scenario loader.

Reads scenario definitions from YAML files and constructs
:class:`~scenarios.base.Scenario` objects with all nested
:class:`~scenarios.base.ScenarioState`, :class:`~scenarios.base.ScenarioTransition`,
and :class:`~scenarios.poap.POAPBlock` instances.

Expected YAML structure::

    name: cold_call
    description: "Холодный звонок"
    initial_state: greeting
    max_duration_sec: 300
    max_turns: 20

    global_transitions:
      - intent: не_звоните
        target: messenger_offer

    states:
      greeting:
        prompt: |
          ...
        pre_recorded: greeting.wav
        transitions:
          - intent: удобно
            target: offer
        on_enter: some_callback

      objection_price:
        type: poap
        poap:
          trigger_intent: возражение_цена
          steps:
            - name: join
              prompt: |
                ...
          success_intent: согласен
          failure_intent: отказ
          retry_intent: нейтрально
          max_retries: 1
          fallback_state: messenger_offer
        transitions:
          - intent: согласен
            target: appointment
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

import yaml

from scenarios.base import Scenario, ScenarioState, ScenarioTransition
from scenarios.poap import POAPBlock, POAPStep

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal parsing helpers
# ---------------------------------------------------------------------------

def _parse_transition(t: Dict[str, Any]) -> ScenarioTransition:
    """Parse a single transition entry from YAML."""
    return ScenarioTransition(
        intent_tag=t["intent"],
        target_state=t["target"],
        condition=t.get("condition"),
    )


def _parse_poap_step(s: Dict[str, Any]) -> POAPStep:
    """Parse a single ПОАП step entry from YAML."""
    return POAPStep(
        name=s["name"],
        prompt=s["prompt"].strip(),
        pre_recorded=s.get("pre_recorded"),
    )


def _parse_poap_block(data: Dict[str, Any]) -> POAPBlock:
    """Parse a ``poap:`` section from a state definition."""
    steps = [_parse_poap_step(s) for s in data["steps"]]
    return POAPBlock(
        trigger_intent=data["trigger_intent"],
        steps=steps,
        success_intent=data.get("success_intent", "согласен"),
        failure_intent=data.get("failure_intent", "отказ"),
        retry_intent=data.get("retry_intent", "нейтрально"),
        max_retries=data.get("max_retries", 1),
        fallback_state=data.get("fallback_state", "messenger_offer"),
    )


def _parse_state(name: str, data: Dict[str, Any]) -> ScenarioState:
    """Parse a single state entry from YAML.

    Handles both plain states and states with a ``type: poap`` declaration.
    """
    transitions = [
        _parse_transition(t) for t in data.get("transitions", [])
    ]

    poap_block: Optional[POAPBlock] = None
    if data.get("type") == "poap" and "poap" in data:
        poap_block = _parse_poap_block(data["poap"])

    prompt = data.get("prompt", "")
    if isinstance(prompt, str):
        prompt = prompt.strip()

    return ScenarioState(
        name=name,
        prompt=prompt,
        transitions=transitions,
        pre_recorded=data.get("pre_recorded"),
        poap_block=poap_block,
        is_terminal=data.get("is_terminal", False),
        on_enter=data.get("on_enter"),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_scenario(yaml_path: str) -> Scenario:
    """Load a :class:`Scenario` from a YAML file.

    Args:
        yaml_path: Absolute or relative path to the YAML file.

    Returns:
        A fully constructed :class:`Scenario`.

    Raises:
        FileNotFoundError: If *yaml_path* does not exist.
        ValueError: If the YAML content is missing required fields.
    """
    if not os.path.isfile(yaml_path):
        raise FileNotFoundError(f"Scenario file not found: {yaml_path}")

    with open(yaml_path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    if raw is None:
        raise ValueError(f"Empty YAML file: {yaml_path}")

    # Validate required top-level keys
    for key in ("name", "initial_state", "states"):
        if key not in raw:
            raise ValueError(
                f"Missing required key '{key}' in scenario file: {yaml_path}"
            )

    # Parse global transitions
    global_transitions: List[ScenarioTransition] = [
        _parse_transition(t) for t in raw.get("global_transitions", [])
    ]

    # Parse states
    states: Dict[str, ScenarioState] = {}
    for state_name, state_data in raw["states"].items():
        states[state_name] = _parse_state(state_name, state_data)

    scenario = Scenario(
        name=raw["name"],
        description=raw.get("description", ""),
        initial_state=raw["initial_state"],
        states=states,
        global_transitions=global_transitions,
        max_duration_sec=raw.get("max_duration_sec", 300),
        max_turns=raw.get("max_turns", 20),
    )

    logger.info(
        "Loaded scenario '%s' from '%s' (%d states)",
        scenario.name,
        yaml_path,
        len(states),
    )
    return scenario


def load_all_scenarios(directory: str) -> Dict[str, Scenario]:
    """Load all YAML scenario files from *directory*.

    Only files ending in ``.yaml`` or ``.yml`` are considered.  The key in
    the returned dict is the :attr:`Scenario.name` field (not the file name).

    Args:
        directory: Path to the directory containing scenario YAML files.

    Returns:
        Mapping of scenario name → :class:`Scenario`.

    Raises:
        FileNotFoundError: If *directory* does not exist.
    """
    if not os.path.isdir(directory):
        raise FileNotFoundError(f"Scenarios directory not found: {directory}")

    scenarios: Dict[str, Scenario] = {}

    for filename in sorted(os.listdir(directory)):
        if not (filename.endswith(".yaml") or filename.endswith(".yml")):
            continue
        filepath = os.path.join(directory, filename)
        try:
            scenario = load_scenario(filepath)
            scenarios[scenario.name] = scenario
        except Exception:
            logger.exception(
                "Failed to load scenario from '%s'; skipping", filepath
            )

    logger.info(
        "Loaded %d scenario(s) from '%s'", len(scenarios), directory
    )
    return scenarios

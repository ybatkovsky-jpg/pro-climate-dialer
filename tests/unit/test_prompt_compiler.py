"""Deterministic scenario-to-prompt compiler tests (no telephony)."""
from uuid import uuid4

import pytest

from voice_studio.graph import Graph
from voice_studio.prompt_compiler import compile_prompt


def _graph():
    scenario_id = str(uuid4())
    profile_id = str(uuid4())
    return Graph.model_validate({
        "schema_version": 1,
        "scenario_id": scenario_id,
        "revision": 2,
        "entry": "hello",
        "voice_profile_id": profile_id,
        "limits": {"max_turns": 7, "max_duration_s": 90, "max_node_visits": 2},
        "nodes": [
            {"id": "hello", "type": "say", "utterance_id": "hello", "next": "ask"},
            {"id": "ask", "type": "ask", "utterance_id": "question",
             "routes": [{"intent": "yes", "target": "finish"},
                        {"intent": "repeat", "target": "ask"}],
             "fallback": "finish", "captures": [{"field": "area", "type": "number"}]},
            {"id": "finish", "type": "end", "outcome": "completed", "utterance_id": "bye"},
            {"id": "no", "type": "end", "outcome": "declined", "utterance_id": "bye"},
            {"id": "stop", "type": "end", "outcome": "do_not_contact_requested"},
            {"id": "safe", "type": "end", "outcome": "unsafe"},
        ],
        "global_routes": {"opt_out": "stop", "refusal": "no", "unsafe": "safe"},
        "utterances": [
            {"id": "hello", "text": "Здравствуйте!"},
            {"id": "question", "text": "Подскажите, пожалуйста, площадь помещения."},
            {"id": "bye", "text": "Спасибо за разговор."},
        ],
    })


def test_prompt_contains_flow_routes_limits_and_capture():
    graph = _graph()
    compiled = compile_prompt(graph, scenario_name="Проверка", version=3,
                              expected_digest="a" * 64)
    prompt = compiled["prompt"]

    assert "Проверка" in prompt
    assert "версия 3" in prompt
    assert "Здравствуйте!" in prompt
    assert "Подскажите, пожалуйста, площадь помещения." in prompt
    assert "Спасибо за разговор." in prompt
    assert "намерению `yes`" in prompt
    assert "намерению `repeat`" in prompt
    assert "area (number)" in prompt
    assert "не более 7 реплик" in prompt
    assert "не дольше 90 секунд" in prompt
    assert "opt_out" not in prompt  # internal labels are not exposed
    assert "больше не звонить" in prompt
    assert "end_call" in prompt
    assert "outcome=`completed`" in prompt
    assert "Не пропускай шаги" in prompt
    assert "ну, блин" in prompt
    assert "Поля area (number) должны быть явно названы" in prompt
    assert compiled["graph_digest"] == "a" * 64
    assert len(compiled["prompt_sha256"]) == 64


def test_prompt_is_deterministic_and_changes_with_the_graph():
    graph = _graph()
    first = compile_prompt(graph, scenario_name="Проверка", version=3)
    second = compile_prompt(graph, scenario_name="Проверка", version=3)
    assert first["prompt"] == second["prompt"]
    assert first["prompt_sha256"] == second["prompt_sha256"]

    data = graph.model_dump(mode="json")
    data["revision"] = 3
    for utterance in data["utterances"]:
        if utterance["id"] == "hello":
            utterance["text"] = "Добрый день!"
    changed = compile_prompt(Graph.model_validate(data), scenario_name="Проверка", version=3)
    assert changed["prompt"] != first["prompt"]
    assert changed["prompt_sha256"] != first["prompt_sha256"]


def test_invalid_graph_is_rejected():
    data = _graph().model_dump(mode="json")
    data["entry"] = "missing"
    with pytest.raises(ValueError):
        compile_prompt(Graph.model_validate(data), scenario_name="Проверка", version=1)

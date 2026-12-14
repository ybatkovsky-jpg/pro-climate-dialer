"""Test the actual text-level Humanizer without claiming audible naturalness."""
import random
from dataclasses import replace
import pytest
from humanizer.humanizer import Humanizer
from humanizer.presets import HumanizerConfig, PAUSE_SHORT, PAUSE_MEDIUM

BASE = HumanizerConfig(filler_probability=0, hesitation_probability=0,
    emotional_probability=0, pause_probability=0, starter_probability=0,
    affirmation_probability=0, thinking_probability=0, seed=42)


def test_no_modifications_when_disabled():
    h = Humanizer(BASE)
    for context in ("response", "greeting", "reprompt", "farewell"):
        text = "Здравствуйте, расскажите о помещении. Чем могу помочь?"
        assert h.humanize(text, context) == text
    assert h.add_affirmation() == ""


@pytest.mark.parametrize("text,expected", [("", ""), ("Да", "Да"),
    ("[INTENT:ok] Да", "Да"), (" [INTENT:agree] [INTENT:ok] Хорошо", "Хорошо")])
def test_short_text_and_intent_tag_removed(text, expected):
    assert Humanizer(BASE).humanize(text) == expected


def test_reproducibility_and_global_rng_isolation():
    state = random.getstate()
    config = replace(BASE, filler_probability=1, pause_probability=1, starter_probability=1)
    first, second = Humanizer(config), Humanizer(config)
    text = "Мы обсуждаем оборудование, помещение, вентиляцию. Уточним детали?"
    assert [first.humanize(text) for _ in range(10)] == [second.humanize(text) for _ in range(10)]
    assert random.getstate() == state


def test_pause_budget_honored_in_each_context():
    text = "Здравствуйте, обсудим оборудование. Уточните площадь помещения."
    enabled = replace(BASE, pause_probability=1)
    for context in ("response", "greeting", "farewell"):
        output = Humanizer(enabled).humanize(text, context)
        assert output.count("[pause:") == 1
        assert Humanizer(replace(enabled, max_pauses_per_response=0)).humanize(text, context) == text


def test_preserve_subject_when_varying_starter():
    text = "Мы можем обсудить условия работы оборудования."
    result = Humanizer(replace(BASE, starter_probability=1)).humanize(text)
    assert result.lower().endswith(text.lower())


@pytest.mark.parametrize("text", [
    "Стоимость оборудования 25000 рублей.",
    "Пожалуйста, не звоните мне больше.",
    "Я не подтверждаю согласие на эту встречу.",
    "Скидка возможна только после расчёта.",
    "Нет, спасибо, я пока отказываюсь.",
])
def test_sensitive_commercial_text_not_embellished(text):
    config = replace(BASE, filler_probability=1, hesitation_probability=1,
        emotional_probability=1, pause_probability=1, starter_probability=1, thinking_probability=1)
    assert Humanizer(config).humanize(text) == text


@pytest.mark.parametrize("values", [{"filler_probability": -1}, {"pause_probability": float("nan")},
    {"starter_probability": 2}, {"max_fillers_per_response": 3}, {"max_pauses_per_response": -1}])
def test_invalid_configuration_rejected(values):
    with pytest.raises(ValueError):
        replace(BASE, **values)

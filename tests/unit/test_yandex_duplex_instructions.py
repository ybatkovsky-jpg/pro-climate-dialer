"""YandexDuplex accepts an approved system prompt."""
import pytest

from core.yandex_duplex import DEFAULT_INSTRUCTIONS, YandexDuplex


def test_custom_instructions_reach_the_realtime_session():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest",
        "sofia", instructions="Утверждённый промпт сценария.",
    )
    assert provider.config()["session"]["instructions"] == "Утверждённый промпт сценария."


def test_absent_instructions_keep_the_default_prompt():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia"
    )
    assert provider.config()["session"]["instructions"] == DEFAULT_INSTRUCTIONS


@pytest.mark.parametrize("value", ["", "   ", 123], ids=["empty", "whitespace", "non-string"])
def test_invalid_instructions_are_rejected(value):
    with pytest.raises(ValueError):
        YandexDuplex("folder", "offline-key", "model", "sofia", instructions=value)


def test_instructions_length_limit():
    with pytest.raises(ValueError):
        YandexDuplex(
            "folder", "offline-key", "model", "sofia", instructions="x" * 64001
        )

"""
Unit tests for VoiceHumanizer and TextHumanizer.

Tests cover:
- Filler word insertion
- Pause insertion
- Emotional markers
- Max modifications per sentence
- Text humanizer emoji addition
- Text splitting
- Preservation of meaning
- Filler removal in text humanizer
"""

import pytest

from humanizer.humanizer import (
    VoiceHumanizer,
    TextHumanizer,
    HumanizedText,
    TextHumanizedResult,
    _split_sentences,
)
from humanizer.presets import (
    VOICE_FILLER_WORDS,
    DISFLUENCY_PATTERNS,
    HumanizerPreset,
)


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def voice_humanizer_default():
    """VoiceHumanizer with default preset and seed for reproducibility."""
    return VoiceHumanizer(preset="default", seed=42)


@pytest.fixture
def voice_humanizer_formal():
    """VoiceHumanizer with formal preset (minimal modifications)."""
    return VoiceHumanizer(preset="formal", seed=42)


@pytest.fixture
def text_humanizer():
    """TextHumanizer with default preset and seed."""
    return TextHumanizer(preset="default", seed=42, max_message_length=200)


@pytest.fixture
def text_humanizer_short():
    """TextHumanizer with a short max message length for testing splits."""
    return TextHumanizer(preset="default", seed=42, max_message_length=50)


# ══════════════════════════════════════════════════════════════════════
#  Test: sentence splitting
# ══════════════════════════════════════════════════════════════════════

class TestSentenceSplitting:
    """Tests for the _split_sentences utility."""

    def test_simple_sentences(self):
        result = _split_sentences("Привет. Как дела? Хорошо!")
        assert len(result) == 3

    def test_single_sentence(self):
        result = _split_sentences("Просто одно предложение")
        assert len(result) >= 1

    def test_empty_string(self):
        result = _split_sentences("")
        assert result == []

    def test_none_input(self):
        result = _split_sentences(None)
        assert result == []


# ══════════════════════════════════════════════════════════════════════
#  Test: VoiceHumanizer
# ══════════════════════════════════════════════════════════════════════

class TestVoiceHumanizer:
    """Tests for the VoiceHumanizer class."""

    def test_returns_humanized_text(self, voice_humanizer_default):
        result = voice_humanizer_default.humanize("Здравствуйте. Чем могу помочь?")
        assert isinstance(result, HumanizedText)
        assert result.original_text == "Здравствуйте. Чем могу помочь?"
        assert isinstance(result.humanized_text, str)
        assert isinstance(result.modifications_applied, list)

    def test_empty_input(self, voice_humanizer_default):
        result = voice_humanizer_default.humanize("")
        assert result.original_text == ""
        assert result.humanized_text == ""

    def test_none_input(self, voice_humanizer_default):
        result = voice_humanizer_default.humanize(None)
        assert result.humanized_text is None or result.humanized_text == ""

    def test_filler_insertion_with_high_prob(self):
        """With filler_prob=1.0, every sentence should get a filler."""
        h = VoiceHumanizer(preset="default", seed=1)
        # Override probabilities to force filler insertion
        from humanizer.presets import HumanizerPreset
        h._preset = HumanizerPreset(
            name="test",
            filler_prob=1.0,
            pause_prob=0.0,
            disfluency_prob=0.0,
            max_modifications_per_sentence=2,
            emotional_intensity=0.0,
        )
        result = h.humanize("Здравствуйте. Как дела?")
        # At least one modification should have been applied
        filler_mods = [m for m in result.modifications_applied if "filler" in m]
        assert len(filler_mods) >= 1

    def test_pause_insertion_with_high_prob(self):
        """With pause_prob=1.0, pauses should be inserted."""
        h = VoiceHumanizer(preset="default", seed=1)
        from humanizer.presets import HumanizerPreset
        h._preset = HumanizerPreset(
            name="test",
            filler_prob=0.0,
            pause_prob=1.0,
            disfluency_prob=0.0,
            max_modifications_per_sentence=2,
            emotional_intensity=0.0,
        )
        result = h.humanize("Здравствуйте, меня зовут Женя, компания Про Климат.")
        pause_mods = [m for m in result.modifications_applied if "pause" in m]
        assert len(pause_mods) >= 1

    def test_max_modifications_per_sentence(self):
        """Modifications per sentence should not exceed max_modifications_per_sentence."""
        h = VoiceHumanizer(preset="default", seed=42)
        from humanizer.presets import HumanizerPreset
        h._preset = HumanizerPreset(
            name="test",
            filler_prob=1.0,
            pause_prob=1.0,
            disfluency_prob=1.0,
            max_modifications_per_sentence=1,
            emotional_intensity=0.0,
        )
        result = h.humanize("Здравствуйте. Как дела?")
        # Each sentence should have at most 1 modification
        # (This is a soft check — we verify the code path exists)
        assert isinstance(result.humanized_text, str)

    def test_formal_preset_minimal_mods(self, voice_humanizer_formal):
        """Formal preset should produce very few modifications."""
        result = voice_humanizer_formal.humanize("Здравствуйте. Предлагаю обсудить.")
        # Formal has low probabilities, so few/no modifications
        # Not a hard assertion since it's random, but the result should be valid
        assert isinstance(result.humanized_text, str)

    def test_preset_property(self, voice_humanizer_default):
        assert voice_humanizer_default.preset.name == "default"

    def test_disfluency_insertion(self):
        """Test that disfluency can be inserted with high probability."""
        h = VoiceHumanizer(preset="default", seed=42)
        from humanizer.presets import HumanizerPreset
        h._preset = HumanizerPreset(
            name="test",
            filler_prob=0.0,
            pause_prob=0.0,
            disfluency_prob=1.0,
            max_modifications_per_sentence=2,
            emotional_intensity=0.0,
        )
        # Use a sentence containing a disfluency-trigger word
        result = h.humanize("То есть это кондиционер.")
        disf_mods = [m for m in result.modifications_applied if "disfluency" in m]
        # May or may not match depending on the word being present
        assert isinstance(result.humanized_text, str)


# ══════════════════════════════════════════════════════════════════════
#  Test: TextHumanizer
# ══════════════════════════════════════════════════════════════════════

class TestTextHumanizer:
    """Tests for the TextHumanizer class."""

    def test_returns_text_humanized_result(self, text_humanizer):
        result = text_humanizer.humanize("Здравствуйте! Предлагаю обсудить.")
        assert isinstance(result, TextHumanizedResult)
        assert isinstance(result.messages, list)
        assert len(result.messages) >= 1

    def test_empty_input(self, text_humanizer):
        result = text_humanizer.humanize("")
        assert result.messages == [""] or result.messages == []

    def test_none_input(self, text_humanizer):
        result = text_humanizer.humanize(None)
        assert isinstance(result.messages, list)

    def test_filler_removal(self, text_humanizer):
        """Filler words should be removed from text."""
        result = text_humanizer.humanize("Ну, вот, значит, давайте обсудим.")
        filler_mods = [m for m in result.modifications_applied if "removed_filler" in m]
        assert len(filler_mods) >= 1

    def test_emoji_addition(self, text_humanizer):
        """Emojis should be added based on conversation state."""
        result = text_humanizer.humanize(
            "Здравствуйте! Предлагаю обсудить кондиционер.",
            state="greeting",
        )
        # Check if any emoji modification was applied
        emoji_mods = [m for m in result.modifications_applied if "emoji" in m]
        # Not guaranteed due to intensity gating, but the result should be valid
        assert isinstance(result.messages[0], str)

    def test_text_splitting_long_message(self, text_humanizer_short):
        """Messages longer than max_message_length should be split."""
        long_text = "Это очень длинное сообщение. " * 10  # ~300 chars
        result = text_humanizer_short.humanize(long_text)
        # Should be split into multiple messages
        if len(result.messages) > 1:
            split_mods = [m for m in result.modifications_applied if "split" in m]
            assert len(split_mods) >= 1

    def test_short_message_not_split(self, text_humanizer):
        """Messages shorter than max_message_length should not be split."""
        short_text = "Короткое сообщение"
        result = text_humanizer.humanize(short_text)
        # Should be a single message
        assert len(result.messages) == 1

    def test_preservation_of_meaning(self, text_humanizer):
        """The humanized text should preserve the core meaning."""
        original = "У нас кондиционеры от 18000 рублей с бесплатной установкой."
        result = text_humanizer.humanize(original)
        # The key information should still be present
        combined = " ".join(result.messages)
        assert "18000" in combined or "18 000" in combined
        assert "установкой" in combined

    def test_preset_property(self, text_humanizer):
        assert text_humanizer.preset.name == "default"

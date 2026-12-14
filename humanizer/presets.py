"""
Humanizer Presets — filler words, pauses, emotional markers.

These presets define the "human-like" speech patterns that are injected
into LLM responses before they are sent to TTS. The goal is to make
the AI sound more natural and less robotic.

Categories:
  - Filler words: "эмм", "ну", "вот", etc. (inserted mid-sentence)
  - Hesitation markers: "как бы", "ну скажем так" (before statements)
  - Emotional markers: "Ой!", "Ага", "Ммм" (reaction sounds)
  - Natural pauses: [pause:200ms] markers in text for TTS
  - Sentence starters: vary how sentences begin

Target: ~20% of responses should have some humanization applied.
"""

from dataclasses import dataclass
from typing import Optional
import math

# ---------------------------------------------------------------------------
# Filler words — inserted randomly in sentences
# ---------------------------------------------------------------------------
FILLER_WORDS = [
    "эмм",
    "ну",
    "вот",
    "значит",
    "так сказать",
    "как бы",
    "ну вот",
    "собственно",
    "в общем",
]

# ---------------------------------------------------------------------------
# Hesitation markers — inserted before statements
# ---------------------------------------------------------------------------
HESITATION_MARKERS = [
    "ну...",
    "хм...",
    "как бы...",
    "дай-ка вспомнить...",
    "секунду...",
]

# ---------------------------------------------------------------------------
# Emotional reaction markers — inserted at the start of responses
# ---------------------------------------------------------------------------
EMOTIONAL_MARKERS = [
    "Ой, ",
    "Ага! ",
    "Ммм, ",
    "О, ",
    "Ох, ",
    "Ух ты, ",
    "Да-да, ",
    "Ну конечно, ",
]

# ---------------------------------------------------------------------------
# Natural pause markers (interpreted by TTS)
# ---------------------------------------------------------------------------
PAUSE_SHORT = "[pause:150ms]"   # Brief pause — between phrases
PAUSE_MEDIUM = "[pause:300ms]"  # Medium pause — between sentences
PAUSE_LONG = "[pause:500ms]"    # Long pause — emphasis, thinking

# ---------------------------------------------------------------------------
# Sentence starters — to avoid monotonous "Я/Мы" pattern
# ---------------------------------------------------------------------------
SENTENCE_STARTERS = [
    "Кстати, ",
    "К слову, ",
    "Между прочим, ",
    "Знаете, ",
    "Представляете, ",
    "Например, ",
    "Кстати говоря, ",
    "Дело в том, что ",
]

# ---------------------------------------------------------------------------
# Affirmation sounds — used when caller says something
# ---------------------------------------------------------------------------
AFFIRMATION_SOUNDS = [
    "Понятно.",
    "Ага.",
    "Да, понимаю.",
    "Конечно.",
    "М-м-м.",
    "Угу.",
]

# ---------------------------------------------------------------------------
# Thinking sounds — before giving a detailed answer
# ---------------------------------------------------------------------------
THINKING_SOUNDS = [
    "Давайте подумаем... ",
    "Хороший вопрос. ",
    "Интересно. ",
    "Так, смотрите... ",
]


@dataclass
class HumanizerConfig:
    """Configuration for the humanizer."""
    filler_probability: float = 0.15      # 15% chance of filler word
    hesitation_probability: float = 0.08  # 8% chance of hesitation
    emotional_probability: float = 0.10   # 10% chance of emotional marker
    pause_probability: float = 0.12       # 12% chance of pause marker
    starter_probability: float = 0.10     # 10% chance of varied starter
    affirmation_probability: float = 0.20 # 20% chance after caller speech
    thinking_probability: float = 0.05    # 5% chance of thinking sound

    # Total target: ~20% of responses get some humanization
    # (Cumulative probabilities overlap intentionally)

    max_fillers_per_response: int = 2     # Don't overdo it
    max_pauses_per_response: int = 1
    seed: Optional[int] = None            # For reproducible results (testing)

    def __post_init__(self):
        for name in ("filler_probability", "hesitation_probability", "emotional_probability",
                     "pause_probability", "starter_probability", "affirmation_probability",
                     "thinking_probability"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"invalid {name}")
        for name, maximum in (("max_fillers_per_response", 2), ("max_pauses_per_response", 1)):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError(f"invalid {name}")


# Default config
DEFAULT_CONFIG = HumanizerConfig()

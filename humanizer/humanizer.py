"""
Humanizer — adds natural speech patterns to LLM responses before TTS.

Process:
  1. Receive raw LLM response text (after intent tag extraction)
  2. Apply humanization transformations:
     a. Add filler words at natural break points
     b. Add hesitation markers before uncertain statements
     c. Add emotional reaction sounds
     d. Insert pause markers for TTS
     e. Vary sentence starters
  3. Return humanized text for TTS processing

Constraints:
  - ~20% of responses should have humanization
  - Max 2 filler words and 1 pause per response (avoid over-doing)
  - Only humanize after intent tag is removed
  - Don't humanize very short responses (< 20 chars)
"""

import logging
import random
import re
from typing import Optional
from dataclasses import replace

from .presets import (
    FILLER_WORDS, HESITATION_MARKERS, EMOTIONAL_MARKERS,
    PAUSE_SHORT, PAUSE_MEDIUM, PAUSE_LONG,
    SENTENCE_STARTERS, AFFIRMATION_SOUNDS, THINKING_SOUNDS,
    HumanizerConfig, DEFAULT_CONFIG,
)

logger = logging.getLogger(__name__)

# Regex for splitting text into sentences (Russian-aware)
SENTENCE_SPLIT = re.compile(r'(?<=[.!?])\s+')

# Regex for finding comma-separated clauses (insertion points)
CLAUSE_BREAK = re.compile(r',\s+')

# Regex for detecting question-like responses
QUESTION_PATTERN = re.compile(r'\?')


class Humanizer:
    """
    Adds natural speech patterns to LLM responses.

    The humanizer operates on the TEXT level — it modifies the text
    that will be sent to TTS, adding filler words, pauses, and
    emotional markers to make the speech sound more human.
    """

    def __init__(self, config: Optional[HumanizerConfig] = None):
        self._config = replace(config or DEFAULT_CONFIG)
        self._rng = random.Random(self._config.seed)

    def humanize(self, text: str, context: str = "response") -> str:
        """
        Apply humanization to the given text.

        Args:
            text: Raw LLM response text (intent tag already removed)
            context: "response" (AI replying), "reprompt" (re-asking),
                     "greeting" (opening phrase), "farewell" (closing)

        Returns:
            Humanized text ready for TTS
        """
        if not isinstance(text, str):
            raise TypeError("speech text must be a string")
        text = self._strip_intent_tag(text)
        if len(text) < 20:
            return text
        # Never embellish commercial numbers, consent, refusals or commitments.
        # This is a conservative guard, not a semantic safety guarantee.
        if re.search(r"\d|\b(?:цен\w*|стоимост\w*|скид\w*|рубл\w*|соглас\w*|разреш\w*|подтверж\w*|отказ\w*|не|нет|гарант\w*|встреч\w*|перезвон\w*)\b", text, re.IGNORECASE):
            return text

        result = text

        # Apply transformations based on context
        if context == "greeting":
            result = self._humanize_greeting(result)
        elif context == "reprompt":
            result = self._humanize_reprompt(result)
        elif context == "farewell":
            result = self._humanize_farewell(result)
        else:
            result = self._humanize_response(result)

        logger.debug("Humanization applied: %s", result != text)
        return result

    def _humanize_response(self, text: str) -> str:
        """Apply humanization to a regular AI response."""
        result = text

        # 1. Maybe add emotional marker at the start
        if self._should_apply(self._config.emotional_probability):
            marker = self._rng.choice(EMOTIONAL_MARKERS)
            result = marker + result

        # 2. Maybe add a thinking sound before complex answers
        if len(result) > 80 and self._should_apply(self._config.thinking_probability):
            sound = self._rng.choice(THINKING_SOUNDS)
            result = sound + result

        # 3. Maybe vary the sentence starter
        if self._should_apply(self._config.starter_probability):
            # Only if the first sentence starts with a common pattern
            result = self._maybe_replace_starter(result)

        # 4. Add filler words at clause breaks
        fillers_added = 0
        if self._should_apply(self._config.filler_probability):
            result = self._insert_fillers(result, max_count=self._config.max_fillers_per_response)

        # 5. Add pause markers
        if self._should_apply(self._config.pause_probability):
            result = self._insert_pause(result, max_count=self._config.max_pauses_per_response)

        return result

    def _humanize_greeting(self, text: str) -> str:
        """Light humanization for greetings — minimal changes."""
        # Maybe add a slight pause after greeting
        if self._config.max_pauses_per_response and self._should_apply(self._config.pause_probability):
            # Add pause after the greeting phrase
            parts = text.split(", ", 1)
            if len(parts) > 1:
                text = parts[0] + ", " + PAUSE_SHORT + " " + parts[1]
        return text

    def _humanize_reprompt(self, text: str) -> str:
        """Humanize reprompt — add hesitation to sound natural."""
        if self._should_apply(self._config.hesitation_probability):
            hesitation = self._rng.choice(HESITATION_MARKERS)
            text = hesitation + " " + text
        return text

    def _humanize_farewell(self, text: str) -> str:
        """Light humanization for farewells."""
        if self._config.max_pauses_per_response and self._should_apply(self._config.pause_probability):
            # Add a brief pause before the farewell
            text = PAUSE_SHORT + " " + text
        return text

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _should_apply(self, probability: float) -> bool:
        """Roll the dice — should we apply this transformation?"""
        return self._rng.random() < probability

    def _strip_intent_tag(self, text: str) -> str:
        """Remove [INTENT:xxx] prefix if present."""
        return re.sub(r"^(?:\s*\[INTENT:[^\]\r\n]*\]\s*)+", "", text)

    def _maybe_replace_starter(self, text: str) -> str:
        """Replace a monotonous sentence starter with a varied one."""
        common_starters = [
            "Я ", "Мы ", "Наш ", "Наша ", "У нас ",
        ]
        for starter in common_starters:
            if text.startswith(starter):
                replacement = self._rng.choice(SENTENCE_STARTERS)
                # Keep the original subject and its verb agreement.
                return replacement + text[0].lower() + text[1:]
        return text

    def _insert_fillers(self, text: str, max_count: int = 2) -> str:
        """Insert filler words at comma-separated clause breaks."""
        clauses = CLAUSE_BREAK.split(text)
        if len(clauses) < 2:
            return text

        # Rebuild with potential fillers
        result = clauses[0]
        fillers_count = 0

        for clause in clauses[1:]:
            if fillers_count < max_count and self._should_apply(0.3):
                filler = self._rng.choice(FILLER_WORDS)
                result += f", {filler}, {clause}"
                fillers_count += 1
            else:
                result += f", {clause}"

        return result

    def _insert_pause(self, text: str, max_count: int = 1) -> str:
        """Insert a pause marker at a natural point in the text."""
        if max_count <= 0:
            return text
        sentences = SENTENCE_SPLIT.split(text)
        if len(sentences) < 2:
            return text

        # Insert pause between the first and second sentence
        # (most natural position)
        pause = self._rng.choice([PAUSE_SHORT, PAUSE_MEDIUM])
        sentences[0] = sentences[0] + " " + pause

        return " ".join(sentences)

    def add_affirmation(self) -> str:
        """Generate a brief affirmation sound (after caller speech)."""
        if self._should_apply(self._config.affirmation_probability):
            return self._rng.choice(AFFIRMATION_SOUNDS)
        return ""

    def get_total_humanization_rate(self) -> float:
        """
        Calculate the approximate total humanization rate.

        This is a rough estimate — the actual rate depends on
        the interplay between different probabilities.
        """
        # P(at least one humanization) ≈ 1 - P(none)
        p_none = (
            (1 - self._config.filler_probability) *
            (1 - self._config.hesitation_probability) *
            (1 - self._config.emotional_probability) *
            (1 - self._config.pause_probability) *
            (1 - self._config.starter_probability) *
            (1 - self._config.thinking_probability)
        )
        return round(1 - p_none, 2)

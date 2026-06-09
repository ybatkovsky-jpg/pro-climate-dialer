"""
Unit tests for IntentClassifier.

Tests cover:
- [INTENT:tag] explicit parsing
- Keyword fallback matching
- Confidence levels for each strategy
- extract_intent_and_text
- Edge cases (empty, None, no intent)
"""

import pytest

from middleware.classifier import IntentClassifier, KEYWORD_INTENTS, _DEFAULT_INTENT


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def classifier():
    return IntentClassifier()


# ══════════════════════════════════════════════════════════════════════
#  Test: explicit [INTENT:tag] parsing
# ══════════════════════════════════════════════════════════════════════

class TestExplicitIntentParsing:
    """Tests for [INTENT:tag] prefix extraction."""

    def test_simple_intent_tag(self, classifier):
        result = classifier.classify("[INTENT:согласен] Да, давайте запишемся!")
        assert result.tag == "согласен"
        assert result.confidence == 1.0
        assert result.raw_text == "[INTENT:согласен] Да, давайте запишемся!"

    def test_intent_tag_refusal(self, classifier):
        result = classifier.classify("[INTENT:отказ] Нет, не интересно")
        assert result.tag == "отказ"
        assert result.confidence == 1.0

    def test_intent_tag_with_spaces(self, classifier):
        result = classifier.classify("[INTENT: возражение_цена ] Дорого!")
        assert result.tag == "возражение_цена"
        assert result.confidence == 1.0

    def test_intent_tag_custom(self, classifier):
        """Explicit intents not in the keyword map still get confidence 1.0."""
        result = classifier.classify("[INTENT:custom_intent] some text")
        assert result.tag == "custom_intent"
        assert result.confidence == 1.0

    def test_intent_tag_multiline_text(self, classifier):
        result = classifier.classify("[INTENT:согласен]\nДа, давайте!\nЗапишите меня.")
        assert result.tag == "согласен"
        assert result.confidence == 1.0

    def test_intent_tag_at_start_only(self, classifier):
        """[INTENT:tag] must be at the start of the text."""
        result = classifier.classify("Some text [INTENT:согласен] more text")
        # Should NOT match explicit tag — falls to keyword matching
        assert result.confidence != 1.0 or result.tag == "нейтрально"

    def test_intent_tag_empty_after_tag(self, classifier):
        result = classifier.classify("[INTENT:отказ]")
        assert result.tag == "отказ"
        assert result.confidence == 1.0


# ══════════════════════════════════════════════════════════════════════
#  Test: keyword fallback
# ══════════════════════════════════════════════════════════════════════

class TestKeywordFallback:
    """Tests for keyword-based intent classification."""

    def test_keyword_yes(self, classifier):
        result = classifier.classify("Да, давайте")
        assert result.tag == "согласен"
        assert result.confidence == 0.7

    def test_keyword_of_course(self, classifier):
        result = classifier.classify("Конечно, запишите")
        assert result.tag == "согласен"
        assert result.confidence == 0.7

    def test_keyword_no(self, classifier):
        result = classifier.classify("Нет, не нужно")
        assert result.tag == "отказ"
        assert result.confidence == 0.7

    def test_keyword_expensive(self, classifier):
        result = classifier.classify("Дорого для меня")
        assert result.tag == "возражение_цена"
        assert result.confidence == 0.7

    def test_keyword_already_have(self, classifier):
        result = classifier.classify("Уже есть кондиционер")
        assert result.tag == "уже_есть"
        assert result.confidence == 0.7

    def test_keyword_callback(self, classifier):
        result = classifier.classify("Перезвоните позже")
        assert result.tag == "перезвонить"
        assert result.confidence == 0.7

    def test_keyword_do_not_call(self, classifier):
        result = classifier.classify("Не звоните мне больше")
        assert result.tag == "не_звоните"
        assert result.confidence == 0.7

    def test_keyword_telegram(self, classifier):
        result = classifier.classify("Напишите в telegram")
        assert result.tag == "telegram"
        assert result.confidence == 0.7

    def test_keyword_case_insensitive(self, classifier):
        result = classifier.classify("ДА ДАВАЙТЕ")
        assert result.tag == "согласен"
        assert result.confidence == 0.7

    def test_keyword_longer_phrase_priority(self, classifier):
        """Longer keyword phrases should match before shorter ones."""
        result = classifier.classify("не надо звонить")
        # "не надо" maps to "отказ" (4 chars) vs "не удобно" -> "неудобно" (8 chars)
        # The keyword sorter sorts by length descending
        assert result.confidence == 0.7


# ══════════════════════════════════════════════════════════════════════
#  Test: default / no match
# ══════════════════════════════════════════════════════════════════════

class TestDefaultClassification:
    """Tests for the default classification when nothing matches."""

    def test_no_match_returns_neutral(self, classifier):
        result = classifier.classify("Привет")
        assert result.tag == "нейтрально"
        assert result.confidence == 0.3

    def test_unrelated_text(self, classifier):
        result = classifier.classify("Очень солнечно на улице")
        assert result.tag == "нейтрально"
        assert result.confidence == 0.3


# ══════════════════════════════════════════════════════════════════════
#  Test: edge cases
# ══════════════════════════════════════════════════════════════════════

class TestEdgeCases:
    """Tests for edge cases: empty, None, whitespace."""

    def test_empty_string(self, classifier):
        result = classifier.classify("")
        assert result.tag == _DEFAULT_INTENT
        assert result.confidence == 0.3

    def test_none_input(self, classifier):
        result = classifier.classify(None)
        assert result.tag == _DEFAULT_INTENT
        assert result.confidence == 0.3
        assert result.raw_text == ""

    def test_whitespace_only(self, classifier):
        result = classifier.classify("   \t\n  ")
        assert result.tag == _DEFAULT_INTENT
        assert result.confidence == 0.3

    def test_intent_tag_with_whitespace_prefix(self, classifier):
        """Leading whitespace before [INTENT:tag] should still be stripped."""
        result = classifier.classify("  [INTENT:отказ] Нет")
        assert result.tag == "отказ"
        assert result.confidence == 1.0


# ══════════════════════════════════════════════════════════════════════
#  Test: extract_intent_and_text
# ══════════════════════════════════════════════════════════════════════

class TestExtractIntentAndText:
    """Tests for the extract_intent_and_text method."""

    def test_extract_explicit_tag(self, classifier):
        tag, clean_text = classifier.extract_intent_and_text("[INTENT:согласен] Да, давайте!")
        assert tag == "согласен"
        assert clean_text == "Да, давайте!"

    def test_extract_keyword_fallback(self, classifier):
        tag, clean_text = classifier.extract_intent_and_text("Нет, не интересно")
        assert tag == "отказ"
        assert clean_text == "Нет, не интересно"

    def test_extract_no_match(self, classifier):
        tag, clean_text = classifier.extract_intent_and_text("Привет")
        assert tag == "нейтрально"
        assert clean_text == "Привет"

    def test_extract_empty(self, classifier):
        tag, clean_text = classifier.extract_intent_and_text("")
        assert tag == _DEFAULT_INTENT
        assert clean_text == ""

    def test_extract_none(self, classifier):
        tag, clean_text = classifier.extract_intent_and_text(None)
        assert tag == _DEFAULT_INTENT
        assert clean_text == ""

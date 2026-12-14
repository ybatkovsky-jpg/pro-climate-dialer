"""
Classifier — intent classification for text messages (MAX / Telegram).

When a text message comes in via ЧтоCRM, we need to classify the
customer's intent to decide the next action:
  - Schedule appointment
  - Send more info
  - Escalate to human
  - Auto-respond

Uses keyword matching for MVP, YandexGPT for v2.
"""

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class TextIntent(Enum):
    """Intents for text messages."""
    APPOINTMENT = "appointment"     # Wants to book/schedule
    QUESTION = "question"           # Has a question
    PRICE_INQUIRY = "price"         # Asking about price
    DO_NOT_CONTACT = "do_not_contact"  # Requires durable suppression outside classifier
    REFUSAL = "refusal"            # Not interested
    CALLBACK = "callback"          # Wants a call back
    CONFIRMATION = "confirmation"  # Confirming appointment
    RESCHEDULE = "reschedule"      # Wants to reschedule
    THANKS = "thanks"             # Thank you
    GREETING = "greeting"          # Hello / hi
    UNKNOWN = "unknown"            # Can't classify


@dataclass
class ClassificationResult:
    """Result of text intent classification."""
    intent: TextIntent
    confidence: float  # 0.0 - 1.0
    keywords_matched: list[str]
    suggested_action: str  # "auto_reply", "escalate", "schedule", "callback"


# ---------------------------------------------------------------------------
# Keyword patterns
# ---------------------------------------------------------------------------
INTENT_PATTERNS = {
    TextIntent.APPOINTMENT: [
        r"запи[шш]и", r"записать", r"приеду", r"хочу (заказать|установить)",
        r"замер", r"встреч", r"установ", r"заказ",
    ],
    TextIntent.QUESTION: [
        r"как(ой|ая|ие|)", r"скольк", r"когда", r"где", r"что (такое|это)",
        r"расскаж", r"подробн", r"узнать",
    ],
    TextIntent.PRICE_INQUIRY: [
        r"цен[аеу]", r"стоимост", r"скольк.*стои", r"дорого", r"дешев",
        r"по карману", r"рассрочк",
    ],
    TextIntent.REFUSAL: [
        r"не нужн", r"не интерес", r"отказыва", r"не хочу", r"передумал",
        r"нет спасиб", r"не актуальн",
    ],
    TextIntent.CALLBACK: [
        r"перезвони", r"позвони", r"набери", r"свяжитес", r"позже",
        r"другое время", r"удобнее",
    ],
    TextIntent.CONFIRMATION: [
        r"подтвержд", r"да.*,?приду", r"буду", r"конечно", r"соглас",
        r"жду", r"готов",
    ],
    TextIntent.RESCHEDULE: [
        r"перенес", r"другой день", r"не смогу", r"не получится",
        r"поменя",
    ],
    TextIntent.THANKS: [
        r"спасибо", r"благодар", r"отлично", r"хорошо",
    ],
    TextIntent.GREETING: [
        r"здравствуй", r"привет", r"добрый (день|вечер|утро)",
        r"хай", r"здоров",
    ],
}

# Suggested actions per intent
INTENT_ACTIONS = {
    TextIntent.APPOINTMENT: "escalate",
    TextIntent.QUESTION: "auto_reply",
    TextIntent.PRICE_INQUIRY: "auto_reply",
    TextIntent.REFUSAL: "escalate",
    TextIntent.DO_NOT_CONTACT: "escalate",
    TextIntent.CALLBACK: "escalate",
    TextIntent.CONFIRMATION: "escalate",
    TextIntent.RESCHEDULE: "escalate",
    TextIntent.THANKS: "auto_reply",
    TextIntent.GREETING: "auto_reply",
    TextIntent.UNKNOWN: "escalate",
}

# Auto-reply templates per intent
AUTO_REPLIES = {
    TextIntent.APPOINTMENT: (
        "Уточните, пожалуйста, удобные дату и время. Встреча пока не подтверждена."
    ),
    TextIntent.QUESTION: (
        "Уточните, пожалуйста, детали вопроса."
    ),
    TextIntent.PRICE_INQUIRY: (
        "Стоимость зависит от модели оборудования и условий монтажа. Нужен актуальный расчёт."
    ),
    TextIntent.DO_NOT_CONTACT: "Поняла, завершаю разговор.",
    TextIntent.REFUSAL: (
        "Понимаю! Если понадобимся — мы на связи. Хорошего дня! 🙂"
    ),
    TextIntent.CALLBACK: (
        "Укажите удобное время. Перезвон пока не подтверждён."
    ),
    TextIntent.CONFIRMATION: (
        "Пожалуйста, уточните детали встречи."
    ),
    TextIntent.RESCHEDULE: (
        "Укажите удобные день и время. Перенос пока не подтверждён."
    ),
    TextIntent.THANKS: (
        "Пожалуйста! Обращайтесь, если будут вопросы. 😊"
    ),
    TextIntent.GREETING: (
        "Здравствуйте! Про Климат на связи. Чем могу помочь? 😊"
    ),
    TextIntent.UNKNOWN: (
        "Уточните, пожалуйста, ваш вопрос."
    ),
}


class TextClassifier:
    """
    Classifies text messages by intent using keyword matching.

    MVP: regex-based classification with confidence scoring.
    V2: YandexGPT-based classification for more nuanced understanding.
    """

    def classify(self, text: str) -> ClassificationResult:
        """
        Classify a text message and determine intent.

        Args:
            text: Incoming message text

        Returns:
            ClassificationResult with intent, confidence, and suggested action
        """
        if not isinstance(text, str) or not text.strip():
            return ClassificationResult(
                intent=TextIntent.UNKNOWN,
                confidence=0.0,
                keywords_matched=[],
                suggested_action="escalate",
            )

        text_lower = text.lower().replace("ё", "е").strip()
        # Explicit opt-out/refusal must win over incidental sales keywords.
        # This is classification, not a persisted CRM opt-out.
        stop = re.search(r"\b(?:не звоните|не надо звонить|не звонить|не беспокойте|не связывайтесь|не пишите|не надо писать|удалите мой номер|не присылайте)\b", text_lower)
        if stop:
            return ClassificationResult(TextIntent.DO_NOT_CONTACT, 1.0, [stop.group()], "escalate")
        refusal = re.search(r"\b(?:не нуж(?:ен|н\w*)|не интерес\w*|отказыва\w*|не хочу|передумал\w*|не актуальн\w*|нет[ ,]+спасибо)\b", text_lower)
        if refusal:
            return ClassificationResult(TextIntent.REFUSAL, 1.0, [refusal.group()], "escalate")
        price = re.search(r"\b(?:цен[аеуы]|стоимост\w*|сколько\s+стоит|дорого|дешев\w*)\b", text_lower)
        if price:
            return ClassificationResult(TextIntent.PRICE_INQUIRY, 1.0, [price.group()], "auto_reply")

        confirmation = re.search(r"\bподтверждаю\b", text_lower)
        if confirmation:
            return ClassificationResult(TextIntent.CONFIRMATION, 1.0, [confirmation.group()], "escalate")

        # Score each intent by number of pattern matches
        scores: dict[TextIntent, float] = {}
        matched_keywords: dict[TextIntent, list[str]] = {}

        for intent, patterns in INTENT_PATTERNS.items():
            score = 0.0
            matches = []
            for pattern in patterns:
                match = re.search(pattern, text_lower)
                if match:
                    score += 1.0
                    matches.append(match.group())

            if score > 0:
                scores[intent] = score
                matched_keywords[intent] = matches

        if not scores:
            return ClassificationResult(
                intent=TextIntent.UNKNOWN,
                confidence=0.1,
                keywords_matched=[],
                suggested_action="escalate",
            )

        # Find the best intent
        best_intent = max(scores, key=scores.get)
        best_score = scores[best_intent]
        total_score = sum(scores.values())

        # Confidence = best_score / total_score (normalized)
        confidence = min(best_score / max(total_score, 1.0), 1.0)

        # Boost confidence if multiple patterns matched
        if best_score >= 2:
            confidence = min(confidence * 1.3, 1.0)

        return ClassificationResult(
            intent=best_intent,
            confidence=round(confidence, 2),
            keywords_matched=matched_keywords.get(best_intent, []),
            suggested_action=INTENT_ACTIONS.get(best_intent, "escalate"),
        )

    def get_auto_reply(self, intent: TextIntent) -> str:
        """Get an auto-reply template for the given intent."""
        return AUTO_REPLIES.get(intent, AUTO_REPLIES[TextIntent.UNKNOWN])


# Singleton
text_classifier = TextClassifier()

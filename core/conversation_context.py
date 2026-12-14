"""Bounded per-session conversation; no user-controlled roles or tool actions."""
import re
from collections import deque

# Strip complete and unterminated reserved tags, including Russian system tags.
TAG = re.compile(r"\[(?:\s*(?:INTENT|SYSTEM|ASSISTANT|USER|TOOL|СИСТЕМА|ИНТЕНТ)\s*:)[^\]\r\n]*(?:\]|$)", re.I)
ROLE_MARKER = re.compile(r"<\|[^<>\r\n]{1,64}\|>")


def clean_text(text):
    if not isinstance(text, str):
        raise ValueError("invalid conversation text")
    return ROLE_MARKER.sub(" ", TAG.sub(" ", text)).strip()


class ConversationWindow:
    MAX_TURNS = 6
    MAX_HISTORY_CHARS = 6000

    def __init__(self):
        self._turns = deque()

    def messages(self, system, current):
        if not isinstance(system, str) or not system or len(system) > 16000:
            raise ValueError("invalid system prompt")
        if not isinstance(current, str) or len(current) > 4000:
            raise ValueError("invalid transcript")
        current = clean_text(current)
        return [{"role": "system", "content": system},
                *[{"role": role, "content": value} for pair in self._turns for role, value in pair],
                {"role": "user", "content": current}]

    def remember(self, user, assistant):
        pair = (("user", clean_text(user)[-2000:]), ("assistant", clean_text(assistant)[-2000:]))
        self._turns.append(pair)
        while len(self._turns) > self.MAX_TURNS or sum(len(value) for pair in self._turns for _, value in pair) > self.MAX_HISTORY_CHARS:
            self._turns.popleft()


# Free-form text is not a trusted commercial source. In the actual local
# staging/lab speech route, only these exact noncommittal questions may play.
SAFE_QUESTIONS = frozenset({
    "Чем могу помочь?", "Уточните, пожалуйста, ваш вопрос.",
    "Подскажите, нужен кондиционер, монтаж или обслуживание?",
    "Какая примерно площадь помещения?", "В каком городе находится объект?",
    "Когда планируете выполнить работы?",
})
SAFE_FALLBACK = "Не могу подтвердить эти сведения. Требуется уточнение специалистом."


def safe_draft(text):
    return text.strip() if text.strip() in SAFE_QUESTIONS else SAFE_FALLBACK

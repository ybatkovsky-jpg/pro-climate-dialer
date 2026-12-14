"""Conservative first-contact qualification for the staged local voice loop.

Speech is a fixed, approved-style template, not a model-generated financial
commitment. Raw answers are saved only through an explicitly configured private staging store.
No CRM or callback is created.
Only advance a question when playback completed at the transport boundary.
"""
import re
import asyncio
from .streaming_contracts import SpokenDelta
from .conversation_context import clean_text

GREETING = "Добрый день! Это автоматический помощник компании Про Климат. Вам удобно сейчас говорить о кондиционировании?"
QUESTIONS = {
    "need": "Подскажите, нужен кондиционер, монтаж или обслуживание?",
    "area": "Какая примерно площадь помещения?",
    "city": "В каком городе находится объект?",
    "timing": "Когда планируете выполнить работы?",
    "contact": "Хотите, чтобы специалист уточнил детали и стоимость? Разрешаете передать ему запрос на связь с вами?",
}
ORDER = tuple(QUESTIONS)

STOP = re.compile(r"\b(?:не звоните|больше не звоните|не надо звонить|не беспокойте|удалите (?:мой )?номер|не связывайтесь)\b")
REFUSE = re.compile(r"^(?:нет(?:[,.! ]+спасибо)?|не интересно|не нужно|не надо|отказываюсь|не хочу)\s*[.!?]*$")
YES = re.compile(r"^(?:да|да конечно|конечно|согласен|согласна|разрешаю|да разрешаю|удобно|да удобно|можно|да можно)\s*[.!?]*$")
BUSY = re.compile(r"\b(?:занят[а]?|неудобно|не удобно|нет времени|перезвоните|позже)\b")
PRICE = re.compile(r"\b(?:сколько|стоимость|цен[ауеы]|дорого|дешевле|прайс|скидк\w*)\b")
HUMAN = re.compile(r"\b(?:оператор(?:а|у|ом)?|живого человека|специалист(?:а|у|ом)?|менеджер(?:а|у|ом)?)\b")


def normalized(text):
    return " ".join(text.lower().replace("ё", "е").replace(",", " ").split())


class QualificationDialogue:
    """One per call. No tool writes. Explicit yes only to a completed question."""

    def __init__(self, persist=None, catalog=None):
        self.persist = persist
        self.catalog = catalog
        self.catalog_observation = None
        self.stage = "permission"
        self.question_delivered = False
        self.pending_question = None
        self.terminal = False
        self.outcome = "incomplete"
        self.answers = {}
        self.contact_consent = False
        self.opt_out = False
        self.repairs = 0
        self.objections = 0
        self.specialist_requested = False
        self.conversation_consent = False
        self.terminal_reason = None

    def greeting_played(self):
        if self.stage == "permission" and not self.terminal:
            self.question_delivered = True

    def on_response_played(self):
        if self.pending_question == self.stage and not self.terminal:
            self.question_delivered = True
        self.pending_question = None

    def on_response_interrupted(self):
        self.pending_question = None
        self.question_delivered = False

    def question(self, prefix=""):
        self.pending_question = self.stage
        question = GREETING if self.stage == "permission" else QUESTIONS[self.stage]
        return (prefix + " " + question).strip()

    def finish(self, outcome, phrase):
        self.terminal = True
        self.outcome = outcome
        self.terminal_reason = 'specialist_requested' if self.specialist_requested and outcome == 'qualified_draft' else outcome
        self.pending_question = None
        self.question_delivered = False
        return phrase

    def repair(self, prefix=''):
        self.objections += 1
        if self.objections >= 3:
            return self.finish('needs_review', 'Спасибо за ваше время. До свидания.')
        return self.question(prefix)

    def decide(self, transcript):
        if not isinstance(transcript, str) or not transcript.strip() or len(transcript) > 4000:
            raise ValueError("invalid customer utterance")
        transcript = clean_text(transcript)
        t = normalized(transcript)
        if self.terminal:
            raise RuntimeError("dialogue already terminal")
        if not t:
            return self.repair('Уточните, пожалуйста.')
        # A clear opt-out overrides all other intents, including a price question.
        if STOP.search(t):
            self.opt_out = True
            self.contact_consent = False
            return self.finish("do_not_contact_requested", "Поняла, завершаю разговор. До свидания.")
        if REFUSE.fullmatch(t) or re.search(r"\b(?:не интересует|не нужен кондиционер|не хочу разговаривать)\b", t):
            return self.finish("declined", "Поняла, спасибо за ваше время. До свидания.")
        if BUSY.search(t):
            # No implied appointment or permission to call again.
            return self.finish("callback_requested_unconfirmed" if re.search(r"\bперезвоните\b", t) else "unavailable",
                               "Понимаю. Время перезвона пока не подтверждено. До свидания.")
        if HUMAN.search(t):
            self.specialist_requested = True
            self.stage = "contact"
            self.question_delivered = False
            return self.repair("Могу зафиксировать запрос на специалиста.")
        if PRICE.search(t):
            self.question_delivered = False
            return self.repair("Точная цена зависит от оборудования и условий монтажа. Без подтверждённого расчёта сумму не назову.")
        if not self.question_delivered:
            return self.repair()
        self.question_delivered = False
        if self.stage in ("permission", "contact"):
            if not YES.fullmatch(t):
                self.repairs += 1
                if self.repairs >= 2:
                    return self.finish("needs_review", "Не буду считать это согласием. Спасибо, до свидания.")
                return self.question("Уточните, пожалуйста, да или нет.")
            self.repairs = 0
            if self.stage == "permission":
                self.conversation_consent = True
                self.stage = "need"
                return self.question()
            self.contact_consent = True
            return self.finish("qualified_draft", "Спасибо. Ваш запрос зафиксирован в тестовом диалоге. Заявка пока не отправлена.")
        # Store bounded verbatim answers, not invented or normalized technical data.
        # Bare yes/no, requests and unclear fragments cannot become field values.
        if YES.fullmatch(t) or len(t) < 2 or "?" in transcript:
            return self.repair("Уточните, пожалуйста.")
        if self.stage == "area" and not re.search(r"\d|метр|квадрат|не знаю|не помню", t):
            return self.repair("Можно указать примерную площадь или сказать, что она неизвестна.")
        self.answers[self.stage] = transcript.strip()[:500]
        self.stage = ORDER[ORDER.index(self.stage) + 1]
        return self.question()

    def snapshot(self):
        return {**self.summary(), "stage": self.stage,
                "dialogue_terminal": self.terminal, "answers": dict(self.answers),
                "catalog_observation": self.catalog_observation}

    async def save(self):
        if self.persist is None:
            return
        # A hangup during a database commit must not cancel an observed opt-out.
        # The store verifies that the same session still owns the reservation.
        task = asyncio.create_task(self.persist(self.snapshot()))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def generate(self, transcript):
        phrase = self.decide(transcript)
        transcript = clean_text(transcript)
        # Only the existing price branch may invoke a read-only source. An
        # exact spoken model code is required; do not send whole transcripts.
        self.catalog_observation = None
        if (self.catalog is not None and not self.terminal and self.stage != "permission"
                and phrase.startswith("Точная цена зависит")):
            from .commercial_sources import CommercialUnavailable, valid_sku
            match = re.fullmatch(
                r"\s*(?:цена|стоимость|сколько стоит)\s+(?:модели|модель|артикул|артикула)\s+([A-Za-z0-9._/-]+)\s*[?!.]?\s*",
                transcript, re.IGNORECASE)
            if match and valid_sku(match.group(1).rstrip(".")):
                try:
                    observation = await self.catalog.price_by_sku(match.group(1).rstrip("."))
                except CommercialUnavailable:
                    phrase = self.question("Не удалось подтвердить цену этого артикула. Не буду называть приблизительную сумму.")
                else:
                    self.catalog_observation = observation
                    from decimal import Decimal
                    amount = Decimal(observation["price"])
                    whole, kopecks = divmod(int(amount * 100), 100)
                    spoken_price = f"{whole} рублей"
                    if kopecks:
                        spoken_price += f" {kopecks} копеек"
                    phrase = self.question("По текущему каталогу оборудование стоит " + spoken_price +
                                           ". Монтаж рассчитывается отдельно. Это не окончательное предложение.")
        await self.save()
        yield SpokenDelta(phrase)

    def summary(self):
        # No raw caller speech in routine logs. Full snapshot is private.
        return {"scenario": "qualification_v1", "outcome": self.outcome,
                "captured_fields": sorted(self.answers),
                "contact_consent_observed": self.contact_consent,
                "opt_out_requested": self.opt_out,
                "conversation_consent_observed": self.conversation_consent,
                "specialist_requested": self.specialist_requested,
                "terminal_reason": self.terminal_reason,
                "transfer_confirmed": False, "callback_confirmed": False,
                "application_confirmed": False,
                "crm_written": False, "appointment_booked": False,
                "price_confirmed": False,
                "catalog_price_observed": self.catalog_observation is not None}

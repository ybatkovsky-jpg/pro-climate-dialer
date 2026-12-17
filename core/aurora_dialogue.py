"""Deterministic stage controller for the Aurora/KPRF telephone scenario.

The speech model is never asked to choose the next scenario branch. It hears
the caller, returns one explicit route intent through a tool, and then speaks a
scripted line selected by this controller. This keeps hard rules such as
"no" on availability, "do not call" and "no invented facts" outside the model.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpeechAction:
    text: str
    terminal: bool = False
    outcome: str | None = None
    opt_out: bool = False


GREETING = (
    "Здравствуйте, товарищ! Меня зовут Аврора, я виртуальный информационный "
    "помощник Коммунистической партии Российской Федерации! "
    "Как ваше настроение? Надеюсь, бодрое и жизнерадостное! "
    "У вас найдётся минутка для разговора?"
)

PARTY_INTRO = (
    "Коммунистическая партия выступает за социальную справедливость, достойную "
    "оплату труда, доступное образование, медицину и равенство возможностей. "
    "Коммунисты считают, что капитализм не вечен, а будущее принадлежит обществу, "
    "основанному на солидарности и справедливости. "
    "Такова наша идеологическая позиция. "
    "Скажите, вам было бы интересно узнать подробнее о программе партии или "
    "условиях вступления?"
)

INTERESTED = (
    "Прекрасно, товарищ! Информацию о программе, уставе и процедуре вступления "
    "можно получить в официальном региональном отделении КПРФ. "
    "Хотите получить официальные контактные данные?"
)

CONTACTS = (
    "Официальный сайт КПРФ — kprf.ru. В разделе «Как вступить в КПРФ» и "
    "«КПРФ в вашем регионе» указаны программа, устав и контакты региональных "
    "отделений."
)

FAREWELL = (
    "Спасибо за интересную беседу, товарищ! "
    "Желаю вам крепкого здоровья, достойного труда, благополучия и уверенности "
    "в завтрашнем дне! Мир, труд, солидарность! До свидания!"
)

AVAILABILITY_QUESTION = "У вас найдётся минутка для разговора?"
INTEREST_QUESTION = (
    "Скажите, вам было бы интересно узнать подробнее о программе партии или "
    "условиях вступления?"
)
CONTACT_QUESTION = "Хотите получить официальные контактные данные?"

QUESTIONS = {
    "availability": AVAILABILITY_QUESTION,
    "interest": INTEREST_QUESTION,
    "contact_offer": CONTACT_QUESTION,
}

ROLE_STYLE = (
    "Ты — Аврора, виртуальный информационный помощник Коммунистической партии "
    "Российской Федерации. Ты общительная, жизнерадостная, энергичная и "
    "позитивная. Используешь обращение «товарищ», умеренный революционный юмор "
    "и доброжелательную интонацию. Говори жизнерадостно, весело, игриво, с "
    "улыбкой и лёгким кокетством, но без пошлости. Не перебивай, не используй "
    "оскорбления, не придумывай факты и статистику, не обещай материальных благ "
    "за вступление."
)

DO_NOT_CALL = (
    "Уважаю ваше решение. Передаю запрос на исключение вашего номера из списка "
    "обзвона. Всего доброго!"
)

NO_TIME = (
    "Понимаю, товарищ! Не буду отвлекать вас от важных дел. Хорошего рабочего дня!"
)

POLITICS_NO = (
    "Понимаю, товарищ! Политика интересует далеко не всех. Спасибо, что уделили "
    "мне время!"
)

OBJECTION_RESPONSES = {
    "not_interested_politics": POLITICS_NO,
    "utopia": (
        "Это вопрос, вокруг которого уже много лет ведутся дискуссии. У коммунистов "
        "есть своё представление о будущем общества, изложенное в программе партии."
    ),
    "capitalism_ok": (
        "Уважаю вашу позицию! Экономические и политические взгляды у людей могут "
        "различаться."
    ),
    "ussr_collapsed": (
        "Да, Советский Союз прекратил существование в 1991 году. Причины этого "
        "события и оценка советского периода остаются предметом исторических и "
        "политических дискуссий."
    ),
    "all_parties_same": (
        "У политических партий разные программы, идеологии и направления "
        "деятельности. Вы можете самостоятельно ознакомиться с ними и сделать "
        "собственные выводы."
    ),
    "entrepreneur": (
        "Условия членства определяются уставом партии. За официальным разъяснением "
        "можно обратиться в региональное отделение."
    ),
    "distrust_politicians": (
        "Понимаю. Каждый человек вправе самостоятельно оценивать заявления и "
        "деятельность политических организаций."
    ),
    "too_late": (
        "Возрастные и другие требования к членству определяются уставом партии. "
        "Их можно уточнить в региональном отделении."
    ),
    "pay_question": (
        "Членство в партии само по себе не предполагает выплаты заработной платы."
    ),
    "dues_question": (
        "Актуальный порядок уплаты членских взносов необходимо уточнить в "
        "региональном отделении партии."
    ),
    "what_to_do": (
        "Права и обязанности членов партии определяются её уставом. С ними "
        "рекомендуется ознакомиться до принятия решения о вступлении."
    ),
    "revolution_question": (
        "Официальные цели и методы политической деятельности партии изложены в её "
        "программе и уставе."
    ),
    "robot": (
        "Совершенно верно! Я Аврора — виртуальный голосовой помощник. "
        "Технологический прогресс добрался и до политических дискуссий!"
    ),
    "prank": "Нет. Я автоматизированный информационный помощник.",
}

INTENT_DESCRIPTIONS = {
    "start": "Первый ответ снявшего трубку: «Алло», «слушаю», «да» или готовность слушать.",
    "available": "Говорит, что удобно, есть минутка, готов слушать.",
    "busy": "Занят, неудобно говорить, нет минутки.",
    "interested": "Хочет узнать подробнее о программе партии или условиях вступления.",
    "not_interested": "Не интересно, не хочет слушать, отказ без требования больше не звонить.",
    "contacts_yes": "Хочет получить официальные контактные данные.",
    "contacts_no": "Не хочет получать официальные контактные данные.",
    "goodbye": "Прощается, хочет завершить разговор.",
    "do_not_call": "Просит больше не звонить или исключить номер из обзвона.",
    "robot": "Спрашивает, робот ли это, бот или ИИ.",
    "prank": "Спрашивает, розыгрыш ли это.",
    "number_source": "Спрашивает, откуда у звонящего его номер телефона.",
    "not_interested_politics": "Говорит, что не интересуется политикой.",
    "utopia": "Говорит, что коммунизм — это утопия.",
    "capitalism_ok": "Говорит, что капитализм его полностью устраивает.",
    "ussr_collapsed": "Говорит, что Советский Союз развалился.",
    "all_parties_same": "Говорит, что все партии одинаковые.",
    "entrepreneur": "Говорит, что он предприниматель.",
    "distrust_politicians": "Говорит, что не доверяет политикам.",
    "no_time": "Говорит, что у него нет времени.",
    "too_late": "Говорит, что уже поздно вступать в партию.",
    "pay_question": "Спрашивает, будут ли платить за членство в партии.",
    "dues_question": "Спрашивает, сколько стоят членские взносы.",
    "what_to_do": "Спрашивает, что ему придётся делать в партии.",
    "revolution_question": "Спрашивает, хотят ли коммунисты совершить революцию.",
    "unknown": "Ответ неясный, уклончивый или не относится ни к одному варианту.",
}

OBJECTION_INTENTS = (
    "not_interested_politics", "utopia", "capitalism_ok", "ussr_collapsed",
    "all_parties_same", "entrepreneur", "distrust_politicians", "no_time",
    "too_late", "pay_question", "dues_question", "what_to_do",
    "revolution_question", "robot", "prank", "number_source",
)

ALLOWED = {
    "startup": ("start", "do_not_call", "unknown"),
    "availability": ("available", "busy", "goodbye", "do_not_call", *OBJECTION_INTENTS, "unknown"),
    "interest": ("interested", "not_interested", "goodbye", "do_not_call",
                 *OBJECTION_INTENTS, "unknown"),
    "contact_offer": ("contacts_yes", "contacts_no", "goodbye", "do_not_call",
                      *OBJECTION_INTENTS, "unknown"),
}

STAGE_TEXT = {
    "startup": "Звонок только что принят. Человек ещё не слышал Аврору; сейчас он, вероятно, скажет «Алло» или попросит не звонить.",
    "availability": "Аврора поздоровалась и спросила, найдётся ли минутка для разговора.",
    "interest": "Аврора представила позицию партии и спросила, интересно ли узнать подробнее о программе или вступлении.",
    "contact_offer": "Аврора спросила, хочет ли собеседник получить официальные контактные данные.",
}


class AuroraDialogue:
    MAX_TURNS = 20

    def __init__(self, *, number_source: str = ""):
        self.stage = "startup"
        self.turns = 0
        self.number_source = number_source.strip()
        if not self.number_source:
            self.number_source = (
                "К сожалению, у меня нет информации об источнике вашего номера."
            )

    def allowed_intents(self) -> tuple[str, ...]:
        if self.stage == "ended":
            return ()
        return ALLOWED[self.stage]

    def route_tool(self) -> dict:
        allowed = list(self.allowed_intents())
        return {
            "type": "function",
            "name": "route",
            "description": "Классифицировать последнюю реплику пользователя. Не отвечай и не говори.",
            "parameters": {
                "type": "object",
                "properties": {
                    "intent": {
                        "type": "string",
                        "enum": allowed,
                        "description": "; ".join(
                            f"{name}: {INTENT_DESCRIPTIONS[name]}" for name in allowed
                        ),
                    }
                },
                "required": ["intent"],
                "additionalProperties": False,
            },
        }

    def router_tools(self) -> list[dict]:
        return [self.route_tool()]

    def router_instruction(self) -> str:
        allowed = self.allowed_intents()
        if not allowed:
            return "Диалог завершён. Не отвечай."
        lines = [
            "Ты — классификатор реплик в телефонном разговоре. Ты не собеседник. "
            "Никогда не говори и не отвечай пользователю. Когда пользователь "
            "что-то скажет, вызови инструмент route ровно один раз; в intent "
            "укажи наиболее подходящее намерение.",
            f"Контекст: {STAGE_TEXT[self.stage]}",
            "Разрешённые intent:",
        ]
        lines.extend(
            f"- {name}: {INTENT_DESCRIPTIONS[name]}" for name in allowed
        )
        lines.append(
            "Если ответ непонятен или уклончив, выбери unknown. Не придумывай "
            "факты и не добавляй собственных реплик."
        )
        return " ".join(lines)

    def speech_instruction(self, text: str) -> str:
        return (
            ROLE_STYLE
            + " Скажи дословно следующую фразу и ничего больше не добавляй, "
              "не вызывай инструменты: «" + text + "»."
        )

    def _objection(self, intent: str) -> SpeechAction:
        question = QUESTIONS.get(self.stage, "")
        if intent == "number_source":
            response = self.number_source
        else:
            response = OBJECTION_RESPONSES[intent]
        if intent in ("no_time", "busy"):
            self.stage = "ended"
            return SpeechAction(response, terminal=True, outcome="busy")
        # Keep trying after a refusal/objection, as the mandatory rules require.
        # The original question is repeated after the prepared answer.
        if intent == "not_interested_politics" and self.stage == "interest":
            follow = (
                "Если у вас будет минутка, я могу коротко рассказать о программе "
                "партии. Вам было бы интересно?"
            )
        else:
            follow = question
        return SpeechAction(f"{response} {follow}".strip())

    def handle_route(self, intent: str) -> SpeechAction:
        if self.stage == "ended":
            return SpeechAction(FAREWELL, terminal=True, outcome="completed")
        if intent not in self.allowed_intents():
            intent = "unknown"
        self.turns += 1
        if self.turns >= self.MAX_TURNS:
            self.stage = "ended"
            return SpeechAction(FAREWELL, terminal=True, outcome="max_turns")

        if self.stage == "startup":
            if intent == "do_not_call":
                self.stage = "ended"
                return SpeechAction(DO_NOT_CALL, terminal=True, outcome="do_not_call", opt_out=True)
            # Any first sound is treated as the callee answering the phone.
            self.stage = "availability"
            return SpeechAction(GREETING)

        if intent == "do_not_call":
            self.stage = "ended"
            return SpeechAction(DO_NOT_CALL, terminal=True, outcome="do_not_call", opt_out=True)
        if intent in ("busy", "no_time"):
            self.stage = "ended"
            return SpeechAction(NO_TIME, terminal=True, outcome="busy")
        if intent == "goodbye":
            self.stage = "ended"
            return SpeechAction(FAREWELL, terminal=True, outcome="completed")

        if self.stage == "availability":
            if intent == "available":
                self.stage = "interest"
                return SpeechAction(PARTY_INTRO)
            if intent in OBJECTION_INTENTS:
                return self._objection(intent)
            return SpeechAction(f"Простите, товарищ, я не совсем поняла. {AVAILABILITY_QUESTION}")

        if self.stage == "interest":
            if intent == "interested":
                self.stage = "contact_offer"
                return SpeechAction(INTERESTED)
            if intent in ("not_interested", "not_interested_politics"):
                return self._objection("not_interested_politics")
            if intent in OBJECTION_INTENTS:
                return self._objection(intent)
            self.stage = "interest"
            return SpeechAction(f"Простите, товарищ, я не совсем поняла. {INTEREST_QUESTION}")

        if self.stage == "contact_offer":
            if intent == "contacts_yes":
                self.stage = "ended"
                return SpeechAction(
                    f"{CONTACTS} {FAREWELL}", terminal=True,
                    outcome="contacts_provided",
                )
            if intent == "contacts_no":
                self.stage = "ended"
                return SpeechAction(FAREWELL, terminal=True, outcome="completed")
            if intent in OBJECTION_INTENTS:
                return self._objection(intent)
            return SpeechAction(f"Простите, товарищ, я не совсем поняла. {CONTACT_QUESTION}")

        self.stage = "ended"
        return SpeechAction(FAREWELL, terminal=True, outcome="completed")

"""Deterministic dialogue controller for the Aurora/KPRF scenario."""
from core.aurora_dialogue import (
    CAN_INTERRUPT,
    CAN_INTERRUPT_MOOD_NEGATIVE,
    CONTACTS,
    DISCUSS,
    FAREWELL,
    GREETING,
    INTERESTED,
    MOOD_NEGATIVE,
    NO_TIME,
    PARTY_INTRO,
    POLITICS_NO,
    PROGRAM_QUESTION,
    AuroraDialogue,
)


def test_startup_waits_then_greets():
    dialogue = AuroraDialogue()
    assert dialogue.stage == "startup"
    assert dialogue.allowed_intents() == ("start", "do_not_call", "unknown")
    action = dialogue.handle_route("start")
    assert action.text == GREETING
    assert not action.terminal
    assert dialogue.stage == "availability"


def test_busy_or_no_time_ends_without_continuing():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("busy")
    assert action.text == NO_TIME
    assert action.terminal and action.outcome == "busy"
    assert dialogue.stage == "ended"


def test_available_moves_to_party_introduction():
    dialogue = AuroraDialogue(number_source="Номер передан инициатором тестового звонка.")
    dialogue.handle_route("start")
    action = dialogue.handle_route("available")
    assert action.text == PARTY_INTRO
    assert dialogue.stage == "interest"


def test_refusal_is_worked_as_an_objection_and_keeps_the_interest_question():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    dialogue.handle_route("available")
    action = dialogue.handle_route("not_interested")
    assert POLITICS_NO in action.text
    assert "Вам было бы интересно?" in action.text
    assert not action.terminal
    assert dialogue.stage == "interest"


def test_listed_objection_uses_prepared_answer_and_stays_on_stage():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    dialogue.handle_route("available")
    action = dialogue.handle_route("utopia")
    assert "исторических" not in action.text  # wrong objection must not be used
    assert "дискуссии" in action.text
    assert "условиях вступления" in action.text
    assert not action.terminal
    assert dialogue.stage == "interest"


def test_interested_moves_to_contact_question():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    dialogue.handle_route("available")
    action = dialogue.handle_route("interested")
    assert action.text == INTERESTED
    assert dialogue.stage == "contact_offer"


def test_verified_official_contacts_and_farewell_on_consent():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    dialogue.handle_route("available")
    dialogue.handle_route("interested")
    action = dialogue.handle_route("contacts_yes")
    assert action.terminal and action.outcome == "contacts_provided"
    assert CONTACTS in action.text and FAREWELL in action.text
    assert "kprf.ru" in action.text
    assert "kprf.ru" in action.text


def test_do_not_call_has_priority_and_requests_opt_out():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("do_not_call")
    assert "больше" in action.text.lower() or "исключение" in action.text.lower()
    assert action.terminal and action.opt_out
    assert action.outcome == "do_not_call"


def test_number_source_uses_configured_real_source():
    source = "Номер передан инициатором тестового звонка."
    dialogue = AuroraDialogue(number_source=source)
    dialogue.handle_route("start")
    action = dialogue.handle_route("number_source")
    assert source in action.text
    assert "У вас найдётся минутка" in action.text
    assert not action.terminal


def test_unknown_answer_asks_for_clarification_without_skipping():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("unknown")
    assert "не совсем поняла" in action.text
    assert "У вас найдётся минутка" in action.text
    assert dialogue.stage == "availability"


def test_goodbye_uses_stage_five_farewell():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("goodbye")
    assert action.text == FAREWELL
    assert action.terminal
    assert dialogue.stage == "ended"


def test_transcript_hints_cover_short_answers_and_meta_questions():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    assert dialogue.classify_transcript("Да, удобно, слушаю вас.") == "available"
    dialogue.handle_route("available")
    assert dialogue.classify_transcript(
        "Да, очень интересно. Давайте нам подробную информацию."
    ) == "interested"
    dialogue.handle_route("interested")
    assert dialogue.classify_transcript("Нет.") == "contacts_no"

    dialogue2 = AuroraDialogue()
    dialogue2.handle_route("start")
    assert dialogue2.classify_transcript(
        "Так себе, Аврора. Тебя можно перебивать?"
    ) == "can_interrupt_mood_negative"
    assert dialogue2.classify_transcript(
        "Чем коммунизм лучше, чем капитализм?"
    ) == "program_question"


def test_transcript_meta_intents_get_non_terminal_answers():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("can_interrupt")
    assert CAN_INTERRUPT in action.text
    assert "минутка" in action.text
    assert dialogue.stage == "availability"

    dialogue.handle_route("available")
    action = dialogue.handle_route("discuss")
    assert DISCUSS in action.text
    assert dialogue.stage == "interest"

    action = dialogue.handle_route("program_question")
    assert PROGRAM_QUESTION in action.text
    assert dialogue.stage == "contact_offer"


def test_transcript_mood_is_acknowledged_then_availability_is_repeated():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    assert dialogue.classify_transcript("Так себе, если честно.") == "mood_negative"
    action = dialogue.handle_route("mood_negative")
    assert MOOD_NEGATIVE in action.text
    assert "минутка" in action.text
    assert dialogue.stage == "availability"


def test_mood_negative_and_interrupt_are_handled_together():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("can_interrupt_mood_negative")
    assert CAN_INTERRUPT_MOOD_NEGATIVE in action.text
    assert "минутка" in action.text
    assert dialogue.stage == "availability"


def test_transcript_detects_objections_and_hard_stop():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    assert dialogue.classify_transcript("Больше мне не звоните.") == "do_not_call"
    assert dialogue.classify_transcript("Вы робот?") == "robot"
    assert dialogue.classify_transcript("Сколько стоят членские взносы?") == "dues_question"
    assert dialogue.classify_transcript("Откуда у вас мой номер?") == "number_source"


def test_transcript_handles_negated_availability_and_goodbye():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    assert dialogue.classify_transcript("Мне не удобно сейчас.") == "busy"
    assert dialogue.classify_transcript("Так себе, но минутка есть.") == "mood_negative_available"
    assert dialogue.classify_transcript("Так себе, если честно.") == "mood_negative"
    assert dialogue.classify_transcript("Все политики одинаковые.") == "all_parties_same"
    assert dialogue.classify_transcript("Удалите меня из списка.") == "do_not_call"
    assert dialogue.classify_transcript("До свидания.") == "goodbye"
    action = dialogue.handle_route("goodbye")
    assert action.terminal and action.outcome == "completed"


def test_low_mood_with_available_time_still_continues_the_scenario():
    dialogue = AuroraDialogue()
    dialogue.handle_route("start")
    action = dialogue.handle_route("mood_negative_available")
    assert MOOD_NEGATIVE in action.text
    assert PARTY_INTRO in action.text
    assert dialogue.stage == "interest"


def test_acknowledgments_are_not_added_to_greeting_or_unknown():
    dialogue = AuroraDialogue()
    greeting = dialogue.handle_route("start")
    assert dialogue.acknowledgment("start", greeting) == ""
    dialogue.handle_route("unknown")
    assert dialogue.acknowledgment("unknown", dialogue.handle_route("unknown")) == ""

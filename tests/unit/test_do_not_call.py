from core.do_not_call import add_number, is_blocked, load_numbers, normalize_number


def test_normalizes_punctuation_and_leading_eight():
    assert normalize_number("+7 (999) 000-00-01") == "79990000001"
    assert normalize_number("89990000001") == "79990000001"


def test_add_is_idempotent_and_persists(tmp_path):
    target = tmp_path / "state.do-not-call.json"
    assert not is_blocked(target, "89990000001")
    assert add_number(target, "89990000001") is True
    assert add_number(target, "+7 999 000-00-01") is False
    assert is_blocked(target, "79990000001")
    assert load_numbers(target) == {"79990000001"}


def test_normalizes_eight_with_hyphens():
    assert normalize_number("8-999-000-00-01") == "79990000001"

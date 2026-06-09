"""
Unit tests for channel routing based on DEF codes.

Tests cover:
- МТС numbers → MAX channel
- Other operators → Telegram channel
- Phone validation
- DEF code lookup
- Operator identification
- Preferred channel with operator name
"""

import pytest

from text_bot.channel_router import (
    route_channel,
    get_operator,
    get_preferred_channel,
    is_valid_russian_mobile,
    _normalise_phone,
    DEF_CODES,
)


# ══════════════════════════════════════════════════════════════════════
#  Test: МТС → MAX
# ══════════════════════════════════════════════════════════════════════

class TestMTSToMAX:
    """МТС numbers should be routed to the MAX channel."""

    @pytest.mark.parametrize("phone", [
        "79101234567",  # МТС 910
        "79151234567",  # МТС 915
        "79801234567",  # МТС 980
        "79851234567",  # МТС 985
        "89101234567",  # МТС with 8-prefix
        "+79101234567", # МТС with +7 prefix
    ])
    def test_mts_numbers_route_to_max(self, phone):
        assert route_channel(phone) == "max"

    def test_mts_910(self):
        assert get_operator("79101234567") == "mts"

    def test_mts_916(self):
        assert get_operator("79161234567") == "mts"

    def test_mts_982(self):
        assert get_operator("79821234567") == "mts"


# ══════════════════════════════════════════════════════════════════════
#  Test: other operators → Telegram
# ══════════════════════════════════════════════════════════════════════

class TestOtherOperatorsToTelegram:
    """Non-МТС numbers should be routed to Telegram."""

    @pytest.mark.parametrize("phone", [
        "79031234567",  # Билайн 903
        "79201234567",  # МегаФон 920
        "79001234567",  # Tele2 900
        "79601234567",  # Билайн 960
        "79291234567",  # МегаФон 929
        "89031234567",  # Билайн with 8-prefix
    ])
    def test_non_mts_route_to_telegram(self, phone):
        assert route_channel(phone) == "telegram"

    def test_beeline_903(self):
        assert get_operator("79031234567") == "beeline"

    def test_megafon_920(self):
        assert get_operator("79201234567") == "megafon"

    def test_tele2_900(self):
        assert get_operator("79001234567") == "tele2"


# ══════════════════════════════════════════════════════════════════════
#  Test: phone validation
# ══════════════════════════════════════════════════════════════════════

class TestPhoneValidation:
    """Tests for Russian mobile phone number validation."""

    @pytest.mark.parametrize("phone", [
        "79001234567",
        "89001234567",
        "+79001234567",
        "7 (900) 123-45-67",
        "+7 900 123 45 67",
    ])
    def test_valid_phones(self, phone):
        assert is_valid_russian_mobile(phone) is True

    @pytest.mark.parametrize("phone", [
        "12345",
        "78001234567",    # 800 — not mobile
        "",
        "abcdefghijk",
        "71234567890",    # Doesn't start with 9 after 7
    ])
    def test_invalid_phones(self, phone):
        assert is_valid_russian_mobile(phone) is False

    def test_normalise_7_prefix(self):
        assert _normalise_phone("79001234567") == "79001234567"

    def test_normalise_8_prefix(self):
        assert _normalise_phone("89001234567") == "79001234567"

    def test_normalise_plus7_prefix(self):
        assert _normalise_phone("+79001234567") == "79001234567"

    def test_normalise_invalid_raises(self):
        with pytest.raises(ValueError):
            _normalise_phone("12345")


# ══════════════════════════════════════════════════════════════════════
#  Test: DEF code lookup
# ══════════════════════════════════════════════════════════════════════

class TestDEFCodeLookup:
    """Tests for DEF code to operator mapping."""

    def test_known_def_codes(self):
        assert 910 in DEF_CODES
        assert 903 in DEF_CODES
        assert 920 in DEF_CODES
        assert 900 in DEF_CODES

    def test_unknown_def_code(self):
        assert get_operator("78881234567") == "unknown"

    def test_unknown_routes_to_telegram(self):
        assert route_channel("78881234567") == "telegram"


# ══════════════════════════════════════════════════════════════════════
#  Test: preferred channel
# ══════════════════════════════════════════════════════════════════════

class TestPreferredChannel:
    """Tests for get_preferred_channel."""

    def test_mts_returns_max_and_name(self):
        channel, name = get_preferred_channel("79101234567")
        assert channel == "max"
        assert name == "МТС"

    def test_beeline_returns_telegram_and_name(self):
        channel, name = get_preferred_channel("79031234567")
        assert channel == "telegram"
        assert name == "Билайн"

    def test_megafon_returns_telegram_and_name(self):
        channel, name = get_preferred_channel("79201234567")
        assert channel == "telegram"
        assert name == "МегаФон"

    def test_invalid_phone_returns_unknown(self):
        channel, name = get_preferred_channel("12345")
        assert name == "Неизвестный"

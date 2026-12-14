"""Offline contracts for the real staging originate command and preflight."""
from uuid import uuid4

import pytest

from core.telephony_contract import (
    originate_command, parse_originate, terminal_outcome, validate_staging_config,
)


def test_real_sip_gateway_command():
    session = str(uuid4())
    assert originate_command(session, "79000000001", "79000000002", "test_gateway") == (
        f"originate {{origination_uuid={session},AI_Call=1,"
        "origination_caller_id_number=79000000002,"
        "origination_caller_id_name=ProKlimat,return_ring_ready=true,originate_timeout=25}"
        "sofia/gateway/test_gateway/79000000001 &park()"
    )
    assert parse_originate("+OK " + session, session) == session


@pytest.mark.parametrize("reply", ["-ERR USER_BUSY", "-ERR NO_ANSWER", "-ERR CALL_REJECTED",
                                  "+OK", "-ERR +OK", None])
def test_failure_never_acknowledged(reply):
    with pytest.raises(ConnectionError):
        parse_originate(reply, str(uuid4()))


def test_wrong_uuid_rejected():
    with pytest.raises(ConnectionError, match="UUID mismatch"):
        parse_originate("+OK " + str(uuid4()), str(uuid4()))


@pytest.mark.parametrize("cause,answered,outcome", [
    ("USER_BUSY", False, "busy"), ("NO_ANSWER", False, "no_answer"),
    ("CALL_REJECTED", False, "rejected"), ("NORMAL_CLEARING", False, "technical_failure"),
    ("NORMAL_CLEARING", True, "completed"), ("NETWORK_OUT_OF_ORDER", True, "technical_failure"),
])
def test_terminal_outcome(cause, answered, outcome):
    assert terminal_outcome(cause, answered) == outcome


@pytest.mark.parametrize("env,field", [
    ({}, "ESL_PASSWORD"), ({"ESL_PASSWORD": "ClueCon"}, "ESL_PASSWORD"),
    ({"ESL_PASSWORD": "test-secret", "ESL_HOST": "remote"}, "ESL_HOST"),
    ({"ESL_PASSWORD": "test-secret", "ESL_PORT": "bad"}, "ESL_PORT"),
    ({"ESL_PASSWORD": "test-secret", "SIP_GATEWAY": "other"}, "SIP_GATEWAY"),
    ({"ESL_PASSWORD": "test-secret", "CALLER_ID": "invalid"}, "CALLER_ID"),
])
def test_preflight_invalid_configuration(env, field):
    with pytest.raises(ValueError, match=field):
        validate_staging_config(env, caller_id="79000000002", gateway="test_gateway", esl_port=8021)


def test_preflight_valid_configuration():
    assert validate_staging_config(
        {"ESL_PASSWORD": "test-secret", "SIP_GATEWAY": "test_gateway", "SIP_PROXY": "sip:79000000002@192.0.2.10:5080"},
        caller_id="79000000002", gateway="test_gateway", esl_port=8021,
    ) == "test-secret"


@pytest.mark.parametrize("phone,gateway", [
    ("79000000001 &park()", "test_gateway"), ("79000000001", "bad/gateway"),
])
def test_command_injection_rejected(phone, gateway):
    with pytest.raises(ValueError):
        originate_command(str(uuid4()), phone, "79000000002", gateway)

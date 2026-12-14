"""Strict offline contracts for the selected FreeSWITCH SIP gateway.

An originate acknowledgement is not proof of answer or a successful call.
ARI is a separate legacy Asterisk transport, not interchangeable with ESL.
"""
import re
from uuid import UUID


def number(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9]{10,15}", value):
        raise ValueError(f"{field}: explicit telephone number required")
    return value


def validate_staging_config(env, *, caller_id, gateway, esl_port):
    number(caller_id, "CALLER_ID")
    if env.get("CALLER_ID") and env["CALLER_ID"] != caller_id:
        raise ValueError("CALLER_ID conflicts with authorized staging caller ID")
    if not isinstance(gateway, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", gateway):
        raise ValueError("SIP gateway name required")
    # SIP_PROXY is a URI used by the legacy SIP path, not a gateway name.
    # FreeSWITCH owns proxy host/port; only compare explicitly named gateways.
    if env.get("SIP_GATEWAY") and env["SIP_GATEWAY"] != gateway:
        raise ValueError("SIP_GATEWAY conflicts with selected FreeSWITCH gateway")
    if env.get("ESL_HOST", "127.0.0.1") != "127.0.0.1":
        raise ValueError("ESL_HOST must be loopback for staging")
    if type(esl_port) is not int or not 1 <= esl_port <= 65535:
        raise ValueError("ESL_PORT invalid")
    if env.get("ESL_PORT") and env["ESL_PORT"] != str(esl_port):
        raise ValueError("ESL_PORT conflicts with staging port")
    password = env.get("ESL_PASSWORD")
    if not password or password in {"ClueCon", "REPLACE_WITH_STAGING_ESL_SECRET"} or any(c in password for c in "\r\n"):
        raise ValueError("ESL_PASSWORD requires a non-default single-line secret")
    return password


def originate_command(session_uuid, phone, caller_id, gateway):
    session_uuid = str(UUID(session_uuid))
    number(phone, "destination")
    number(caller_id, "CALLER_ID")
    if not isinstance(gateway, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", gateway):
        raise ValueError("invalid SIP gateway")
    return (
        "originate "
        f"{{origination_uuid={session_uuid},AI_Call=1,"
        f"origination_caller_id_number={caller_id},"
        "origination_caller_id_name=ProKlimat,return_ring_ready=true,originate_timeout=25}"
        f"sofia/gateway/{gateway}/{phone} &park()"
    )


def parse_originate(response, expected_uuid):
    if not isinstance(response, str):
        raise ConnectionError("originate response unavailable")
    parts = response.strip().split()
    if len(parts) != 2 or parts[0] != "+OK":
        raise ConnectionError("originate not confirmed")
    try:
        actual = str(UUID(parts[1]))
    except ValueError:
        raise ConnectionError("originate UUID missing") from None
    if actual != str(UUID(expected_uuid)):
        raise ConnectionError("originate UUID mismatch")
    return actual


def terminal_outcome(cause, answered):
    """Fail closed: only answered normal clearing can mean completed."""
    if cause == "USER_BUSY":
        return "busy"
    if cause in {"NO_ANSWER", "NO_USER_RESPONSE", "ALLOTTED_TIMEOUT"}:
        return "no_answer"
    if cause in {"CALL_REJECTED", "ORIGINATOR_CANCEL"}:
        return "rejected"
    if cause == "NORMAL_CLEARING" and answered:
        return "completed"
    return "technical_failure"


class OriginateRejected(ConnectionError):
    """Explicit, known terminal SIP rejection; not an ambiguous transport loss."""
    def __init__(self, cause):
        super().__init__(cause)
        self.cause = cause
        self.outcome = terminal_outcome(cause, False)


def parse_middleware_originate(response, expected_uuid):
    if isinstance(response, str):
        parts = response.strip().split()
        if len(parts) == 2 and parts[0] == "-ERR":
            if terminal_outcome(parts[1], False) in ("busy", "no_answer", "rejected"):
                raise OriginateRejected(parts[1])
    return parse_originate(response, expected_uuid)


def middleware_originate_command(session_uuid, phone, caller_id, gateway, variables):
    command = originate_command(session_uuid, phone, caller_id, gateway)
    variables = {} if variables is None else variables
    if not isinstance(variables, dict) or set(variables) - {"AI_Call", "AI_Scenario"}:
        raise ValueError("unsupported originate variables")
    if variables.get("AI_Call", "1") != "1":
        raise ValueError("AI_Call must be 1")
    scenario = variables.get("AI_Scenario", "cold_call")
    if not isinstance(scenario, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", scenario):
        raise ValueError("invalid scenario")
    return command.replace(",AI_Call=1,", f",AI_Call=1,AI_Scenario={scenario},", 1)

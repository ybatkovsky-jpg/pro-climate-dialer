"""A04: legacy isolation and fail-closed configuration; no external calls."""
import ast
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEGACY = (
    "ari_agent.py", "ari_agent_v2.py", "ari_agent_v3.py", "ari_agent_v4.py",
    "ari_agent_v5.py", "ari_agent_v6.py",
    "call_ami.py", "call_ari_full.py", "call_novofon.py", "call_originate.py",
    "call_outbound.py", "call_telphin_ari.py", "call_telphin_v6.py", "make_call.py",
    "novofon_sip_reg.py", "proklimat_agi_dialog.py", "one_shot_call.py", "vladimir_call.py",
    "fs_ai_agent.py", *(f"fs_ai_agent_v{i}.py" for i in range(2, 8)),
)


@pytest.mark.parametrize("filename", LEGACY)
def test_legacy_entrypoint_refuses_before_imports(filename):
    with pytest.raises(RuntimeError, match="Legacy .* route disabled"):
        runpy.run_path(str(ROOT / filename), run_name="__main__")


def test_middleware_entrypoint_does_not_import_legacy():
    names = [Path(p).stem for p in LEGACY if p.endswith(".py")]
    code = "import sys; import main; import middleware.app; assert not (set(sys.modules) & set(" + repr(names) + "))"
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, timeout=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY"])
async def test_real_middleware_startup_refuses_missing_secret(monkeypatch, missing):
    from middleware.app import create_app
    from core.esl_client import esl_client
    for name in ("ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY"):
        monkeypatch.setenv(name, "offline-test-secret")
    monkeypatch.delenv(missing)
    reconnect = AsyncMock()
    monkeypatch.setattr(esl_client, "reconnect_idle", reconnect)
    app = create_app()
    with pytest.raises(RuntimeError, match=missing):
        await app.router.on_startup[0]()
    reconnect.assert_not_awaited()


@pytest.mark.parametrize("name,value", [
    ("ESL_PASSWORD", "ClueCon"),
    ("ESL_PASSWORD", ""),
    ("API_KEY", "pro-climate-dialer-api-key-change-me"),
    ("YANDEX_API_KEY", "your-yandex-api-key-here"),
])
def test_reject_insecure_secret(name, value):
    from core.secret_config import require_secret
    with pytest.raises(RuntimeError, match=name):
        require_secret(name, value)


def test_empty_api_key_cannot_authenticate(monkeypatch):
    from middleware import auth
    monkeypatch.setattr(auth, "API_KEY", "")
    assert not auth.verify_api_key("")


def test_tracked_source_has_no_literal_credentials():
    paths = list(ROOT.glob("*.py"))
    for folder in ("core", "middleware", "scripts", "text_bot", "scenarios", "humanizer"):
        paths.extend((ROOT / folder).rglob("*.py"))
    credential = re.compile(r"(?:^|_)(?:PASSWORD|PASS|SECRET|API_KEY|TOKEN)$", re.I)
    token = re.compile(r"""["'](?:sk-[A-Za-z0-9_-]{18,}|AQVN[A-Za-z0-9_-]{10,})["']""")
    for path in paths:
        source = path.read_text(encoding="utf-8")
        assert not token.search(source), f"literal key pattern in {path.name}"
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Assign):
                continue
            if not any(isinstance(target, ast.Name) and credential.search(target.id)
                       for target in node.targets):
                continue
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                assert not node.value.value, f"literal credential in {path.name}:{node.lineno}"
            for child in ast.walk(node.value):
                if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                    if child.func.attr in ("getenv", "get") and len(child.args) > 1:
                        default = child.args[1]
                        if isinstance(default, ast.Constant) and isinstance(default.value, str):
                            assert not default.value, f"default credential in {path.name}:{node.lineno}"
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in ("ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY"):
        assert re.search(r"^" + name + r"=$", example, re.M)
    assert 'esl_password: "ClueCon"' not in (ROOT / "config/settings.yaml").read_text(encoding="utf-8")


def test_removed_legacy_backup_cannot_be_executed_or_tracked():
    # The former executable-guard case is replaced by a stronger absence
    # invariant: private backup files must not be in the checkout at all.
    assert not (ROOT / "ari_agent_v4.py.bak.vosk").exists()
    assert "*.bak.*" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_legacy_and_active_caller_defaults_contain_no_dialable_numbers():
    phone = re.compile(r"(?<![\w\d])\+?[78]\d{10}(?!\d)")
    for name in (*LEGACY, "fs_ai_agent_v8.py", "core/esl_client.py",
                 "config/settings.yaml", "ui/templates/deal.html"):
        source = (ROOT / name).read_text(encoding="utf-8")
        assert not phone.search(source), f"dialable legacy number in {name}"
    from scripts.f16_offline_scan import inspect_text, sensitive_path
    # Build synthetic digits rather than accidentally adding a phone literal.
    sample = ("7" + "0" * 10).encode()
    assert any(kind == "phone_ru_bare" for _, kind, _ in inspect_text(sample))
    assert sensitive_path("legacy.py.bak.vosk")

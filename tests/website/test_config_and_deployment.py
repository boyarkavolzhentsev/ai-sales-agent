"""Items 11-12, 46-48, 52, 79-84: configuration, provider status, deployment-check, the web
command, and that the website is optional: a Gmail-only production deployment is unchanged."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.integrations import ProviderCategory, ProviderState
from app.runtime import cli
from app.runtime.env import load_config
from app.runtime.errors import ConfigError
from tests.deployment.builders import Fakes, production_env, run
from tests.inbound.builders import NOW
from tests.runtime.builders import env
from tests.website.builders import CALLBACK_SECRET, CALLBACK_URL, SHARED_SECRET, polling_values, website_values

APP = Path(__file__).resolve().parents[2] / "app"


def config_problems(tmp_path: Path, **overrides: Any) -> tuple[str, ...]:
    try:
        load_config(env(tmp_path / "agent.sqlite3", **overrides), now=NOW)
    except ConfigError as exc:
        return exc.problems
    return ()


def has(problems: tuple[str, ...], variable: str, code: str) -> bool:
    return f"SALES_AGENT_{variable}: {code}" in problems


def test_website_is_off_by_default_and_needs_nothing(tmp_path: Path) -> None:
    config = load_config(env(tmp_path / "agent.sqlite3"), now=NOW)
    assert config.integrations.website.endpoint is None and config.dispatch_config().website_endpoint is None


def test_a_setting_without_the_provider_is_refused_not_ignored(tmp_path: Path) -> None:
    assert has(config_problems(tmp_path, WEBSITE_SHARED_SECRET=SHARED_SECRET), "WEBSITE_SHARED_SECRET", "PROVIDER_NOT_SELECTED")
    assert has(config_problems(tmp_path, WEBSITE_CALLBACK_URL=CALLBACK_URL), "WEBSITE_CALLBACK_URL", "PROVIDER_NOT_SELECTED")


def test_the_secrets_are_required_long_and_different(tmp_path: Path) -> None:
    missing = config_problems(tmp_path, WEBSITE_PROVIDER="http")
    assert has(missing, "WEBSITE_SHARED_SECRET", "MISSING_SECRET")
    assert has(config_problems(tmp_path, **website_values(WEBSITE_SHARED_SECRET="short")), "WEBSITE_SHARED_SECRET", "INVALID_PROVIDER_CONFIG")
    assert has(config_problems(tmp_path, **website_values(WEBSITE_CALLBACK_SECRET=None)), "WEBSITE_CALLBACK_SECRET", "MISSING_SECRET")
    assert has(config_problems(tmp_path, **website_values(WEBSITE_CALLBACK_SECRET=SHARED_SECRET)), "WEBSITE_CALLBACK_SECRET", "SECRET_SOURCE_INVALID")
    assert has(config_problems(tmp_path, **(polling_values() | {"WEBSITE_CALLBACK_SECRET": CALLBACK_SECRET})), "WEBSITE_CALLBACK_SECRET", "INVALID_PROVIDER_CONFIG")


@pytest.mark.parametrize("url", ["http://www.shop.example/hook", "https://localhost/hook", "https://10.0.0.1/hook", "file:///etc/passwd"])
def test_an_unsafe_callback_url_fails_the_configuration_without_being_printed(tmp_path: Path, url: str) -> None:
    problems = config_problems(tmp_path, **website_values(WEBSITE_CALLBACK_URL=url))
    assert has(problems, "WEBSITE_CALLBACK_URL", "INVALID_PROVIDER_CONFIG") and url not in str(problems)


def test_the_internal_opt_in_is_explicit_and_production_still_needs_https(tmp_path: Path) -> None:
    internal = website_values(WEBSITE_CALLBACK_URL="http://backend:8000/hook", WEBSITE_ALLOW_INTERNAL_CALLBACK="true")
    assert config_problems(tmp_path, **internal) == ()
    assert has(config_problems(tmp_path, **internal, MODE="production"), "WEBSITE_CALLBACK_URL", "INVALID_PROVIDER_CONFIG")
    assert has(config_problems(tmp_path, **website_values(WEBSITE_ALLOW_INTERNAL_CALLBACK="maybe")), "WEBSITE_ALLOW_INTERNAL_CALLBACK", "INVALID_PROVIDER_CONFIG")


def test_a_wildcard_origin_is_refused(tmp_path: Path) -> None:
    assert has(config_problems(tmp_path, **website_values(WEBSITE_ALLOWED_ORIGINS="*")), "WEBSITE_ALLOWED_ORIGINS", "INVALID_PROVIDER_CONFIG")


def test_timeout_is_bounded(tmp_path: Path) -> None:
    assert has(config_problems(tmp_path, **website_values(WEBSITE_TIMEOUT_SECONDS="600")), "WEBSITE_TIMEOUT_SECONDS", "INVALID_PROVIDER_CONFIG")


def test_web_settings_have_safe_defaults_and_are_validated(tmp_path: Path) -> None:
    config = load_config(env(tmp_path / "agent.sqlite3"), now=NOW)
    assert (config.web.host, config.web.port, config.web.docs_enabled) == ("127.0.0.1", 8080, False)
    assert config_problems(tmp_path, WEB_PORT="0") and config_problems(tmp_path, WEB_DOCS_ENABLED="yes")
    assert config_problems(tmp_path, WEB_HOST="0.0.0.0", WEB_PORT="9000") == ()  # not provider settings: valid with website NONE


# ---- Provider status and deployment-check ---------------------------------------------------------------------------


def status(environ: dict[str, str], monkeypatch: pytest.MonkeyPatch, fakes: Fakes) -> tuple[int, dict]:
    return run(["provider-status"], environ, fakes, monkeypatch)


def test_provider_status_reports_the_channel_and_prints_no_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = Fakes()
    environ = production_env(tmp_path, **website_values())
    code, report = status(environ, monkeypatch, fakes)
    website = next(p for p in report["integrations"]["providers"] if p["category"] == "WEBSITE")
    assert (website["provider"], website["state"], website["authorization"]) == ("HTTP", "CONFIGURED", "SECRET_PRESENT")
    text = json.dumps(report)
    assert SHARED_SECRET not in text and CALLBACK_SECRET not in text and CALLBACK_URL not in text
    assert fakes.network_calls() == 0


def test_website_is_not_required_for_production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, report = status(production_env(tmp_path), monkeypatch, Fakes())
    assert code == 0 and report["production_ready"] is True
    website = next(p for p in report["integrations"]["providers"] if p["category"] == "WEBSITE")
    assert website["state"] == ProviderState.DISABLED.value
    assert not any("WEBSITE" in b for b in report["integrations"]["production_blockers"])


def test_website_alone_does_not_satisfy_production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = production_env(tmp_path, **website_values(EMAIL_PROVIDER=None, GMAIL_ADDRESS=None, GMAIL_TOKEN_FILE=None, GMAIL_CLIENT_ID=None,
                                                        GMAIL_CLIENT_SECRET=None, GMAIL_REFRESH_TOKEN=None))
    _, report = status(environ, monkeypatch, Fakes())
    assert report["production_ready"] is False and "EMAIL:DISABLED" in report["integrations"]["production_blockers"]


def test_an_invalid_website_config_blocks_only_when_selected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = Fakes()
    bad = production_env(tmp_path, **website_values(WEBSITE_CALLBACK_URL="https://localhost/hook"))
    code, report = run(["deployment-check"], bad, fakes, monkeypatch)
    assert code != 0 and report["blockers"] == ["CONFIG_INVALID"]
    assert "SALES_AGENT_WEBSITE_CALLBACK_URL: INVALID_PROVIDER_CONFIG" in report["problems"]
    assert fakes.network_calls() == 0 and "localhost" not in json.dumps(report).replace("WEBSITE_CALLBACK_URL", "")


def test_deployment_check_counts_website_work_without_any_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.website.builders import site
    s = site(tmp_path)
    s.post()
    environ = production_env(tmp_path, **website_values())
    fakes = s.fakes
    s.c.app.stop()
    calls = fakes.network_calls()
    _, report = run(["deployment-check"], environ | {"SALES_AGENT_DATABASE_PATH": str(tmp_path / "agent.sqlite3")}, fakes, monkeypatch)
    assert report["operations"]["website_messages_waiting"] == 1 and report["operations"]["website_messages_failed_final"] == 0
    assert fakes.network_calls() == calls and s.callback.calls == []


def test_runtime_capabilities_report_the_website(tmp_path: Path) -> None:
    from tests.website.builders import site
    s = site(tmp_path)
    assert s.c.app.health().capabilities.website is True
    assert s.c.app.health().integrations.of(ProviderCategory.WEBSITE).state is ProviderState.CONFIGURED  # type: ignore[union-attr]


def test_operator_status_shows_safe_website_aggregates(tmp_path: Path) -> None:
    from tests.website.builders import site
    s = site(tmp_path)
    s.post()
    text = s.c.app._status_text()  # noqa: SLF001
    assert "WEBSITE: HTTP CONFIGURED" in text and "Website: 1 messages waiting, 0 failed" in text and "site-msg-1" not in text


# ---- The web command ----------------------------------------------------------------------------------------------------


def web(environ: dict[str, str], tmp_path: Path) -> tuple[int, dict]:
    out = io.StringIO()
    code = cli.main(["web"], environ, out)
    return code, json.loads(out.getvalue().splitlines()[-1])


def test_web_refuses_without_the_website_or_an_initialized_database(tmp_path: Path) -> None:
    assert web(env(tmp_path / "agent.sqlite3"), tmp_path) == (cli.INVALID_CONFIG, {"error": "WEBSITE_NOT_CONFIGURED"})
    code, report = web(env(tmp_path / "agent.sqlite3", **website_values()), tmp_path)
    assert (code, report["error"]) == (cli.UNHEALTHY, "DATABASE_MISSING")


def test_web_serves_with_one_worker_and_builds_no_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn
    from app.runtime import application
    environ = env(tmp_path / "agent.sqlite3", **website_values())
    assert cli.main(["init"], environ, io.StringIO()) == cli.OK
    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.update(options))
    monkeypatch.setattr(application, "SalesAgentRuntime", lambda *a, **k: pytest.fail("the web process must not build a runtime"))
    monkeypatch.setattr(cli, "SalesAgentRuntime", lambda *a, **k: pytest.fail("the web process must not build a runtime"))
    assert cli.main(["web"], environ, io.StringIO()) == cli.OK
    assert (seen["workers"], seen["reload"], seen["server_header"], seen["access_log"]) == (1, False, False, False)
    assert seen["proxy_headers"] is False


def test_the_web_application_builds_without_calling_any_provider(tmp_path: Path) -> None:
    from app.web.app import create_app
    fakes = Fakes()
    config = load_config(production_env(tmp_path, **website_values()), now=NOW)
    create_app(config)
    assert fakes.network_calls() == 0


def test_creating_the_app_requires_the_channel(tmp_path: Path) -> None:
    from app.web.app import create_app
    with pytest.raises(ValueError):
        create_app(load_config(env(tmp_path / "agent.sqlite3"), now=NOW))


# ---- 52: importing is not doing --------------------------------------------------------------------------------------------


def run_isolated(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", code], cwd=APP.parent, capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(APP.parent), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})


def test_importing_the_web_application_opens_nothing() -> None:
    code = ("import socket\n"
            "def deny(*a, **k): raise AssertionError('network at import time')\n"
            "socket.create_connection = deny; socket.getaddrinfo = deny\n"
            "import app.web.app, app.web.server, app.integrations.website.provider\n")
    completed = run_isolated(code)
    assert completed.returncode == 0, completed.stderr


def test_the_one_shot_runtime_never_loads_the_web_stack() -> None:
    code = ("import sys, app.runtime, app.runtime.cli\n"
            "assert not [m for m in sys.modules if m.split('.')[0] in ('fastapi', 'starlette', 'uvicorn', 'requests')], 'loaded'\n")
    completed = run_isolated(code)
    assert completed.returncode == 0, completed.stderr

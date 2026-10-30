"""Items 34, 86, 92, 94, adversarial A, Y, Z: the shape of the code and what the docs tell people."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
WEB = APP / "web"
WEBSITE = APP / "integrations" / "website"
BUSINESS = ("app.pipeline", "app.commercial", "app.campaign", "app.conversation", "app.orchestration", "app.policy", "app.operator",
            "app.dispatch.service", "app.llm", "app.knowledge", "app.enrichment", "app.ai", "app.integrations.gmail", "app.integrations.telegram",
            "app.integrations.llm", "app.integrations.embeddings")


def imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def matches(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(f"{p}.") for p in prefixes)


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_http_layer_and_the_adapter_depend_on_no_business_service() -> None:
    offenders = [f"{p.relative_to(APP)}: {n}" for d in (WEB, WEBSITE) for p in sorted(d.glob("*.py")) for n in imports(p) if matches(n, BUSINESS)]
    assert offenders == []


def test_route_handlers_never_reach_a_provider_or_a_model() -> None:
    assert not [n for p in WEB.glob("*.py") for n in imports(p) if matches(n, ("requests", "httpx", "app.integrations.website.transport",
                                                                              "app.integrations.website.client", "app.integrations.registry"))]


def test_no_core_service_imports_the_web_stack() -> None:
    offenders = [f"{p.relative_to(APP)}: {n}" for p in APP.rglob("*.py") if not p.is_relative_to(WEB)
                 for n in imports(p) if matches(n, ("fastapi", "starlette", "uvicorn"))]
    assert offenders == []


def test_only_the_website_client_and_transport_make_http_calls_in_the_package() -> None:
    users = sorted(p.name for p in WEBSITE.glob("*.py") if any(matches(n, ("requests", "urllib3")) for n in imports(p)))
    assert users == ["client.py", "transport.py"]


def test_nothing_forbidden_was_added() -> None:
    lines = [line.strip().lower() for line in text("requirements.txt").splitlines() + text("requirements-dev.txt").splitlines()]
    for package in ("flask", "celery", "redis", "kombu", "rq", "dramatiq", "selenium", "playwright", "beautifulsoup4", "scrapy"):
        assert not any(line.startswith(package) for line in lines), package
    names = {n.split(".")[0] for p in APP.rglob("*.py") for n in imports(p)}
    assert not names & {"flask", "celery", "redis", "selenium", "playwright", "bs4", "scrapy", "websockets"}


def test_no_frontend_was_built() -> None:
    assert not [p for p in ROOT.glob("app/**/*") if p.suffix in (".js", ".ts", ".html", ".css")]


def test_a_single_web_worker_is_the_only_configuration() -> None:
    source = (WEB / "server.py").read_text(encoding="utf-8")
    assert "workers=1" in source and "reload=False" in source


def test_no_wildcard_cors() -> None:
    source = (WEB / "app.py").read_text(encoding="utf-8")
    assert '"*"' not in source and "allow_origin_regex" not in source


# ---- Documentation ------------------------------------------------------------------------------------------------------


def test_the_integration_guide_covers_what_a_website_team_needs() -> None:
    guide = text("docs/website-integration.md")
    for heading in ("Architecture", "Request", "Signing", "Response", "Callback", "Idempotency", "Status codes", "Security", "Deployment",
                    "curl", "Operator workflow", "Known limitations"):
        assert heading.lower() in guide.lower(), heading
    assert "X-Sales-Agent-Timestamp" in guide and "X-Sales-Agent-Signature" in guide and "Idempotency-Key" in guide


def test_the_docs_tell_people_to_keep_the_secret_out_of_the_browser() -> None:
    for name in ("docs/website-integration.md", "SECURITY.md"):
        lowered = text(name).lower()
        assert "browser" in lowered and "never" in lowered
    guide = text("docs/website-integration.md")
    code = "\n".join(re.findall(r"```(?:\w+)?\n(.*?)```", guide, re.S))
    assert not re.search(r"<script|document\.|window\.|fetch\(", code), "a browser snippet in the guide"


def test_the_docs_contain_no_real_looking_secret() -> None:
    for name in ("docs/website-integration.md", "README.md", "SECURITY.md", ".env.example"):
        assert not re.search(r"(?i)(secret|key)\s*=\s*['\"]?[A-Za-z0-9+/_-]{32,}", text(name)), name


def test_the_docs_are_honest_about_the_release_status() -> None:
    assert "CODE_READY" in text("README.md") and "LIVE_VERIFIED" not in text("docs/website-integration.md").replace("not LIVE_VERIFIED", "")


def test_the_architecture_and_integrations_docs_know_the_channel() -> None:
    assert "website" in text("docs/architecture.md").lower() and "v14" in text("docs/architecture.md")
    integrations = text("docs/integrations.md")
    for variable in ("WEBSITE_PROVIDER", "WEBSITE_SHARED_SECRET", "WEBSITE_CALLBACK_SECRET", "WEBSITE_CALLBACK_URL",
                     "WEBSITE_ALLOW_INTERNAL_CALLBACK", "WEBSITE_TIMEOUT_SECONDS", "WEBSITE_ALLOWED_ORIGINS"):
        assert variable in integrations


def test_the_deployment_guide_documents_both_processes() -> None:
    guide = text("docs/deployment.md")
    assert "python -m app.runtime web" in guide and "service-tick" in guide and "one worker" in guide.lower()
    dockerfile = text("Dockerfile")
    assert "EXPOSE 8080" in dockerfile and 'ENTRYPOINT ["python", "-m", "app.runtime"]' in dockerfile

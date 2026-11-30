"""Guards the Render test blueprint: Docker runtime, prod mode, and no committed secrets."""
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SECRET_KEYS = {"PUBLIC_ORIGIN", "KITE_API_KEY", "KITE_API_SECRET", "KITE_ALLOWED_USER_IDS",
               "TOKEN_ENC_KEY", "ADMIN_BOOTSTRAP_USERNAME", "ADMIN_BOOTSTRAP_PASSWORD"}


def _service():
    data = yaml.safe_load((REPO / "render.yaml").read_text(encoding="utf-8"))
    (svc,) = data["services"]
    return svc


def test_render_uses_docker_and_health_check():
    svc = _service()
    assert svc["type"] == "web" and svc["runtime"] == "docker"
    assert svc["dockerfilePath"] == "./Dockerfile"
    assert svc["healthCheckPath"] == "/healthz"
    assert svc.get("numInstances", 1) == 1  # only one process may hold the Kite feed


def test_render_runs_in_prod_with_secrets_prompted_not_committed():
    env = {e["key"]: e for e in _service()["envVars"]}
    assert env["ENV"]["value"] == "prod"
    for key in SECRET_KEYS:
        assert env[key].get("sync") is False, key
        assert "value" not in env[key], f"{key} must not be committed"
    assert "FAKE_FEED" not in env

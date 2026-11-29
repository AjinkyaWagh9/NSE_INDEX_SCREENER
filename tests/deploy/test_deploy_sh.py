"""Runs deploy/deploy.sh for real against fake `docker`, `aws`, `flock` and `sleep` on PATH."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform.startswith("win") or shutil.which("bash") is None,
    reason="needs bash",
)

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "deploy.sh"
NEW = "123.dkr.ecr.ap-south-1.amazonaws.com/indices:new"
OLD = "123.dkr.ecr.ap-south-1.amazonaws.com/indices:old"
REGISTRY = "123.dkr.ecr.ap-south-1.amazonaws.com"

FAKE_DOCKER = r"""#!/usr/bin/env bash
img="$(grep '^APP_IMAGE=' .env 2>/dev/null | cut -d= -f2-)"
echo "docker $* IMAGE=$img" >> "$FAKE_LOG"
case "$1" in
  login) cat >/dev/null; exit 0 ;;
  inspect)
    case "$3" in
      *Config.Image*) cat "$FAKE_RUNNING" ;;  # image the app container was created from
      *) echo "${FAKE_HEALTH:-healthy}" ;;
    esac
    exit 0 ;;
  image) exit 0 ;;
esac
# docker compose <sub> ...
shift
case "$1" in
  pull) exit "${FAKE_PULL_RC:-0}" ;;
  ps) echo cid123; exit 0 ;;
  logs) echo "fake app logs"; exit 0 ;;
  up)
    case " $* " in
      *" --no-deps "*)
        [ -n "${FAKE_UP_FAIL_IMAGE:-}" ] && [ "$img" = "$FAKE_UP_FAIL_IMAGE" ] && exit 1
        printf '%s' "$img" > "$FAKE_RUNNING"  # container recreated from .env's image
        exit 0 ;;
    esac
    # Full `up` waits on app health (caddy depends_on service_healthy).
    [ "${FAKE_HEALTH:-healthy}" = healthy ] && exit 0
    exit 1 ;;
esac
exit 0
"""

FAKE_AWS = """#!/usr/bin/env bash
echo "aws $*" >> "$FAKE_LOG"
echo fake-password
"""

TRIVIAL = "#!/usr/bin/env bash\nexit 0\n"


def _run(tmp_path, args, env_text, **fake_env):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in {"docker": FAKE_DOCKER, "aws": FAKE_AWS, "flock": TRIVIAL, "sleep": TRIVIAL}.items():
        p = bindir / name
        p.write_text(body)
        p.chmod(0o755)
    deploy_dir = tmp_path / "indices"
    deploy_dir.mkdir(exist_ok=True)
    (deploy_dir / ".env").write_text(env_text)
    log = tmp_path / "calls.log"
    log.write_text("")
    running = tmp_path / "running_image"
    running.write_text(OLD)  # the old app container is up before every deploy
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "DEPLOY_DIR": str(deploy_dir),
        "FAKE_LOG": str(log),
        "FAKE_RUNNING": str(running),
        "AWS_REGION": "us-east-1",  # must be ignored in favour of .env
        **fake_env,
    }
    proc = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)
    calls = log.read_text().splitlines()
    return proc, (deploy_dir / ".env").read_text(), calls


def _ups(calls):
    return [c for c in calls if c.startswith("docker compose up")]


def test_healthy_deploy_updates_env_and_starts_caddy(tmp_path):
    proc, env, calls = _run(tmp_path, [NEW, REGISTRY], f"APP_IMAGE={OLD}\nAWS_REGION=ap-south-1\n")
    assert proc.returncode == 0, proc.stderr
    assert f"APP_IMAGE={NEW}\n" in env and OLD not in env
    assert "aws ecr get-login-password --region ap-south-1" in calls
    ups = _ups(calls)
    assert ups[0].startswith("docker compose up -d --no-deps --remove-orphans app")
    assert ups[-1] == f"docker compose up -d IMAGE={NEW}"  # caddy start/refresh
    assert (tmp_path / "indices" / ".previous_image").read_text().strip() == OLD


def test_unhealthy_app_rolls_back(tmp_path):
    proc, env, calls = _run(tmp_path, [NEW, REGISTRY], f"APP_IMAGE={OLD}\n", FAKE_HEALTH="unhealthy")
    assert proc.returncode == 1
    assert f"APP_IMAGE={OLD}\n" in env and NEW not in env
    ups = _ups(calls)
    assert f"docker compose up -d --no-deps app IMAGE={OLD}" in ups
    assert not any(u.startswith("docker compose up -d IMAGE=") for u in ups)  # caddy never started
    assert "fake app logs" in proc.stderr


def test_failed_up_with_old_container_still_healthy_rolls_back(tmp_path):
    proc, env, calls = _run(tmp_path, [NEW, REGISTRY], f"APP_IMAGE={OLD}\n", FAKE_UP_FAIL_IMAGE=NEW)
    assert proc.returncode == 1, proc.stdout
    assert "Deployed and healthy" not in proc.stdout
    assert f"APP_IMAGE={OLD}\n" in env and NEW not in env
    ups = _ups(calls)
    assert f"docker compose up -d --no-deps app IMAGE={OLD}" in ups
    assert not any(u.startswith("docker compose up -d IMAGE=") for u in ups)
    assert not (tmp_path / "indices" / ".previous_image").exists()


def test_pull_failure_rolls_back(tmp_path):
    proc, env, calls = _run(tmp_path, [NEW, REGISTRY], f"APP_IMAGE={OLD}\n", FAKE_PULL_RC="1")
    assert proc.returncode == 1
    assert f"APP_IMAGE={OLD}\n" in env


def test_missing_app_image_line_is_appended(tmp_path):
    proc, env, _ = _run(tmp_path, [NEW, REGISTRY], "SITE_HOST=x.example.com")
    assert proc.returncode == 0, proc.stderr
    assert env == f"SITE_HOST=x.example.com\nAPP_IMAGE={NEW}\n"


def test_placeholder_prev_is_never_restored(tmp_path):
    proc, env, calls = _run(
        tmp_path, [NEW, REGISTRY], "APP_IMAGE=<filled in by deploy.sh>\n", FAKE_HEALTH="unhealthy"
    )
    assert proc.returncode == 1
    assert "<filled in" not in env
    assert f"APP_IMAGE={NEW}\n" in env
    assert not any("IMAGE=<" in c for c in _ups(calls))


@pytest.mark.parametrize("args", [[], [NEW], [NEW, REGISTRY, "extra"]])
def test_wrong_arg_count_exits_2(tmp_path, args):
    proc, env, calls = _run(tmp_path, args, f"APP_IMAGE={OLD}\n")
    assert proc.returncode == 2
    assert "Usage" in proc.stderr
    assert calls == [] and env == f"APP_IMAGE={OLD}\n"

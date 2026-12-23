"""Guards for the CI-built-image deploy: compose tag variable, gated push, deploy script fallback."""
import os
import pathlib
import re
import shutil
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_compose_uses_ghcr_image_with_tag_variable():
    text = (ROOT / "docker-compose.yml").read_text()
    images = re.findall(r"^\s+image: (ghcr\.io/devhamza246/scoutline-app:\$\{SCOUTLINE_IMAGE_TAG:-local\})$", text, re.M)
    assert len(images) == 3  # api, worker, ui share one image
    assert "scoutline-app:latest" not in text


def test_ci_pushes_only_on_main_after_critical_gate():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    gate = ci.index("Gate image (CRITICAL)")
    push = ci.index("Push image (commit SHA tag)")
    assert gate < push
    assert 'exit-code: "1"' in ci[gate:push]
    assert "github.ref == 'refs/heads/main'" in ci[push - 200 : push + 200]


def test_deploy_script_falls_back_to_local_build():
    sh = (ROOT / "scripts/deploy-server.sh").read_text()
    assert "SCOUTLINE_IMAGE_MODE" in sh and "--no-build" in sh and "docker build" in sh


def test_image_is_built_and_pushed_only_after_tests_and_the_eval_gate():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert set(ci["jobs"]["image"]["needs"]) == {"tests", "eval-gate"}


def test_every_install_uses_the_locked_versions():
    assert "-c constraints.txt" in (ROOT / "Dockerfile").read_text()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert all("-c constraints.txt" in line for line in ci.splitlines() if "pip install -e" in line)
    locked = (ROOT / "constraints.txt").read_text()
    for name in ("fastapi", "streamlit", "celery", "psycopg", "httpx", "pytest"):
        assert re.search(rf"^{name}==", locked, re.M), name


def _fake_deploy(tmp_path, pull_works):
    """Run the real script in a throwaway clone with a fake `docker` that logs its arguments."""
    repo, fake = tmp_path / "repo", tmp_path / "bin"
    (repo / "scripts").mkdir(parents=True)
    fake.mkdir()
    shutil.copy(ROOT / "scripts/deploy-server.sh", repo / "scripts")
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True).stdout.strip()  # noqa: E731
    git("init", "-q")
    (repo / "docker-compose.yml").write_text("name: old\n")
    (repo / "marker").write_text("old")
    git("add", "."), git("commit", "-qm", "old")
    sha = git("rev-parse", "HEAD")
    (repo / "docker-compose.yml").write_text("name: new\n")
    (repo / "marker").write_text("new")
    git("commit", "-qam", "new")
    log = tmp_path / "log"
    (fake / "docker").write_text(f"""#!/usr/bin/env bash
echo "tag=${{SCOUTLINE_IMAGE_TAG:-}} $*" >> {log}
prev=""; for a in "$@"; do [[ "$prev" == -f ]] && echo "compose: $(cat "$a")" >> {log}; prev="$a"; done
[[ "$1" == build ]] && echo "marker: $(tar -xO marker)" >> {log}
[[ " $* " == *" pull "* ]] && exit {0 if pull_works else 1}
exit 0
""")
    (fake / "docker").chmod(0o755)
    subprocess.run(["bash", str(repo / "scripts/deploy-server.sh"), sha], check=True, env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"})
    return sha, log.read_text()


@pytest.mark.parametrize("pull_works", [True, False])
def test_deploy_runs_the_requested_commit(tmp_path, pull_works):
    sha, log = _fake_deploy(tmp_path, pull_works)
    assert "compose: name: new" not in log and "compose: name: old" in log
    up = next(line for line in log.splitlines() if " up " in line)
    assert up.startswith(f"tag={sha} ") and "--no-build" in up
    assert ("marker: old" in log) is (not pull_works)  # the fallback builds that commit, not the working tree

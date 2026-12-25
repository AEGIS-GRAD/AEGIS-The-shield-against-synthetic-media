"""Checks the clean-host runner against the current README without needing Docker."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_host_validation as chv  # noqa: E402


def test_readme_blocks_are_the_ones_the_runner_expects():
    blocks = chv.readme_blocks((chv.ROOT / "README.md").read_text(encoding="utf-8"))
    markers = ["secret_policy init", "setup_models.py", "docker compose up", "generate_certs.py", "aegis_verify.py bundle.zip"]
    assert len(blocks) == len(markers)
    for block, marker in zip(blocks, markers):
        assert marker in block
        assert "git clone" not in block


def test_unhealthy_and_restarting_containers_are_reported():
    rows = [{"Name": "a", "State": "running", "Health": "healthy"}, {"Name": "b", "State": "running", "Health": ""},
            {"Name": "c", "State": "running", "Health": "starting"}, {"Name": "d", "State": "restarting", "Health": ""}]
    assert [p.split(":")[0] for p in chv.container_problems(rows)] == ["c", "d"]

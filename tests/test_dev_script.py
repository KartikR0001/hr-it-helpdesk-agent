"""scripts/dev.sh takes its settings from the shell first, then from .env, as Docker Compose does."""

import os
import shutil
import subprocess

import pytest

from app.config import ROOT


@pytest.fixture
def start(tmp_path):
    """Runs the script up to its first command, `uv`, and returns the settings that command gets."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/dev.sh", tmp_path / "scripts")
    (tmp_path / "bin").mkdir()
    uv = tmp_path / "bin/uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$LLM_MODEL" "$WHISPER_MODEL" "$ALLOWED_HOSTS" "$DEMO_LOGIN" > seen\nexit 1\n')
    uv.chmod(0o755)

    def run(env_file, **shell):
        if env_file is not None:
            (tmp_path / ".env").write_text(env_file)
        env = {"PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "HOME": os.environ["HOME"]} | shell
        subprocess.run(["bash", tmp_path / "scripts/dev.sh"], env=env, capture_output=True, timeout=20)
        return (tmp_path / "seen").read_text().split("\n")[:4]

    return run


FILE = "LLM_MODEL=from-file\nWHISPER_MODEL='from file'\nALLOWED_HOSTS='[\"a\",\"b\"]'\nDEMO_LOGIN=false\n"


def test_the_shell_wins_over_the_file(start):
    assert start(FILE, LLM_MODEL="from-shell") == ["from-shell", "from file", '["a","b"]', "false"]


def test_a_value_with_special_characters_survives(start):
    value = "it's \"$HOME\" `x` \\ ; a=b"
    assert start(FILE, LLM_MODEL=value)[0] == value


def test_the_file_is_used_for_the_rest(start):
    assert start(FILE)[0] == "from-file"


def test_it_works_without_a_file(start):
    assert start(None, LLM_MODEL="from-shell")[0] == "from-shell"

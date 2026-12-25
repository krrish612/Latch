"""Settings and the GROQ_MODEL override. See decision 04."""

import pytest

from toolcall import Settings
from toolcall.config import DEFAULT_MODEL


@pytest.fixture
def dotenv_file(monkeypatch, tmp_path):
    """Point python-dotenv at a temporary .env, never at a real one."""
    monkeypatch.setenv("GROQ_MODEL", "x")  # makes monkeypatch restore the variable afterwards
    monkeypatch.delenv("GROQ_MODEL")
    path = tmp_path / ".env"
    path.write_text("")
    monkeypatch.setattr("dotenv.main.find_dotenv", lambda *args, **kwargs: str(path))
    return path


def test_default_model_without_an_override(dotenv_file):
    assert Settings.from_env().model == DEFAULT_MODEL


def test_groq_model_from_the_environment(dotenv_file, monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "from-env")
    assert Settings.from_env().model == "from-env"


def test_groq_model_from_dotenv(dotenv_file):
    dotenv_file.write_text("GROQ_MODEL=from-dotenv\n")
    assert Settings.from_env().model == "from-dotenv"

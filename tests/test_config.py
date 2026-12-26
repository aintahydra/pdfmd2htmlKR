"""Tests for layered configuration loading (defaults < config.toml < env vars)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pdf2html.config import Settings, load_settings
from pdf2html.main import create_app


def test_default_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pdf2html.config.resolve_config_file", lambda explicit_path=None: None)
    cfg = Settings(_env_file=None)
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8000
    assert cfg.default_provider == "ollama"
    assert cfg.max_chunk_chars == 1800
    assert cfg.context_mode == "full"
    assert cfg.ollama_base_url == "http://127.0.0.1:11434"
    assert cfg.ollama_model == "qwen2.5:7b"
    assert cfg.pdf_dir_path.name == "pdfs"
    assert cfg.markdown_dir_path.name == "markdown"


def test_toml_config_overrides_defaults(tmp_path: Path) -> None:
    toml_file = tmp_path / "custom.toml"
    toml_file.write_text(
        """
[server]
host = "0.0.0.0"
port = 9001

[storage]
pdf_dir = "custom_pdfs"
markdown_dir = "custom_md"

[translation]
default_provider = "google"
max_chunk_chars = 1200
context_mode = "sliding"
context_tail_blocks = 2
max_glossary_terms = 25

[providers.ollama]
base_url = "http://192.168.1.50:11434"
model = "gemma3:12b"
timeout_seconds = 180
num_ctx = 8192
""",
        encoding="utf-8",
    )

    cfg = load_settings(config_path=toml_file, _env_file=None)
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 9001
    assert cfg.pdf_dir == Path("custom_pdfs")
    assert cfg.markdown_dir == Path("custom_md")
    assert cfg.default_provider == "google"
    assert cfg.max_chunk_chars == 1200
    assert cfg.context_mode == "sliding"
    assert cfg.context_tail_blocks == 2
    assert cfg.max_glossary_terms == 25
    assert cfg.ollama_base_url == "http://192.168.1.50:11434"
    assert cfg.ollama_model == "gemma3:12b"
    assert cfg.ollama_timeout_seconds == 180
    assert cfg.ollama_num_ctx == 8192


def test_env_overrides_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    toml_file = tmp_path / "custom.toml"
    toml_file.write_text(
        """
[providers.ollama]
base_url = "http://from-toml:11434"
model = "from-toml-model"
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("OLLAMA_MODEL", "from-env-model")
    cfg = load_settings(config_path=toml_file, _env_file=None)
    assert cfg.ollama_base_url == "http://from-toml:11434"
    assert cfg.ollama_model == "from-env-model"


def test_missing_explicit_config_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(config_path=tmp_path / "does_not_exist.toml")


def test_health_endpoint(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        pdf_dir=tmp_path / "pdfs",
        markdown_dir=tmp_path / "markdown",
        data_dir=tmp_path / "data",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert (tmp_path / "pdfs").is_dir()
        assert (tmp_path / "markdown").is_dir()
        assert (tmp_path / "data").is_dir()

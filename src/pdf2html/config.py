"""Layered application configuration: defaults < config.toml < .env / env vars."""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, Field
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

# Project root: .../src/pdf2html/config.py -> parents[2]
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_FILENAME = "config.toml"

# Mapping from nested TOML paths (section, ..., key) -> flat Settings field name
_TOML_KEY_MAP: dict[tuple[str, ...], str] = {
    ("server", "host"): "host",
    ("server", "port"): "port",
    ("storage", "pdf_dir"): "pdf_dir",
    ("storage", "markdown_dir"): "markdown_dir",
    ("storage", "data_dir"): "data_dir",
    ("storage", "web_dir"): "web_dir",
    ("storage", "max_upload_mb"): "max_upload_mb",
    ("storage", "render_dpi"): "render_dpi",
    ("translation", "default_provider"): "default_provider",
    ("translation", "target_language"): "target_language",
    ("translation", "max_chunk_chars"): "max_chunk_chars",
    ("translation", "context_mode"): "context_mode",
    ("translation", "context_tail_blocks"): "context_tail_blocks",
    ("translation", "max_glossary_terms"): "max_glossary_terms",
    ("translation", "tone"): "translation_tone",
    ("providers", "ollama", "base_url"): "ollama_base_url",
    ("providers", "ollama", "model"): "ollama_model",
    ("providers", "ollama", "timeout_seconds"): "ollama_timeout_seconds",
    ("providers", "ollama", "num_ctx"): "ollama_num_ctx",
    ("providers", "gemini", "api_key"): "gemini_api_key",
    ("providers", "gemini", "model"): "gemini_model",
    ("providers", "openai", "api_key"): "openai_api_key",
    ("providers", "openai", "base_url"): "openai_base_url",
    ("providers", "openai", "model"): "openai_model",
    ("providers", "anthropic", "api_key"): "anthropic_api_key",
    ("providers", "anthropic", "model"): "anthropic_model",
    ("providers", "deepl", "api_key"): "deepl_api_key",
}


def _flatten_toml(data: dict[str, Any]) -> dict[str, Any]:
    """Extract known nested TOML keys into flat Settings field names."""
    flat: dict[str, Any] = {}
    for path_keys, field_name in _TOML_KEY_MAP.items():
        node: Any = data
        found = True
        for key in path_keys:
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                found = False
                break
        if found and node is not None:
            flat[field_name] = node
    return flat


def resolve_config_file(explicit_path: str | Path | None = None) -> Path | None:
    """Resolve the active config.toml path, or return None if not present."""
    candidate = explicit_path or os.environ.get("PDF2HTML_CONFIG")
    if candidate:
        p = Path(candidate).expanduser()
        if not p.is_absolute():
            p = (PROJECT_ROOT / p).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Configuration file not found: {p}")
        return p

    default_path = PROJECT_ROOT / DEFAULT_CONFIG_FILENAME
    return default_path if default_path.is_file() else None


class LayeredTomlSettingsSource(PydanticBaseSettingsSource):
    """Settings source that reads nested sections from config.toml."""

    def __init__(self, settings_cls: type[BaseSettings], toml_path: Path | None = None) -> None:
        super().__init__(settings_cls)
        self._toml_path = toml_path
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        path = self._toml_path if self._toml_path is not None else resolve_config_file()
        if path is None or not path.is_file():
            return {}
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
        return _flatten_toml(raw)

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        value = self._data.get(field_name)
        return value, field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._data)


class Settings(BaseSettings):
    """Runtime settings for pdf2html.

    Precedence (highest to lowest):
      1. Explicit keyword arguments (`Settings(...)`)
      2. Process environment variables
      3. `.env` file
      4. `config.toml` (or path from `PDF2HTML_CONFIG`)
      5. Built-in defaults
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices("PDF2HTML_HOST", "HOST", "host"),
    )
    port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("PDF2HTML_PORT", "PORT", "port"),
    )

    # Storage & Rendering
    pdf_dir: Path = Field(
        default=Path("pdfs"),
        validation_alias=AliasChoices("PDF2HTML_PDF_DIR", "pdf_dir"),
    )
    markdown_dir: Path = Field(
        default=Path("markdown"),
        validation_alias=AliasChoices("PDF2HTML_MARKDOWN_DIR", "markdown_dir"),
    )
    data_dir: Path = Field(
        default=Path("data"),
        validation_alias=AliasChoices("PDF2HTML_DATA_DIR", "data_dir"),
    )
    web_dir: Path = Field(
        default=Path("web"),
        validation_alias=AliasChoices("PDF2HTML_WEB_DIR", "web_dir"),
    )
    max_upload_mb: int = Field(
        default=50,
        ge=1,
        le=500,
        validation_alias=AliasChoices("PDF2HTML_MAX_UPLOAD_MB", "max_upload_mb"),
    )
    render_dpi: int = Field(
        default=150,
        ge=72,
        le=300,
        validation_alias=AliasChoices("PDF2HTML_RENDER_DPI", "render_dpi"),
    )

    # Translation & Per-File Context
    default_provider: Literal["google", "gemini", "openai", "anthropic", "deepl", "ollama"] = Field(
        default="ollama",
        validation_alias=AliasChoices("PDF2HTML_DEFAULT_PROVIDER", "default_provider"),
    )
    target_language: str = Field(
        default="ko",
        validation_alias=AliasChoices("PDF2HTML_TARGET_LANGUAGE", "target_language"),
    )
    max_chunk_chars: int = Field(
        default=1800,
        ge=300,
        le=16000,
        validation_alias=AliasChoices("PDF2HTML_MAX_CHUNK_CHARS", "max_chunk_chars"),
    )
    context_mode: Literal["full", "sliding", "off"] = Field(
        default="full",
        validation_alias=AliasChoices("PDF2HTML_CONTEXT_MODE", "context_mode"),
    )
    context_tail_blocks: int = Field(
        default=3,
        ge=0,
        le=10,
        validation_alias=AliasChoices("PDF2HTML_CONTEXT_TAIL_BLOCKS", "context_tail_blocks"),
    )
    max_glossary_terms: int = Field(
        default=40,
        ge=0,
        le=200,
        validation_alias=AliasChoices("PDF2HTML_MAX_GLOSSARY_TERMS", "max_glossary_terms"),
    )
    translation_tone: str = Field(
        default="자연스러운 한국어 기술 문어체(~한다/~이다)",
        validation_alias=AliasChoices("PDF2HTML_TRANSLATION_TONE", "translation_tone"),
    )

    # Provider Credentials & Settings
    gemini_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("GEMINI_API_KEY", "gemini_api_key"),
    )
    gemini_model: str = Field(
        default="gemini-2.5-flash",
        validation_alias=AliasChoices("GEMINI_MODEL", "gemini_model"),
    )

    openai_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_API_KEY", "openai_api_key"),
    )
    openai_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_BASE_URL", "openai_base_url"),
    )
    openai_model: str = Field(
        default="gpt-4o-mini",
        validation_alias=AliasChoices("OPENAI_MODEL", "openai_model"),
    )

    anthropic_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "anthropic_api_key"),
    )
    anthropic_model: str = Field(
        default="claude-sonnet-4-5",
        validation_alias=AliasChoices("ANTHROPIC_MODEL", "anthropic_model"),
    )

    deepl_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("DEEPL_API_KEY", "deepl_api_key"),
    )

    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "ollama_base_url"),
    )
    ollama_model: str = Field(
        default="qwen2.5:7b",
        validation_alias=AliasChoices("OLLAMA_MODEL", "ollama_model"),
    )
    ollama_timeout_seconds: int = Field(
        default=120,
        ge=5,
        le=600,
        validation_alias=AliasChoices("OLLAMA_TIMEOUT_SECONDS", "ollama_timeout_seconds"),
    )
    ollama_num_ctx: int = Field(
        default=4096,
        ge=512,
        le=131072,
        validation_alias=AliasChoices("OLLAMA_NUM_CTX", "ollama_num_ctx"),
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            LayeredTomlSettingsSource(settings_cls),
            file_secret_settings,
        )

    def resolve_path(self, path: Path) -> Path:
        """Resolve relative paths against the project root."""
        if path.is_absolute():
            return path
        return (PROJECT_ROOT / path).resolve()

    @property
    def pdf_dir_path(self) -> Path:
        return self.resolve_path(self.pdf_dir)

    @property
    def markdown_dir_path(self) -> Path:
        return self.resolve_path(self.markdown_dir)

    @property
    def data_dir_path(self) -> Path:
        return self.resolve_path(self.data_dir)

    @property
    def web_dir_path(self) -> Path:
        return self.resolve_path(self.web_dir)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def ensure_directories(self) -> None:
        """Create required runtime directories if they do not exist."""
        self.pdf_dir_path.mkdir(parents=True, exist_ok=True)
        self.markdown_dir_path.mkdir(parents=True, exist_ok=True)
        self.data_dir_path.mkdir(parents=True, exist_ok=True)


def load_settings(config_path: str | Path | None = None, **overrides: Any) -> Settings:
    """Load Settings optionally pointing at an explicit config.toml path."""
    prev = os.environ.get("PDF2HTML_CONFIG")
    try:
        if config_path is not None:
            os.environ["PDF2HTML_CONFIG"] = str(config_path)
        return Settings(**overrides)
    finally:
        if config_path is not None:
            if prev is None:
                os.environ.pop("PDF2HTML_CONFIG", None)
            else:
                os.environ["PDF2HTML_CONFIG"] = prev


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()

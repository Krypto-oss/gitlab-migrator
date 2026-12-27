"""Configuration loading. Secrets are sourced only from environment variables."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class ForgejoConfig:
    url: str
    api_base: str = "/api/v1"
    token_env: str = "FORGEJO_TOKEN"
    verify_tls: bool = True
    token_value: str | None = field(default=None, repr=False, compare=False)

    @property
    def token(self) -> str | None:
        return self.token_value or os.environ.get(self.token_env)


@dataclass(frozen=True)
class Config:
    forgejo: ForgejoConfig
    work_dir: Path


def load_config(path: str | None = None) -> Config:
    raw: dict = {}
    if path:
        with Path(path).expanduser().open("rb") as handle:
            raw = tomllib.load(handle)
    section = raw.get("forgejo", {})
    url = os.environ.get("FORGEJO_URL", section.get("url", "")).strip().rstrip("/")
    if not url:
        raise ValueError("Forgejo URL missing: set FORGEJO_URL or [forgejo].url in config")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Forgejo URL must be an absolute http(s) URL")
    api_base = section.get("api_base", "/api/v1")
    if not api_base.startswith("/") or ".." in api_base:
        raise ValueError("forgejo.api_base must be an absolute API path")
    forgejo = ForgejoConfig(
        url=url,
        api_base=api_base.rstrip("/"),
        token_env=section.get("token_env", "FORGEJO_TOKEN"),
        verify_tls=bool(section.get("verify_tls", True)),
    )
    migration = raw.get("migration", {})
    work_dir = Path(migration.get("work_dir", "./work")).expanduser()
    return Config(forgejo=forgejo, work_dir=work_dir)

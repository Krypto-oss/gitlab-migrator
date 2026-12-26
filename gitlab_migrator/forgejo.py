"""Minimal Forgejo 15+ API client using only the Python standard library."""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from urllib.parse import urljoin

from .config import ForgejoConfig


class ForgejoAPIError(RuntimeError):
    pass


class ForgejoClient:
    def __init__(self, config: ForgejoConfig):
        self.config = config

    def request(self, path: str):
        url = self.config.url + self.config.api_base + path
        headers = {"Accept": "application/json", "User-Agent": "gitlab-forgejo-migrator/0.1"}
        if self.config.token:
            headers["Authorization"] = f"token {self.config.token}"
        request = urllib.request.Request(url, headers=headers)
        context = None if self.config.verify_tls else ssl._create_unverified_context()
        try:
            with urllib.request.urlopen(request, context=context, timeout=20) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as exc:
            detail = exc.read(2048).decode("utf-8", "replace")
            raise ForgejoAPIError(f"Forgejo API returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ForgejoAPIError(f"Could not reach Forgejo: {exc.reason}") from exc

    def check(self) -> tuple[str, dict | None]:
        version_data = self.request("/version")
        version = str(version_data.get("version", "")) if isinstance(version_data, dict) else ""
        numbers = []
        for part in version.split(".")[:2]:
            digits = "".join(ch for ch in part if ch.isdigit())
            numbers.append(int(digits) if digits else 0)
        numbers += [0] * (2 - len(numbers))
        if tuple(numbers) < (15, 0):
            raise ForgejoAPIError(f"Forgejo 15.0+ required; server reported {version or 'unknown'}")
        user = self.request("/user") if self.config.token else None
        return version, user

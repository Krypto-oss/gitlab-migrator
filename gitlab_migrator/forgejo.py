"""Forgejo 15+ API client and repository import helpers."""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import ForgejoConfig


class ForgejoAPIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class ForgejoClient:
    def __init__(self, config: ForgejoConfig):
        self.config = config

    def request(self, path: str, method: str = "GET", payload: dict | None = None):
        url = self.config.url + self.config.api_base + path
        headers = {"Accept": "application/json", "User-Agent": "gitlab-forgejo-migrator/0.1"}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        if self.config.token:
            headers["Authorization"] = f"token {self.config.token}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        context = None if self.config.verify_tls else ssl._create_unverified_context()
        try:
            with urllib.request.urlopen(request, context=context, timeout=60) as response:
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            detail = exc.read(2048).decode("utf-8", "replace")
            raise ForgejoAPIError(f"Forgejo API returned HTTP {exc.code}: {detail}", exc.code) from exc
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

    @staticmethod
    def _quote(value: str) -> str:
        return urllib.parse.quote(value, safe="")

    def get_repository(self, owner: str, name: str):
        try:
            return self.request(f"/repos/{self._quote(owner)}/{self._quote(name)}")
        except ForgejoAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def ensure_organization(self, username: str, full_name: str, description: str = "") -> tuple[dict, bool]:
        try:
            existing = self.request(f"/orgs/{self._quote(username)}")
            if isinstance(existing, dict):
                return existing, False
        except ForgejoAPIError as exc:
            if exc.status != 404:
                raise
        created = self.request("/orgs", "POST", {
            "username": username,
            "full_name": full_name or username,
            "description": description or "",
            "visibility": "public",
        })
        return created, True

    def ensure_repository(
        self, owner: str, name: str, description: str = "", private: bool = True,
        default_branch: str | None = None, organization: bool = False,
    ) -> tuple[dict, bool]:
        existing = self.get_repository(owner, name)
        if existing is not None:
            return existing, False
        body = {
            "name": name,
            "description": description or "",
            "private": bool(private),
            "auto_init": False,
        }
        if default_branch:
            body["default_branch"] = default_branch
        endpoint = f"/orgs/{self._quote(owner)}/repos" if organization else "/user/repos"
        created = self.request(endpoint, "POST", body)
        return created, True

    def push_repository(self, local_repo: str | Path, clone_url: str, username: str) -> None:
        """Push branches and tags using a temporary askpass script; token stays in env."""
        token = self.config.token
        if not token:
            raise ForgejoAPIError("A Forgejo API token is required to push repositories")
        repo = Path(local_repo).resolve()
        if not (repo / "HEAD").is_file() or not (repo / "objects").is_dir():
            raise ValueError(f"Not a bare Git repository: {repo}")
        suffix = ".py"
        with tempfile.TemporaryDirectory(prefix="gitlab-forgejo-askpass-") as temp_dir:
            helper = Path(temp_dir) / ("askpass" + suffix)
            helper.write_text(
                "import os, sys\n"
                "prompt = sys.argv[1].lower() if len(sys.argv) > 1 else ''\n"
                "print(os.environ['FORGEJO_GIT_USERNAME'] if 'username' in prompt else os.environ['FORGEJO_GIT_TOKEN'])\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update({
                "GIT_ASKPASS": f'"{sys.executable}" "{helper}"',
                "GIT_TERMINAL_PROMPT": "0",
                "FORGEJO_GIT_USERNAME": username,
                "FORGEJO_GIT_TOKEN": token,
            })
            subprocess.run(
                ["git", "remote", "add", "forgejo-migration", clone_url],
                cwd=repo, env=env, check=True, capture_output=True, text=True,
            )
            try:
                for args in (["push", "forgejo-migration", "--all"],
                             ["push", "forgejo-migration", "--tags"]):
                    result = subprocess.run(
                        ["git", *args], cwd=repo, env=env, check=False,
                        capture_output=True, text=True,
                    )
                    if result.returncode:
                        detail = (result.stderr or result.stdout).replace(token, "[REDACTED]")
                        raise RuntimeError(f"Git {' '.join(args)} failed for {repo.name}: {detail.strip()}")
            finally:
                subprocess.run(
                    ["git", "remote", "remove", "forgejo-migration"],
                    cwd=repo, env=env, check=False, capture_output=True, text=True,
                )

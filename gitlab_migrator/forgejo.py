"""Forgejo 15+ API client and repository import helpers."""
from __future__ import annotations

import json
import os
import shlex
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

    def local_clone_url(self, clone_url: str | None, owner: str, repository: str) -> str:
        """Route Git pushes through the configured direct Forgejo origin, not ROOT_URL/proxy."""
        base = urllib.parse.urlsplit(self.config.url)
        if clone_url:
            remote = urllib.parse.urlsplit(str(clone_url))
            path = remote.path
        else:
            path = "/" + urllib.parse.quote(owner, safe="") + "/" + urllib.parse.quote(repository, safe="") + ".git"
        prefix = base.path.rstrip("/")
        if prefix and not (path == prefix or path.startswith(prefix + "/")):
            path = prefix + path
        return urllib.parse.urlunsplit((base.scheme, base.netloc, path, "", ""))

    def get_user(self, username: str):
        try:
            return self.request(f"/users/{self._quote(username)}")
        except ForgejoAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def ensure_user(self, username: str, email: str, full_name: str,
                    password: str) -> tuple[dict, bool]:
        """Create a regular Forgejo user, requiring a password change at first login."""
        existing = self.get_user(username)
        if existing is not None:
            return existing, False
        created = self.request("/admin/users", "POST", {
            "username": username,
            "email": email,
            "full_name": full_name or username,
            "password": password,
            "must_change_password": True,
            "send_notify": False,
        })
        return created, True

    def ensure_user_repository(
        self, owner: str, name: str, description: str = "", private: bool = True,
        default_branch: str | None = None,
    ) -> tuple[dict, bool]:
        """Create/reuse a repository owned by a specific Forgejo user via admin API."""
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
        created = self.request(
            f"/admin/users/{self._quote(owner)}/repos", "POST", body
        )
        return created, True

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

    def push_lfs(self, local_repo: str | Path, clone_url: str, username: str) -> None:
        """Upload all referenced LFS objects using the same ephemeral askpass flow."""
        token = self.config.token
        if not token:
            raise ForgejoAPIError("A Forgejo API token is required to push LFS objects")
        repo = Path(local_repo).resolve()
        with tempfile.TemporaryDirectory(prefix="gitlab-forgejo-lfs-askpass-") as temp_dir:
            helper = Path(temp_dir) / "askpass.py"
            helper.write_text(
                "import os, sys\n"
                "prompt = sys.argv[1].lower() if len(sys.argv) > 1 else ''\n"
                "print(os.environ['FORGEJO_GIT_USERNAME'] if 'username' in prompt else os.environ['FORGEJO_GIT_TOKEN'])\n",
                encoding="utf-8",
            )
            launcher = Path(temp_dir) / "askpass"
            launcher.write_text(
                "#!/bin/sh\n"
                f"exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} \"$@\"\n",
                encoding="utf-8",
            )
            launcher.chmod(0o700)
            env = os.environ.copy()
            env.update({
                "GIT_ASKPASS": str(launcher),
                "GIT_TERMINAL_PROMPT": "0",
                "FORGEJO_GIT_USERNAME": username,
                "FORGEJO_GIT_TOKEN": token,
            })
            subprocess.run(["git", "remote", "add", "forgejo-migration-lfs", clone_url],
                           cwd=repo, env=env, check=True, capture_output=True, text=True)
            try:
                result = subprocess.run(
                    ["git", "lfs", "push", "--all", "forgejo-migration-lfs"],
                    cwd=repo, env=env, check=False, capture_output=True, text=True,
                )
                if result.returncode:
                    detail = (result.stderr or result.stdout).replace(token, "[REDACTED]")
                    raise RuntimeError(f"Git LFS push failed for {repo.name}: {detail.strip()}")
            finally:
                subprocess.run(["git", "remote", "remove", "forgejo-migration-lfs"],
                               cwd=repo, env=env, check=False, capture_output=True, text=True)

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
            launcher = Path(temp_dir) / "askpass"
            launcher.write_text(
                "#!/bin/sh\n"
                f"exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} \"$@\"\n",
                encoding="utf-8",
            )
            launcher.chmod(0o700)
            env = os.environ.copy()
            env.update({
                "GIT_ASKPASS": str(launcher),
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



def provision_users(
    user_mapping: list[dict],
    client: ForgejoClient,
    credentials_path: str | Path,
    progress=None,
    required_user_ids: set[int] | None = None,
) -> dict:
    """Create opted-in users and keep generated first-login passwords in a private local file."""
    import secrets
    import stat

    credentials_file = Path(credentials_path).expanduser().resolve()
    credentials_file.parent.mkdir(parents=True, exist_ok=True)
    credentials = {}
    if credentials_file.exists():
        try:
            credentials = json.loads(credentials_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Cannot safely read existing credentials file {credentials_file}: {exc}") from exc
        if not isinstance(credentials, dict):
            raise RuntimeError("Existing user-credentials.json must contain a JSON object")

    created, reused, skipped = [], [], []
    by_id = {
        int(item["gitlab_user_id"]): item for item in user_mapping
        if item.get("gitlab_user_id") is not None
    }
    existing_by_username = {}
    for item in user_mapping:
        username = str(item.get("forgejo_username") or "").strip()
        if username and username not in existing_by_username:
            existing_by_username[username] = client.get_user(username)
    for ident in (required_user_ids or set()):
        item = by_id.get(int(ident))
        if item is None:
            raise RuntimeError(f"GitLab user {ident} owns a repository/snippet but has no user-mapping.json entry")
        username = str(item.get("forgejo_username") or "").strip()
        if not username:
            raise RuntimeError(f"GitLab user {ident} owns a repository/snippet but has no Forgejo username mapping")
        if existing_by_username.get(username) is None and (
            not item.get("create_user") or not str(item.get("email") or "").strip()
        ):
            raise RuntimeError(
                f"GitLab user {ident} maps to '{username}', but that Forgejo account does not exist "
                "and cannot be created from the current mapping (check create_user and email)."
            )

    def persist_credentials():
        temp = credentials_file.with_suffix(credentials_file.suffix + ".tmp")
        temp.write_text(json.dumps(credentials, indent=2) + "\n", encoding="utf-8")
        try:
            temp.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        temp.replace(credentials_file)
        try:
            credentials_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

    for item in user_mapping:
        username = str(item.get("forgejo_username") or "").strip()
        gitlab_id = item.get("gitlab_user_id")
        if not username:
            item["provisioning_status"] = "skipped_missing_mapping"
            skipped.append({"gitlab_user_id": gitlab_id, "reason": "Forgejo username mapping is blank"})
            continue
        existing = existing_by_username.get(username)
        if existing is not None:
            reused.append(username)
            item["provisioning_status"] = "existing"
            continue
        if not item.get("create_user", False):
            item["provisioning_status"] = "skipped_not_enabled"
            skipped.append({"gitlab_user_id": gitlab_id, "forgejo_username": username,
                            "reason": "account does not exist and create_user is disabled"})
            continue
        email = str(item.get("email") or "").strip()
        if not email:
            item["provisioning_status"] = "skipped_missing_email"
            skipped.append({"gitlab_user_id": gitlab_id, "forgejo_username": username,
                            "reason": "GitLab user has no email address"})
            continue
        entry = credentials.get(username)
        if not isinstance(entry, dict) or not entry.get("password"):
            entry = {
                "gitlab_user_id": gitlab_id,
                "forgejo_username": username,
                "email": email,
                "password": secrets.token_urlsafe(32),
                "status": "pending",
                "must_change_password": True,
            }
            credentials[username] = entry
            persist_credentials()
        try:
            client.ensure_user(
                username, email, str(item.get("full_name") or username),
                str(entry["password"]),
            )
        except Exception:
            entry["status"] = "pending_after_error"
            persist_credentials()
            raise
        entry["status"] = "created"
        persist_credentials()
        item["provisioning_status"] = "created"
        created.append(username)
        if progress:
            progress("users", f"Created Forgejo user {username}")
    return {
        "users_created": created,
        "users_reused": reused,
        "users_skipped": skipped,
        "credentials_file": str(credentials_file) if credentials else None,
        "credentials_file_permissions": "owner-read/write (0600 where supported)" if credentials else None,
        "note": "Generated passwords are stored only in the local protected credentials file; users must change them at first login.",
    }


def _forgejo_slug(value: str) -> str:
    import re
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip(".-").lower()
    if not slug:
        raise ValueError(f"Cannot convert GitLab path to a Forgejo name: {value!r}")
    return slug[:100]


def migrate_repositories(
    mapping: dict,
    bare_root: str | Path,
    client: ForgejoClient,
    progress=None,
    user_mapping: list[dict] | None = None,
) -> dict:
    """Create/reuse Forgejo orgs and repos, then push reconstructed branches/tags.

    Group projects are placed in an organization named after their top-level
    GitLab group. User-owned projects are placed under the mapped Forgejo user.
    """
    version, current_user = client.check()
    if not isinstance(current_user, dict) or not current_user.get("login"):
        raise ForgejoAPIError("Forgejo token must identify the current user")
    login = str(current_user["login"])
    namespaces = {int(item["id"]): item for item in mapping.get("namespaces", [])
                  if item.get("id") is not None}
    root_for: dict[int, int] = {}
    mapped_users = {
        int(item["gitlab_user_id"]): str(item.get("forgejo_username") or item.get("suggested_forgejo_username") or "")
        for item in (user_mapping or [])
        if item.get("gitlab_user_id") is not None
    }

    def root_namespace(namespace_id: int) -> int:
        if namespace_id in root_for:
            return root_for[namespace_id]
        current, seen = namespace_id, set()
        while current in namespaces and current not in seen:
            seen.add(current)
            parent = namespaces[current].get("parent_id")
            if parent in (None, ""):
                break
            try:
                current = int(parent)
            except (TypeError, ValueError):
                break
        root_for[namespace_id] = current
        return current

    org_cache: dict[str, dict] = {}
    created_orgs: list[str] = []
    created_repos: list[str] = []
    reused_repos: list[str] = []
    pushed_repos: list[str] = []
    skipped_repos: list[dict] = []
    project_destinations: dict[str, dict] = {}
    seen_destinations: set[str] = set()
    bare = Path(bare_root).resolve()

    for index, project in enumerate(mapping.get("projects", []), start=1):
        namespace_id = project.get("namespace_id")
        namespace = namespaces.get(int(namespace_id)) if namespace_id is not None else None
        storage = str(project.get("repository_storage") or "default")
        repository_path = str(project.get("repository_path") or "")
        local_repo = bare / storage / repository_path
        if not local_repo.is_dir():
            # A non-default storage name can differ in the bundle directory
            # even when the database column is empty; search exact relative path.
            matches = list(bare.glob(f"*/{repository_path}"))
            if len(matches) == 1:
                local_repo = matches[0]
            else:
                skipped_repos.append({"project_id": project.get("id"), "reason": "reconstructed repository not found"})
                continue
        storage = local_repo.relative_to(bare).parts[0]

        if namespace is not None:
            root_id = root_namespace(int(namespace_id))
            root_ns = namespaces.get(root_id, namespace)
            is_group = str(root_ns.get("type") or "").lower() == "group"
            if is_group:
                org = _forgejo_slug(str(root_ns.get("path") or root_ns.get("name") or "gitlab"))
                if org not in org_cache:
                    org_data, was_created = client.ensure_organization(
                        org, str(root_ns.get("name") or org),
                        str(root_ns.get("description") or ""),
                    )
                    org_cache[org] = org_data
                    if was_created:
                        created_orgs.append(org)
                full_ns = str(project.get("namespace_path") or "")
                segments = [part for part in full_ns.split("/") if part]
                root_path = str(root_ns.get("path") or root_ns.get("name") or "")
                try:
                    root_index = segments.index(root_path)
                    nested = segments[root_index + 1:]
                except ValueError:
                    nested = segments[1:]
                repo_parts = nested + [str(project.get("path") or project.get("id"))]
                owner, repo_name, is_org = org, _forgejo_slug("-".join(repo_parts)), True
            else:
                owner_id = int(namespace.get("owner_id") or project.get("creator_id") or 0)
                owner = mapped_users.get(owner_id, "")
                if not owner:
                    skipped_repos.append({
                        "project_id": project.get("id"),
                        "reason": f"no Forgejo user mapping for GitLab user {owner_id}",
                    })
                    continue
                full_ns = str(project.get("namespace_path") or "")
                repo_parts = [part for part in full_ns.split("/") if part]
                repo_parts = repo_parts[1:] + [str(project.get("path") or project.get("id"))]
                repo_name, is_org = _forgejo_slug("-".join(repo_parts)), False
        else:
            owner_id = int(project.get("creator_id") or 0)
            owner = mapped_users.get(owner_id, "")
            if not owner:
                skipped_repos.append({
                    "project_id": project.get("id"),
                    "reason": f"no Forgejo user mapping for GitLab user {owner_id}",
                })
                continue
            repo_name, is_org = _forgejo_slug(str(project.get("path") or project.get("id"))), False

        destination_key = f"{owner.lower()}/{repo_name.lower()}"
        if destination_key in seen_destinations:
            skipped_repos.append({
                "project_id": project.get("id"),
                "reason": f"destination name collision: {destination_key}",
            })
            continue
        seen_destinations.add(destination_key)

        visibility = str(project.get("visibility_level") or "0")
        private = visibility != "20"
        if is_org:
            repo_data, was_created = client.ensure_repository(
                owner, repo_name, str(project.get("description") or ""), private,
                project.get("default_branch"), organization=True,
            )
        else:
            repo_data, was_created = client.ensure_user_repository(
                owner, repo_name, str(project.get("description") or ""), private,
                project.get("default_branch"),
            )
        full_name = str(repo_data.get("full_name") or f"{owner}/{repo_name}")
        if was_created:
            created_repos.append(full_name)
        else:
            reused_repos.append(full_name)

        clone_url = client.local_clone_url(repo_data.get("clone_url"), owner, repo_name)
        if progress:
            progress("push", f"Pushing {index}/{len(mapping.get('projects', []))}: {full_name}")
        client.push_repository(local_repo, str(clone_url), login)
        pushed_repos.append(full_name)
        project_destinations[str(project.get("id"))] = {
            "owner": owner, "repo": repo_name, "full_name": full_name,
            "clone_url": str(clone_url), "username": login,
            "repository_path": repository_path, "wiki_repository_path": project.get("wiki_repository_path"),
            "storage": storage,
        }

    return {
        "forgejo_version": version,
        "authenticated_user": login,
        "organizations_created": created_orgs,
        "repositories_created": created_repos,
        "repositories_reused": reused_repos,
        "repositories_pushed": pushed_repos,
        "repositories_skipped": skipped_repos,
        "project_destinations": project_destinations,
        "note": "Push transfers Git branches and tags. Existing remote-only refs are not deleted.",
    }

"""Extended Forgejo migration stages: snippets, LFS, wikis, and merge requests.

The stages are deliberately conservative: they never delete destination data,
never force-push, and preserve source-state metadata when Forgejo cannot
represent GitLab's exact state.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import urllib.parse
from pathlib import Path

from .forgejo import ForgejoAPIError, _forgejo_slug


def _safe_repo_path(root: Path, storage: str, repository_path: str) -> Path | None:
    candidate = (root / storage / repository_path).resolve()
    if root.resolve() not in candidate.parents:
        return None
    if candidate.is_dir() and (candidate / "HEAD").is_file():
        return candidate
    matches = [p for p in root.glob(f"*/{repository_path}") if p.is_dir() and (p / "HEAD").is_file()]
    return matches[0] if len(matches) == 1 else None


def _ensure_api_file(client, owner: str, repo: str, path: str, content: str, message: str) -> str:
    encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
    endpoint = f"/repos/{client._quote(owner)}/{client._quote(repo)}/contents/{urllib.parse.quote(path, safe='/')}"
    try:
        result = client.request(endpoint, "GET")
        if result:
            return "already_exists"
    except ForgejoAPIError as exc:
        if exc.status != 404:
            raise
    client.request(endpoint, "PUT", {"message": message, "content": encoded})
    return "created"


def validate_destination_names(mapping: dict, user_mapping: list[dict] | None = None) -> dict:
    """Detect deterministic namespace/repository collisions before any remote writes."""
    namespaces = {int(item["id"]): item for item in mapping.get("namespaces", [])
                  if item.get("id") is not None}
    root_cache = {}

    def root_id_for(ident):
        current, seen = int(ident), set()
        while current in namespaces and current not in seen:
            seen.add(current)
            parent = namespaces[current].get("parent_id")
            if parent in (None, ""):
                break
            try:
                current = int(parent)
            except (TypeError, ValueError):
                break
        root_cache[int(ident)] = current
        return current

    mapped_users = {
        int(item["gitlab_user_id"]): str(item.get("forgejo_username") or "")
        for item in (user_mapping or [])
        if item.get("gitlab_user_id") is not None
    }
    username_owners = {}
    email_owners = {}
    for item in (user_mapping or []):
        username = str(item.get("forgejo_username") or "").strip().lower()
        email = str(item.get("email") or "").strip().lower()
        ident = item.get("gitlab_user_id")
        if username:
            if username in username_owners and username_owners[username] != ident:
                raise ValueError(f"Multiple GitLab users map to Forgejo username '{username}'")
            username_owners[username] = ident
        if email:
            if email in email_owners and email_owners[email] != ident:
                raise ValueError(f"Multiple GitLab users share email address '{email}'")
            email_owners[email] = ident
    names, org_sources, planned = {}, {}, []
    for project in mapping.get("projects", []):
        namespace_id = project.get("namespace_id")
        namespace = namespaces.get(int(namespace_id)) if namespace_id is not None else None
        if namespace is not None:
            root_id = root_id_for(namespace_id)
            root_ns = namespaces.get(root_id, namespace)
            if str(root_ns.get("type") or "").lower() == "group":
                owner = _forgejo_slug(str(root_ns.get("path") or root_ns.get("name") or "gitlab"))
                prior = org_sources.get(owner)
                if prior is not None and prior != root_id:
                    raise ValueError(f"GitLab groups {prior} and {root_id} collide on Forgejo organization '{owner}'")
                org_sources[owner] = root_id
                segments = [part for part in str(project.get("namespace_path") or "").split("/") if part]
                root_path = str(root_ns.get("path") or root_ns.get("name") or "")
                try:
                    nested = segments[segments.index(root_path) + 1:]
                except ValueError:
                    nested = segments[1:]
                repo = _forgejo_slug("-".join(nested + [str(project.get("path") or project.get("id"))]))
            else:
                owner_id = int(namespace.get("owner_id") or project.get("creator_id") or 0)
                owner = mapped_users.get(owner_id) or f"<unmapped-user-{owner_id}>"
                segments = [part for part in str(project.get("namespace_path") or "").split("/") if part]
                repo = _forgejo_slug("-".join(segments[1:] + [str(project.get("path") or project.get("id"))]))
        else:
            owner_id = int(project.get("creator_id") or 0)
            owner = mapped_users.get(owner_id) or f"<unmapped-user-{owner_id}>"
            repo = _forgejo_slug(str(project.get("path") or project.get("id")))
        if owner.startswith("<unmapped-user-"):
            raise ValueError(f"No Forgejo username mapping exists for GitLab project {project.get('id')}")
        key = f"{owner.lower()}/{repo.lower()}"
        if key in names:
            raise ValueError(f"Forgejo destination collision: projects {names[key]} and {project.get('id')} both map to {key}")
        names[key] = project.get("id")
        planned.append({"kind": "project", "source_id": project.get("id"), "destination": key})

    for snippet in mapping.get("snippets", []):
        repo = _forgejo_slug(f"gitlab-snippet-{snippet.get('id')}")
        owner_id = int(snippet.get("author_id") or 0)
        owner = mapped_users.get(owner_id) or f"<unmapped-user-{owner_id}>"
        if owner.startswith("<unmapped-user-"):
            raise ValueError(f"No Forgejo username mapping exists for GitLab snippet {snippet.get('id')}")
        key = f"{owner.lower()}/{repo}"
        if key in names:
            raise ValueError(f"Forgejo destination collision: snippet {snippet.get('id')} conflicts with {names[key]} at {key}")
        names[key] = f"snippet:{snippet.get('id')}"
        planned.append({"kind": "snippet", "source_id": snippet.get("id"), "destination": key})
    return {"validated": True, "destinations": planned, "organization_names": sorted(org_sources)}


def build_migration_plan(mapping: dict, bare_root: str | Path, auxiliary_root: str | Path,
                        user_mapping: list[dict] | None = None) -> dict:
    """Build a local-only plan. This function makes no Forgejo API calls."""
    root = Path(bare_root).resolve()
    projects, snippets = [], []
    for project in mapping.get("projects", []):
        local = _safe_repo_path(root, str(project.get("repository_storage") or "default"),
                                str(project.get("repository_path") or ""))
        projects.append({
            "gitlab_project_id": project.get("id"),
            "source_path": project.get("full_path"),
            "repository_available": local is not None,
            "destination_name_proposal": _forgejo_slug(str(project.get("full_path") or project.get("path") or project.get("id")).replace("/", "-")),
        })
    for snippet in mapping.get("snippets", []):
        matches = snippet.get("manifest_matches") or []
        storage = str(matches[0].get("storage") or "default") if matches else "default"
        local = _safe_repo_path(root, storage, str(snippet.get("repository_path") or ""))
        snippets.append({
            "gitlab_snippet_id": snippet.get("id"),
            "title": snippet.get("title"),
            "repository_available": local is not None,
        })
    auxiliary = Path(auxiliary_root)
    lfs_files = sum(1 for p in (auxiliary / "lfs").rglob("*") if p.is_file()) if (auxiliary / "lfs").exists() else 0
    try:
        names = validate_destination_names(mapping, user_mapping)
    except ValueError as exc:
        names = {"validated": False, "error": str(exc)}
    return {
        "mode": "dry-run",
        "destination_name_preflight": names,
        "forgejo_api_called": False,
        "destination_writes_performed": False,
        "projects": projects,
        "snippets": snippets,
        "merge_requests_to_convert": len(mapping.get("merge_requests", [])),
        "lfs_archive_files_available": lfs_files,
        "warnings": [
            "This plan does not validate Forgejo permissions or destination collisions.",
            "Group membership/team permissions are not migrated and must be assigned separately.",
            "GitLab wiki bundle availability must be checked per project.",
            "GitLab merged merge requests are represented as closed Forgejo pull requests with source state preserved, not auto-merged.",
        ],
    }


def migrate_snippets(mapping: dict, bare_root: str | Path, client, progress=None,
                    user_mapping: list[dict] | None = None) -> dict:
    """Publish each recoverable GitLab snippet as its own Forgejo repository."""
    root = Path(bare_root).resolve()
    version, user = client.check()
    if not isinstance(user, dict) or not user.get("login"):
        raise ForgejoAPIError("Forgejo token must identify the current user")
    admin_login = str(user["login"])
    mapped_users = {
        int(item["gitlab_user_id"]): str(item.get("forgejo_username") or "")
        for item in (user_mapping or [])
        if item.get("gitlab_user_id") is not None
    }
    created, reused, pushed, skipped = [], [], [], []
    for index, snippet in enumerate(mapping.get("snippets", []), 1):
        matches = snippet.get("manifest_matches") or []
        storage = str(matches[0].get("storage") or "default") if matches else "default"
        repo_path = str(snippet.get("repository_path") or "")
        local = _safe_repo_path(root, storage, repo_path)
        if local is None:
            skipped.append({"snippet_id": snippet.get("id"), "reason": "snippet repository not reconstructed"})
            continue
        author_id = int(snippet.get("author_id") or 0)
        owner = mapped_users.get(author_id)
        if not owner:
            skipped.append({"snippet_id": snippet.get("id"),
                            "reason": f"no Forgejo user mapping for GitLab snippet author {author_id}"})
            continue
        name = _forgejo_slug(f"gitlab-snippet-{snippet.get('id')}")
        data, was_created = client.ensure_user_repository(
            owner, name, str(snippet.get("description") or snippet.get("title") or ""),
            private=str(snippet.get("visibility_level") or "0") != "20",
        )
        full_name = str(data.get("full_name") or f"{owner}/{name}")
        (created if was_created else reused).append(full_name)
        clone_url = data.get("clone_url") or (
            client.config.url.rstrip("/") + "/" + urllib.parse.quote(owner, safe="") +
            "/" + urllib.parse.quote(name, safe="")
        )
        client.push_repository(local, str(clone_url), admin_login)
        pushed.append(full_name)
        metadata = (
            f"# {snippet.get('title') or name}\n\n"
            f"{snippet.get('description') or ''}\n\n"
            f"- GitLab snippet ID: {snippet.get('id')}\n"
            f"- Original filename: {snippet.get('file_name') or 'unknown'}\n"
            f"- Original author username: {(snippet.get('author') or {}).get('username') or 'unknown'}\n"
            f"- Original visibility level: {snippet.get('visibility_level')}\n"
        )
        try:
            _ensure_api_file(client, owner, name, "GITLAB_MIGRATION.md", metadata,
                             "Record GitLab snippet provenance")
        except ForgejoAPIError as exc:
            skipped.append({"snippet_id": snippet.get("id"), "reason": f"metadata file not written: {exc}"})
        if progress:
            progress("snippets", f"Published snippet {index}/{len(mapping.get('snippets', []))}: {full_name}")
    return {"repositories_created": created, "repositories_reused": reused,
            "repositories_pushed": pushed, "snippets_skipped": skipped,
            "note": "Snippets are standalone repositories; original GitLab snippet IDs and metadata are recorded."}


def _lfs_oid_files(root: Path) -> dict[str, Path]:
    """Index backup files whose basename is a SHA-256 LFS object ID."""
    found: dict[str, Path] = {}
    if not root.exists():
        return found
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        name = path.name.lower()
        if len(name) == 64 and all(ch in "0123456789abcdef" for ch in name):
            found.setdefault(name, path)
    return found


def validate_lfs_preflight(mapping: dict, bare_root: str | Path, lfs_root: str | Path) -> dict:
    """Validate Git LFS availability and every referenced source object before writes."""
    version = subprocess.run(["git", "lfs", "version"], capture_output=True, text=True, check=False)
    if version.returncode:
        raise RuntimeError("Git LFS is required for apply mode; install Git LFS and rerun the dry-run.")
    root = Path(bare_root).resolve()
    index = _lfs_oid_files(Path(lfs_root).resolve())
    referenced: dict[int, set[str]] = {}
    for project in mapping.get("projects", []):
        project_id = int(project.get("id"))
        local = _safe_repo_path(root, str(project.get("repository_storage") or "default"),
                                str(project.get("repository_path") or ""))
        if local is None:
            continue
        result = subprocess.run(["git", "lfs", "ls-files", "--all", "--long"],
                                cwd=local, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RuntimeError(
                f"Cannot inspect Git LFS references for GitLab project {project_id}: {result.stderr.strip()}"
            )
        oids = set()
        for line in result.stdout.splitlines():
            fields = line.split()
            if fields and len(fields[0]) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in fields[0]):
                oids.add(fields[0].lower())
        referenced[project_id] = oids
    missing = []
    checked = 0
    for project_id, oids in referenced.items():
        for oid in sorted(oids):
            source = index.get(oid)
            if source is None:
                missing.append({"project_id": project_id, "oid": oid, "reason": "object absent from backup LFS archive"})
                continue
            digest = hashlib.sha256()
            with source.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            checked += 1
            if digest.hexdigest() != oid:
                missing.append({"project_id": project_id, "oid": oid, "reason": "SHA-256 mismatch"})
    if missing:
        preview = "; ".join(
            f"project {item['project_id']} {item['oid']}: {item['reason']}"
            for item in missing[:8]
        )
        raise RuntimeError(
            f"LFS preflight found {len(missing)} missing or invalid object(s); no Forgejo writes were made. {preview}"
        )
    return {
        "git_lfs_version": version.stdout.strip(),
        "projects_with_lfs_references": sum(bool(oids) for oids in referenced.values()),
        "lfs_objects_referenced": sum(len(oids) for oids in referenced.values()),
        "lfs_objects_verified": checked,
        "lfs_objects_available_in_archive": len(index),
    }


def migrate_lfs(project_destinations: dict, mapping: dict, bare_root: str | Path,
                lfs_root: str | Path, client, progress=None) -> dict:
    """Stage LFS objects in each local bare repo and upload via Git LFS.

    Objects are associated to projects by SHA-256 IDs referenced in the
    repository's Git LFS pointers. A source object is hash-verified before use.
    """
    root, source = Path(bare_root).resolve(), Path(lfs_root).resolve()
    index = _lfs_oid_files(source)
    pushed, missing, unavailable = [], [], []
    for project_id, destination in project_destinations.items():
        repo_path = str(destination.get("repository_path") or "")
        storage = str(destination.get("storage") or "default")
        local = _safe_repo_path(root, storage, repo_path)
        if local is None:
            unavailable.append({"project_id": project_id, "reason": "local Git repository unavailable"})
            continue
        try:
            refs = subprocess.run(["git", "lfs", "ls-files", "--all", "--long"],
                                  cwd=local, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            return {"pushed": pushed, "missing": missing, "unavailable": unavailable,
                    "error": "Git LFS executable is not installed; install Git LFS before migration."}
        if refs.returncode:
            unavailable.append({"project_id": project_id, "reason": "git lfs ls-files failed: " + refs.stderr.strip()})
            continue
        oids = set()
        for line in refs.stdout.splitlines():
            fields = line.split()
            if fields and len(fields[0]) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in fields[0]):
                oids.add(fields[0].lower())
        if not oids:
            continue
        cache = local / "lfs" / "objects"
        for oid in sorted(oids):
            source_file = index.get(oid)
            if source_file is None:
                missing.append({"project_id": project_id, "oid": oid})
                continue
            digest = hashlib.sha256()
            with source_file.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != oid:
                missing.append({"project_id": project_id, "oid": oid, "reason": "SHA-256 mismatch"})
                continue
            target = cache / oid[:2] / oid[2:4] / oid
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy2(source_file, target)
        clone_url = destination.get("clone_url")
        if not clone_url:
            continue
        try:
            client.push_lfs(local, str(clone_url), str(destination.get("username") or ""))
            pushed.append({"project_id": project_id, "objects": len(oids)})
        except Exception as exc:
            unavailable.append({"project_id": project_id, "reason": str(exc)})
        if progress:
            progress("lfs", f"Uploaded LFS objects for project {project_id}")
    return {"pushed": pushed, "missing": missing, "unavailable": unavailable,
            "source_objects_indexed": len(index),
            "note": "LFS object IDs and payload hashes are checked before upload."}


def migrate_wikis(project_destinations: dict, bare_root: str | Path, client, progress=None) -> dict:
    """Push reconstructed wiki bare repositories to Forgejo's .wiki.git endpoint."""
    root = Path(bare_root).resolve()
    pushed, skipped = [], []
    for project_id, destination in project_destinations.items():
        wiki_path = str(destination.get("wiki_repository_path") or "")
        if not wiki_path:
            continue
        local = _safe_repo_path(root, str(destination.get("storage") or "default"), wiki_path)
        if local is None:
            skipped.append({"project_id": project_id, "reason": "wiki bundle/repository not present"})
            continue
        owner, repo = destination["owner"], destination["repo"]
        url = destination.get("clone_url") or (
            client.config.url.rstrip("/") + "/" + urllib.parse.quote(owner, safe="") +
            "/" + urllib.parse.quote(repo, safe="")
        )
        wiki_url = str(url).removesuffix(".git") + ".wiki.git"
        try:
            client.push_repository(local, wiki_url, str(destination["username"]))
            pushed.append({"project_id": project_id, "repository": f"{owner}/{repo}.wiki"})
        except Exception as exc:
            skipped.append({"project_id": project_id, "reason": str(exc)})
        if progress:
            progress("wikis", f"Processed wiki for project {project_id}")
    return {"pushed": pushed, "skipped": skipped}


def migrate_merge_requests(mapping: dict, project_destinations: dict, client, progress=None) -> dict:
    """Convert GitLab merge requests to Forgejo pull requests without auto-merging."""
    created, skipped, closed = [], [], []
    for index, mr in enumerate(mapping.get("merge_requests", []), 1):
        target_project_id = mr.get("target_project_id") or mr.get("project_id")
        source_project_id = mr.get("source_project_id") or target_project_id
        destination = project_destinations.get(str(target_project_id))
        source_destination = project_destinations.get(str(source_project_id))
        if not destination:
            skipped.append({"merge_request_id": mr.get("id"), "reason": "target project repository was not imported"})
            continue
        owner, repo = destination["owner"], destination["repo"]
        source_branch, base = mr.get("source_branch"), mr.get("target_branch")
        if not source_branch or not base:
            skipped.append({"merge_request_id": mr.get("id"), "reason": "source or target branch missing"})
            continue
        if str(source_project_id) != str(target_project_id):
            if not source_destination:
                skipped.append({"merge_request_id": mr.get("id"), "reason": "source fork repository was not imported"})
                continue
            head = f"{source_destination['owner']}:{source_branch}"
        else:
            head = source_branch
        title = str(mr.get("title") or f"GitLab merge request !{mr.get('iid')}")
        original_state = str(mr.get("state") or "unknown").lower()
        body = (
            f"{mr.get('description') or ''}\n\n---\n"
            f"Imported from GitLab merge request !{mr.get('iid')} (ID {mr.get('id')}).\n"
            f"Original state: **{original_state}**\n"
            f"Original author username: {(mr.get('author') or {}).get('username') or 'unknown'}\n"
            f"Original assignee ID: {mr.get('assignee_id') or 'none'}\n"
            f"Original created at: {mr.get('created_at') or 'unknown'}\n"
            f"Original updated at: {mr.get('updated_at') or 'unknown'}\n"
            f"Original merged at: {mr.get('merged_at') or 'unknown'}\n"
            f"Original closed at: {mr.get('closed_at') or 'unknown'}\n"
        )
        payload = {"title": title, "head": head, "base": base, "body": body}
        try:
            endpoint = f"/repos/{client._quote(owner)}/{client._quote(repo)}/pulls"
            marker = f"Imported from GitLab merge request !{mr.get('iid')} (ID {mr.get('id')})."
            existing = None
            page = 1
            while True:
                batch = client.request(endpoint + f"?state=all&limit=50&page={page}") or []
                if not batch:
                    break
                existing = next((item for item in batch
                                 if marker in str(item.get("body") or "")), None)
                if existing:
                    break
                if len(batch) < 50:
                    break
                page += 1
            pr = existing or client.request(endpoint, "POST", payload)
            number = pr.get("number") if isinstance(pr, dict) else None
            if original_state in {"closed", "merged"} and number:
                client.request(
                    f"/repos/{client._quote(owner)}/{client._quote(repo)}/pulls/{number}",
                    "PATCH", {"state": "closed"},
                )
                closed.append({"merge_request_id": mr.get("id"), "pull_request": number,
                               "source_state": original_state})
            created.append({"merge_request_id": mr.get("id"), "pull_request": number,
                            "repository": f"{owner}/{repo}", "source_state": original_state,
                            "already_existed": bool(existing)})
        except ForgejoAPIError as exc:
            skipped.append({"merge_request_id": mr.get("id"), "reason": str(exc)})
        if progress:
            progress("merge_requests", f"Processed merge request {index}/{len(mapping.get('merge_requests', []))}")
    return {"created": created, "closed": closed, "skipped": skipped,
            "note": "Merged GitLab requests are imported as closed PRs with their original merged state recorded; they are not re-merged on Forgejo."}

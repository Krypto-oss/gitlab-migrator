"""One-shot orchestration for offline extraction and Forgejo import."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from .archive import extract_auxiliary_archives, extract_repository_payloads, inspect_archive
from .db_mapping import map_database_to_manifests, write_database_mapping
from .extended import (
    build_migration_plan, migrate_lfs, migrate_merge_requests,
    migrate_snippets, migrate_wikis, validate_destination_names, validate_lfs_preflight,
)
from .forgejo import ForgejoClient, migrate_repositories, provision_users
from .gitaly import reconstruct
from .manifests import inspect_manifests, write_manifest_report

Progress = Callable[[str, str], None]
def _load_user_mapping(root: Path, users: list[dict]) -> list[dict]:
    """Create or enrich the editable mapping without overwriting operator choices."""
    path = root / "user-mapping.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not isinstance(existing, list):
        raise ValueError("user-mapping.json must contain a JSON array")
    by_id = {str(item.get("gitlab_user_id")): item for item in existing}
    result = []
    for user in users:
        ident = user.get("id")
        item = by_id.pop(str(ident), {})
        username = str(user.get("username") or "")
        item.setdefault("gitlab_user_id", ident)
        item.setdefault("gitlab_username", username)
        item.setdefault("email", user.get("email"))
        item.setdefault("full_name", user.get("name") or username)
        item.setdefault("suggested_forgejo_username", username)
        item.setdefault("forgejo_username", item.get("suggested_forgejo_username") or username)
        active = str(user.get("state") or "").lower() == "active"
        bot = str(user.get("bot") or "").lower() in {"t", "true", "1"}
        item.setdefault("create_user", bool(active and not bot and user.get("email")))
        item.setdefault("provisioning_status", "pending")
        result.append(item)
    result.extend(by_id.values())
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result




def _required_user_ids(mapping: dict) -> set[int]:
    namespaces = {
        int(item["id"]): item for item in mapping.get("namespaces", [])
        if item.get("id") is not None
    }
    required = set()

    def root_namespace(ident):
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
        return namespaces.get(current, namespaces.get(int(ident)))

    for project in mapping.get("projects", []):
        namespace_id = project.get("namespace_id")
        namespace = namespaces.get(int(namespace_id)) if namespace_id is not None else None
        root = root_namespace(namespace_id) if namespace is not None else None
        if root is not None and str(root.get("type") or "").lower() == "group":
            continue
        owner_id = (namespace or {}).get("owner_id") or project.get("creator_id")
        try:
            if owner_id is not None:
                required.add(int(owner_id))
        except (TypeError, ValueError):
            pass
    for snippet in mapping.get("snippets", []):
        try:
            if snippet.get("author_id") is not None:
                required.add(int(snippet["author_id"]))
        except (TypeError, ValueError):
            pass
    return required


def run_pipeline(
    archive: str | Path,
    work_dir: str | Path,
    forgejo: ForgejoClient | None = None,
    progress: Progress | None = None,
    dry_run: bool = True,
) -> dict:
    """Run extraction and mapping; destination changes require explicit dry_run=False."""
    source = Path(archive).expanduser().resolve()
    root = Path(work_dir).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Backup archive does not exist: {source}")
    root.mkdir(parents=True, exist_ok=True)

    def emit(stage: str, message: str) -> None:
        if progress:
            progress(stage, message)

    result: dict = {
        "source_archive": str(source),
        "work_dir": str(root),
        "stages": {},
        "destination_writes_performed": False,
        "migration_complete": False,
        "mode": "dry-run" if dry_run else "apply",
        "limitations": [
            "GitLab group membership/team permissions are not migrated; organization membership must be assigned separately.",
            "Only repository data present in the backup can be restored; the supplied archive listing showed no wiki bundle payloads.",
            "GitLab merged merge requests are imported as closed pull requests with original state recorded, not auto-merged.",
            "GitLab CI/CD, artifacts, packages, runners, and registry data are out of scope.",
        ],
    }

    emit("inspect", "Inspecting backup archive")
    result["stages"]["inspect"] = inspect_archive(source)

    emit("manifests", "Validating repository manifests")
    manifest_report = inspect_manifests(str(source))
    write_manifest_report(manifest_report, str(root / "manifest-report.json"))
    result["stages"]["manifests"] = {
        key: manifest_report[key]
        for key in ("manifest_count", "invalid_manifest_count", "step_count",
                    "bundle_paths_present", "bundle_paths_missing",
                    "ref_paths_present", "ref_paths_missing")
    }

    emit("database", "Mapping GitLab database records to repository manifests")
    mapping_report = map_database_to_manifests(source, manifest_report)
    write_database_mapping(mapping_report, str(root / "database-mapping.json"))
    result["stages"]["database_mapping"] = {
        key: mapping_report[key] for key in (
            "namespace_count", "user_count", "project_count", "snippet_count",
            "merge_request_count", "projects_with_repository_manifest",
            "projects_without_repository_manifest", "snippets_with_repository_manifest",
            "snippets_without_repository_manifest")
    }
    user_mapping = _load_user_mapping(root, mapping_report.get("users", []))

    emit("repositories", "Extracting repository bundles and refs")
    payloads = extract_repository_payloads(source, root / "payload")
    result["stages"]["repositories"] = {
        "payload_files_extracted": len(payloads),
        "payload_directory": str(root / "payload"),
    }

    emit("reconstruct", "Reconstructing ordered Gitaly bundle chains")
    bare_repositories = reconstruct(root / "payload", root / "bare")
    result["stages"]["reconstruct"] = {
        "bare_repositories_created": len(bare_repositories),
        "repositories": [str(path) for path in bare_repositories],
        "note": "All numbered bundles are applied in order; a gap or missing prerequisite aborts reconstruction.",
    }

    emit("auxiliary", "Extracting nested LFS and uploads archives")
    auxiliary = extract_auxiliary_archives(source, root / "auxiliary")
    result["stages"]["auxiliary"] = {
        kind: {"files": len(paths), "directory": str(root / "auxiliary" / kind)}
        for kind, paths in auxiliary.items()
    }

    if dry_run:
        result["stages"]["plan"] = build_migration_plan(
            mapping_report, root / "bare", root / "auxiliary", user_mapping
        )
        result["stages"]["destination"] = {
            "applied": False,
            "reason": "Dry-run is the default. Pass --apply only after reviewing the local plan.",
        }
    else:
        if forgejo is None:
            raise ValueError("Forgejo client is required when dry_run=False")
        emit("preflight", "Checking destination naming and Git LFS integrity before destination writes")
        result["stages"]["destination_name_preflight"] = validate_destination_names(mapping_report, user_mapping)
        result["stages"]["lfs_preflight"] = validate_lfs_preflight(
            mapping_report, root / "bare", root / "auxiliary" / "lfs"
        )
        emit("forgejo", "Checking Forgejo version and administrator authentication")
        version, user = forgejo.check()
        result["stages"]["forgejo_check"] = {
            "version": version,
            "authenticated_user": user.get("login") if isinstance(user, dict) else None,
            "reachable": True,
        }
        emit("users", "Creating/reusing mapped Forgejo user accounts")
        result["stages"]["users"] = provision_users(
            user_mapping, forgejo, root / "user-credentials.json",
            progress=lambda stage, message: emit(stage, message),
            required_user_ids=_required_user_ids(mapping_report),
        )
        (root / "user-mapping.json").write_text(
            json.dumps(user_mapping, indent=2) + "\n", encoding="utf-8"
        )
        result["destination_writes_performed"] = bool(result["stages"]["users"]["users_created"])

        emit("destination", "Creating/reusing Forgejo organizations and user-owned project repositories")
        destination = migrate_repositories(
            mapping_report, root / "bare", forgejo,
            progress=lambda stage, message: emit(stage, message),
            user_mapping=user_mapping,
        )
        project_destinations = destination.pop("project_destinations", {})
        result["stages"]["destination"] = destination
        result["destination_writes_performed"] = result["destination_writes_performed"] or bool(
            destination["organizations_created"] or destination["repositories_created"]
            or destination["repositories_pushed"]
        )

        emit("snippets", "Creating standalone snippet repositories")
        result["stages"]["snippets"] = migrate_snippets(
            mapping_report, root / "bare", forgejo,
            progress=lambda stage, message: emit(stage, message),
            user_mapping=user_mapping,
        )
        emit("wikis", "Importing available wiki repositories")
        result["stages"]["wikis"] = migrate_wikis(
            project_destinations, root / "bare", forgejo,
            progress=lambda stage, message: emit(stage, message),
        )
        emit("lfs", "Verifying and uploading Git LFS objects")
        result["stages"]["lfs"] = migrate_lfs(
            project_destinations, mapping_report, root / "bare",
            root / "auxiliary" / "lfs", forgejo,
            progress=lambda stage, message: emit(stage, message),
        )
        emit("merge_requests", "Converting merge requests to Forgejo pull requests")
        result["stages"]["merge_requests"] = migrate_merge_requests(
            mapping_report, project_destinations, forgejo,
            progress=lambda stage, message: emit(stage, message),
        )
        result["destination_writes_performed"] = result["destination_writes_performed"] or bool(
            result["stages"]["snippets"]["repositories_created"]
            or result["stages"]["snippets"]["repositories_pushed"]
            or result["stages"]["merge_requests"]["created"]
            or result["stages"]["wikis"]["pushed"]
            or result["stages"]["lfs"]["pushed"]
        )

    report_path = root / "migration-report.json"
    result["report_path"] = str(report_path)
    result["migration_complete"] = False
    result["limitations"].append(
        "GitLab group membership/team permissions, MR discussions, and upload attachment associations are not fully migrated."
    )
    report_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    emit("complete", "Pipeline finished; review migration-report.json and all skipped/warning entries")
    return result



def push_existing_pipeline(
    work_dir: str | Path,
    forgejo: ForgejoClient,
    progress: Progress | None = None,
) -> dict:
    """Push previously reconstructed artifacts; never reads or rebuilds the source TAR."""
    root = Path(work_dir).expanduser().resolve()
    mapping_path = root / "database-mapping.json"
    users_path = root / "user-mapping.json"
    bare_root = root / "bare"
    auxiliary_root = root / "auxiliary"
    for required in (mapping_path, users_path, bare_root, auxiliary_root):
        if not required.exists():
            raise FileNotFoundError(
                f"Push-only input is missing: {required}. Run the local dry-run first."
            )
    if not mapping_path.is_file() or not users_path.is_file():
        raise ValueError("database-mapping.json and user-mapping.json must be files")
    mapping_report = json.loads(mapping_path.read_text(encoding="utf-8"))
    user_mapping = json.loads(users_path.read_text(encoding="utf-8"))
    if not isinstance(mapping_report, dict) or not isinstance(user_mapping, list):
        raise ValueError("Migration mapping files have invalid JSON structure")
    if not any(p.is_dir() and (p / "HEAD").is_file() for p in bare_root.rglob("*")):
        raise ValueError(f"No reconstructed bare Git repositories found under {bare_root}")

    def emit(stage: str, message: str) -> None:
        if progress:
            progress(stage, message)

    result = {
        "work_dir": str(root),
        "mode": "push-only",
        "source_archive_read": False,
        "extraction_performed": False,
        "reconstruction_performed": False,
        "destination_writes_performed": False,
        "migration_complete": False,
        "stages": {},
        "limitations": [
            "This mode trusts the existing local database mapping and reconstructed repositories; it does not re-read or validate the original backup TAR.",
            "GitLab group membership/team permissions, MR discussions/reviews, and upload attachment associations are not fully migrated.",
            "GitLab CI/CD, artifacts, packages, runners, and registry data are out of scope.",
        ],
    }

    emit("preflight", "Checking destination naming and Git LFS integrity before destination writes")
    result["stages"]["destination_name_preflight"] = validate_destination_names(mapping_report, user_mapping)
    result["stages"]["lfs_preflight"] = validate_lfs_preflight(
        mapping_report, bare_root, auxiliary_root / "lfs"
    )
    emit("forgejo", "Checking Forgejo version and administrator authentication")
    version, user = forgejo.check()
    result["stages"]["forgejo_check"] = {
        "version": version,
        "authenticated_user": user.get("login") if isinstance(user, dict) else None,
        "reachable": True,
    }

    emit("users", "Reusing existing mapped Forgejo users or creating enabled missing users")
    result["stages"]["users"] = provision_users(
        user_mapping, forgejo, root / "user-credentials.json",
        progress=lambda stage, message: emit(stage, message),
        required_user_ids=_required_user_ids(mapping_report),
    )
    users_path.write_text(json.dumps(user_mapping, indent=2) + "\\n", encoding="utf-8")
    result["destination_writes_performed"] = bool(result["stages"]["users"]["users_created"])

    emit("destination", "Creating/reusing Forgejo organizations and user-owned project repositories")
    destination = migrate_repositories(
        mapping_report, bare_root, forgejo,
        progress=lambda stage, message: emit(stage, message),
        user_mapping=user_mapping,
    )
    project_destinations = destination.pop("project_destinations", {})
    result["stages"]["destination"] = destination
    result["destination_writes_performed"] = result["destination_writes_performed"] or bool(
        destination["organizations_created"] or destination["repositories_created"]
        or destination["repositories_pushed"]
    )

    emit("snippets", "Creating/reusing standalone snippet repositories and pushing them")
    result["stages"]["snippets"] = migrate_snippets(
        mapping_report, bare_root, forgejo,
        progress=lambda stage, message: emit(stage, message),
        user_mapping=user_mapping,
    )
    emit("wikis", "Importing available wiki repositories")
    result["stages"]["wikis"] = migrate_wikis(
        project_destinations, bare_root, forgejo,
        progress=lambda stage, message: emit(stage, message),
    )
    emit("lfs", "Verifying and uploading Git LFS objects")
    result["stages"]["lfs"] = migrate_lfs(
        project_destinations, mapping_report, bare_root,
        auxiliary_root / "lfs", forgejo,
        progress=lambda stage, message: emit(stage, message),
    )
    emit("merge_requests", "Converting merge requests to Forgejo pull requests")
    result["stages"]["merge_requests"] = migrate_merge_requests(
        mapping_report, project_destinations, forgejo,
        progress=lambda stage, message: emit(stage, message),
    )
    result["destination_writes_performed"] = result["destination_writes_performed"] or bool(
        result["stages"]["snippets"]["repositories_created"]
        or result["stages"]["snippets"]["repositories_pushed"]
        or result["stages"]["merge_requests"]["created"]
        or result["stages"]["wikis"]["pushed"]
        or result["stages"]["lfs"]["pushed"]
    )
    result["report_path"] = str(root / "push-only-report.json")
    (root / "push-only-report.json").write_text(json.dumps(result, indent=2) + "\\n", encoding="utf-8")
    emit("complete", "Push-only run finished; review push-only-report.json and all skipped/warning entries")
    return result

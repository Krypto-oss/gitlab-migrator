"""One-shot orchestration for the currently implemented offline stages.

This deliberately stops before destination writes: database-backed identity mapping
and Forgejo object creation are not implemented yet.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from .archive import extract_auxiliary_archives, extract_repository_payloads, inspect_archive
from .forgejo import ForgejoClient, migrate_repositories
from .db_mapping import map_database_to_manifests, write_database_mapping
from .gitaly import reconstruct
from .manifests import inspect_manifests, write_manifest_report

Progress = Callable[[str, str], None]


def run_pipeline(
    archive: str | Path,
    work_dir: str | Path,
    forgejo: ForgejoClient | None = None,
    progress: Progress | None = None,
) -> dict:
    """Run every currently supported stage and save a local run report."""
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
        "limitations": [
            "Forgejo user accounts, snippets, LFS objects, wikis, and merge requests are not yet migrated.",
            "Only full 001.bundle snapshots are reconstructed; incremental bundle chains are not yet applied.",
            "The supplied archive listing showed wiki refs but no wiki bundle payloads; actual wiki recovery depends on archive contents.",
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

    emit("repositories", "Extracting repository bundles and refs")
    payloads = extract_repository_payloads(source, root / "payload")
    result["stages"]["repositories"] = {
        "payload_files_extracted": len(payloads),
        "payload_directory": str(root / "payload"),
    }

    emit("reconstruct", "Reconstructing supported full Git bundle snapshots")
    bare_repositories = reconstruct(root / "payload", root / "bare")
    result["stages"]["reconstruct"] = {
        "bare_repositories_created": len(bare_repositories),
        "repositories": [str(path) for path in bare_repositories],
        "note": "Incremental bundle chains are not yet reconstructed.",
    }

    emit("auxiliary", "Extracting nested LFS and uploads archives")
    auxiliary = extract_auxiliary_archives(source, root / "auxiliary")
    result["stages"]["auxiliary"] = {
        kind: {"files": len(paths), "directory": str(root / "auxiliary" / kind)}
        for kind, paths in auxiliary.items()
    }

    if forgejo is not None:
        emit("forgejo", "Checking Forgejo version and authentication")
        version, user = forgejo.check()
        result["stages"]["forgejo_check"] = {
            "version": version,
            "authenticated_user": user.get("login") if isinstance(user, dict) else None,
            "reachable": True,
        }
        emit("destination", "Creating/reusing Forgejo organizations and repositories, then pushing Git refs")
        destination = migrate_repositories(
            mapping_report, root / "bare", forgejo,
            progress=lambda stage, message: emit(stage, message),
        )
        result["stages"]["destination"] = destination
        result["destination_writes_performed"] = bool(
            destination["organizations_created"] or destination["repositories_created"] or destination["repositories_pushed"]
        )
    else:
        result["stages"]["forgejo"] = {"checked": False}

    report_path = root / "migration-report.json"
    report_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    result["report_path"] = str(report_path)
    result["migration_complete"] = False\n    result["limitations"] = [\n        "Forgejo user accounts, snippets, LFS objects, wikis, and merge requests are not yet migrated.",\n        "Only full 001.bundle snapshots are reconstructed; incremental bundle chains are not yet applied.",\n        "The supplied archive listing showed wiki refs but no wiki bundle payloads; actual wiki recovery depends on archive contents.",\n    ]\n    emit("complete", "Repository import stages completed; remaining migration categories are listed in the report")
    return result

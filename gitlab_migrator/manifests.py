"""Read and validate Gitaly repository manifests from GitLab backup TARs."""
from __future__ import annotations

import json
import tarfile
import tomllib
from pathlib import PurePosixPath
from typing import Any


def _safe_relative(value: str, field: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"Unsafe {field} in Gitaly manifest: {value!r}")
    return path.as_posix()


def _manifest_identity(member_name: str) -> tuple[str, str, str]:
    # repositories/manifests/<storage>/<repository-relative-path>/<backup-id>.toml
    prefix = "repositories/manifests/"
    if not member_name.startswith(prefix):
        raise ValueError(f"Not a repository manifest path: {member_name}")
    relative = PurePosixPath(member_name[len(prefix):])
    if len(relative.parts) < 3 or not member_name.endswith(".toml"):
        raise ValueError(f"Unexpected repository manifest path: {member_name}")
    storage = relative.parts[0]
    backup_id = relative.name[:-5]
    repository_path = PurePosixPath(*relative.parts[1:-1]).as_posix()
    if not backup_id or not repository_path:
        raise ValueError(f"Incomplete repository manifest path: {member_name}")
    return storage, repository_path, backup_id


def inspect_manifests(archive: str) -> dict[str, Any]:
    """Return a privacy-conscious inventory and file-presence check for Gitaly manifests."""
    with tarfile.open(archive, "r:*") as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}
        names = set(members)
        reports: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for name in sorted(n for n in names if n.startswith("repositories/manifests/") and n.endswith(".toml")):
            storage, repository_path, backup_id = _manifest_identity(name)
            member = members[name]
            source = tar.extractfile(member)
            if source is None:
                errors.append({"manifest": name, "error": "unable to read manifest"})
                continue
            try:
                with source:
                    data = tomllib.loads(source.read().decode("utf-8"))
                steps = data.get("steps", [])
                if not isinstance(steps, list):
                    raise ValueError("steps must be an array of tables")
                checked_steps = []
                for index, step in enumerate(steps):
                    if not isinstance(step, dict):
                        raise ValueError(f"steps[{index}] must be a table")
                    checked = {"index": index + 1}
                    for key in ("bundle_path", "ref_path", "previous_ref_path", "custom_hooks_path"):
                        value = step.get(key, "")
                        if value:
                            safe_value = _safe_relative(value, key)
                            candidate = f"repositories/{storage}/{safe_value}"
                            checked[key] = safe_value
                            checked[key + "_present"] = candidate in names
                        else:
                            checked[key] = None
                            checked[key + "_present"] = None
                    checked_steps.append(checked)
                reports.append({
                    "manifest": name,
                    "storage": storage,
                    "repository_path": repository_path,
                    "backup_id": backup_id,
                    "object_format": data.get("object_format"),
                    "head_reference": data.get("head_reference"),
                    "empty": bool(data.get("empty", False)),
                    "non_existent": bool(data.get("non_existent", False)),
                    "step_count": len(checked_steps),
                    "steps": checked_steps,
                })
            except (UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError, TypeError) as exc:
                errors.append({"manifest": name, "error": str(exc)})

    total_steps = sum(item["step_count"] for item in reports)
    bundle_refs = [
        (step.get("bundle_path_present"), step.get("ref_path_present"))
        for item in reports for step in item["steps"]
        if step.get("bundle_path") or step.get("ref_path")
    ]
    return {
        "manifest_count": len(reports),
        "invalid_manifest_count": len(errors),
        "step_count": total_steps,
        "bundle_paths_present": sum(1 for bundle, _ in bundle_refs if bundle),
        "bundle_paths_missing": sum(1 for bundle, _ in bundle_refs if bundle is False),
        "ref_paths_present": sum(1 for _, ref in bundle_refs if ref),
        "ref_paths_missing": sum(1 for _, ref in bundle_refs if ref is False),
        "manifests": reports,
        "errors": errors,
        "note": "Repository paths are storage-relative. Project IDs and namespace/name mappings require GitLab database metadata.",
    }


def write_manifest_report(report: dict[str, Any], output: str) -> None:
    from pathlib import Path
    target = Path(output).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

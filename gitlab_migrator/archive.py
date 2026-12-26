"""Safe, read-only inspection and extraction helpers for GitLab backup TARs."""
from __future__ import annotations

import tarfile
from collections import Counter
from pathlib import Path, PurePosixPath


RELEVANT_SUFFIXES = (".bundle", ".refs", ".sql.gz", ".tar.gz", ".toml")


def _safe_member_name(name: str) -> bool:
    path = PurePosixPath(name)
    return not path.is_absolute() and all(part not in {"..", ""} for part in path.parts)


def _category(name: str) -> str:
    lowered = name.lower()
    if lowered.startswith("repositories/default/@snippets/") or "/@snippets/" in lowered:
        return "snippets"
    if lowered.startswith("repositories/manifests/"):
        return "repository_manifests"
    if lowered.startswith("repositories/"):
        return "repositories"
    if lowered.startswith("db/"):
        return "database"
    if "lfs" in Path(name).name.lower():
        return "lfs"
    if "upload" in Path(name).name.lower():
        return "uploads"
    return "other"


def inspect_archive(archive: str | Path) -> dict:
    counts: Counter[str] = Counter()
    samples: dict[str, list[str]] = {}
    total = 0
    with tarfile.open(archive, "r:*") as tar:
        for member in tar:
            if not _safe_member_name(member.name):
                raise ValueError(f"Unsafe path in archive: {member.name!r}")
            total += 1
            kind = _category(member.name)
            counts[kind] += 1
            if member.name.endswith(RELEVANT_SUFFIXES) or member.name in {"backup_information.yml"}:
                samples.setdefault(kind, [])
                if len(samples[kind]) < 30:
                    samples[kind].append(member.name)
    return {"members": total, "counts": dict(counts), "samples": samples}


def extract_repository_payloads(archive: str | Path, output: str | Path) -> list[Path]:
    """Extract .bundle and .refs payloads from project, wiki, and snippet repositories."""
    destination = Path(output).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    with tarfile.open(archive, "r:*") as tar:
        for member in tar:
            if not _safe_member_name(member.name):
                raise ValueError(f"Unsafe path in archive: {member.name!r}")
            if not member.isfile() or not member.name.startswith("repositories/"):
                continue
            if not member.name.endswith((".bundle", ".refs")):
                continue
            relative = PurePosixPath(member.name)
            target = (destination / Path(*relative.parts[1:])).resolve()
            if destination not in target.parents:
                raise ValueError(f"Archive member escapes output directory: {member.name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                continue
            with source, target.open("wb") as out:
                while chunk := source.read(1024 * 1024):
                    out.write(chunk)
            extracted.append(target)
    return extracted

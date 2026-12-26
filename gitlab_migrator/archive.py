"""Safe, read-only inspection and extraction helpers for GitLab backup TARs."""
from __future__ import annotations

import tarfile
from collections import Counter
from pathlib import Path, PurePosixPath


RELEVANT_SUFFIXES = (".bundle", ".refs", ".sql.gz", ".tar.gz")


def _safe_member_name(name: str) -> bool:
    path = PurePosixPath(name)
    return not path.is_absolute() and all(part not in {"..", ""} for part in path.parts)


def inspect_archive(archive: str | Path) -> dict:
    counts: Counter[str] = Counter()
    samples: dict[str, list[str]] = {}
    total = 0
    with tarfile.open(archive, "r:*") as tar:
        for member in tar:
            if not _safe_member_name(member.name):
                raise ValueError(f"Unsafe path in archive: {member.name!r}")
            total += 1
            name = member.name
            if name.startswith("repositories/"):
                kind = "repositories"
            elif name.startswith("db/"):
                kind = "database"
            elif "lfs" in name.lower():
                kind = "lfs"
            elif "snippet" in name.lower():
                kind = "snippets"
            elif "upload" in name.lower():
                kind = "uploads"
            else:
                kind = "other"
            counts[kind] += 1
            if name.endswith(RELEVANT_SUFFIXES) or name in {"backup_information.yml"}:
                samples.setdefault(kind, [])
                if len(samples[kind]) < 30:
                    samples[kind].append(name)
    return {"members": total, "counts": dict(counts), "samples": samples}


def extract_repository_payloads(archive: str | Path, output: str | Path) -> list[Path]:
    """Extract only .bundle and .refs files under repositories/, never arbitrary TAR paths."""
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

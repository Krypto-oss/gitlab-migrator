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
    if "lfs" in Path(name).name.lower():
        return "lfs"
    if "upload" in Path(name).name.lower():
        return "uploads"
    if lowered.startswith("db/"):
        return "database"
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

def extract_auxiliary_archives(archive: str | Path, output: str | Path) -> dict[str, list[Path]]:
    """Safely unpack nested LFS and uploads TAR.GZ members into separate directories."""
    destination = Path(output).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    extracted: dict[str, list[Path]] = {"lfs": [], "uploads": []}
    with tarfile.open(archive, "r:*") as outer:
        for member in outer:
            if not _safe_member_name(member.name):
                raise ValueError(f"Unsafe path in archive: {member.name!r}")
            kind = _category(member.name)
            if kind not in extracted or not member.isfile() or not member.name.lower().endswith(".tar.gz"):
                continue
            source = outer.extractfile(member)
            if source is None:
                raise ValueError(f"Unable to read auxiliary archive: {member.name!r}")
            root = (destination / kind).resolve()
            root.mkdir(parents=True, exist_ok=True)
            with source, tarfile.open(fileobj=source, mode="r:gz") as nested:
                for item in nested:
                    if not _safe_member_name(item.name):
                        raise ValueError(f"Unsafe path in nested archive: {item.name!r}")
                    if item.isdir():
                        continue
                    if not item.isfile():
                        raise ValueError(f"Refusing non-regular nested archive member: {item.name!r}")
                    target = (root / Path(*PurePosixPath(item.name).parts)).resolve()
                    if root != target and root not in target.parents:
                        raise ValueError(f"Nested archive member escapes output directory: {item.name!r}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    payload = nested.extractfile(item)
                    if payload is None:
                        raise ValueError(f"Unable to read nested archive member: {item.name!r}")
                    with payload, target.open("wb") as out:
                        while chunk := payload.read(1024 * 1024):
                            out.write(chunk)
                    extracted[kind].append(target)
    return extracted

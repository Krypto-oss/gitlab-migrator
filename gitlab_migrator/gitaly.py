"""Reconstruct ordered Gitaly full and incremental bundle chains."""
from __future__ import annotations

import re
import subprocess
from collections import defaultdict
from pathlib import Path

BUNDLE_RE = re.compile(r"^(?P<repo>.+?\.git|.+?\.wiki\.git)/(?P<backup>[^/]+)/(?P<seq>\d{3})\.bundle$")


def _git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def _check_refs(refs_file: Path, target: Path) -> None:
    if not refs_file.is_file():
        return
    expected = set()
    for line in refs_file.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split()
        if len(fields) >= 2 and re.fullmatch(r"[0-9a-fA-F]{40,64}", fields[0]):
            # Gitaly refs snapshots can include the special pseudo-ref HEAD.
            # HEAD is not returned by git show-ref, so validate its object
            # separately rather than treating it as an ordinary named ref.
            if fields[1] == "HEAD":
                try:
                    _git("cat-file", "-e", f"{fields[0]}^{{object}}", cwd=target)
                except RuntimeError as exc:
                    raise RuntimeError(
                        f"HEAD object {fields[0]} from {refs_file} is missing "
                        "after bundle reconstruction"
                    ) from exc
            else:
                expected.add((fields[0].lower(), fields[1]))
    actual_text = _git("show-ref", cwd=target)
    actual = {tuple(line.split(maxsplit=1)) for line in actual_text.splitlines() if " " in line}
    missing = expected - {(sha.lower(), ref) for sha, ref in actual}
    if missing:
        raise RuntimeError(f"Refs in {refs_file} missing after bundle reconstruction: {sorted(missing)[:10]}")


def reconstruct(extracted_root: str | Path, output_root: str | Path) -> list[Path]:
    """Apply every numbered bundle in order; fail closed on gaps or prerequisites."""
    source_root = Path(extracted_root).resolve()
    output = Path(output_root).resolve()
    output.mkdir(parents=True, exist_ok=True)
    grouped = defaultdict(list)
    for bundle in source_root.rglob("*.bundle"):
        rel = bundle.relative_to(source_root).as_posix()
        match = BUNDLE_RE.match(rel)
        if match:
            grouped[(match.group("repo"), match.group("backup"))].append(
                (int(match.group("seq")), bundle)
            )

    by_repository = defaultdict(list)
    for (repo, backup), items in grouped.items():
        by_repository[repo].append((backup, items))

    results: list[Path] = []
    for repo_rel, backups in sorted(by_repository.items()):
        if len(backups) != 1:
            raise RuntimeError(
                f"Multiple backup chains found for {repo_rel}; refusing ambiguous reconstruction"
            )
        backup_id, items = backups[0]
        items.sort(key=lambda item: item[0])
        sequences = [seq for seq, _ in items]
        if sequences != list(range(1, len(sequences) + 1)):
            raise RuntimeError(f"Bundle sequence gap for {repo_rel}/{backup_id}: {sequences}")
        target = output / Path(repo_rel)
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite existing repository: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        _git("init", "--bare", str(target))
        for sequence, bundle in items:
            # Verify after previous steps have populated prerequisite objects.
            _git("bundle", "verify", str(bundle), cwd=target)
            _git("fetch", str(bundle), "+refs/*:refs/*", cwd=target)
        latest_refs = items[-1][1].with_suffix(".refs")
        _check_refs(latest_refs, target)
        results.append(target)
    return results

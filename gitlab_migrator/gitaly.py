"""Reconstruct Gitaly pointer-layout bundle snapshots into bare Git repositories."""
from __future__ import annotations

import re
import subprocess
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


def reconstruct(extracted_root: str | Path, output_root: str | Path) -> list[Path]:
    """Clone each full snapshot bundle as a bare repo; incremental chains are rejected."""
    source_root = Path(extracted_root).resolve()
    output = Path(output_root).resolve()
    output.mkdir(parents=True, exist_ok=True)
    bundles = sorted(source_root.rglob("*.bundle"))
    results: list[Path] = []
    for bundle in bundles:
        rel = bundle.relative_to(source_root).as_posix()
        match = BUNDLE_RE.match(rel)
        if not match:
            continue
        # This first implementation intentionally accepts only a full 001 snapshot.
        # Incremental bundle chains require ordered fetches and are handled separately.
        if match.group("seq") != "001":
            continue
        refs_file = bundle.with_name("001.refs")
        repo_rel = Path(match.group("repo"))
        target = output / repo_rel
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite existing repository: {target}")
        _git("bundle", "verify", str(bundle))
        _git("clone", "--bare", str(bundle), str(target))
        if refs_file.exists():
            expected = set()
            for line in refs_file.read_text(encoding="utf-8", errors="replace").splitlines():
                fields = line.split()
                if len(fields) >= 2 and re.fullmatch(r"[0-9a-fA-F]{40,64}", fields[0]):
                    expected.add((fields[0].lower(), fields[1]))
            actual_text = _git("show-ref", cwd=target)
            actual = {tuple(line.split(maxsplit=1)) for line in actual_text.splitlines() if " " in line}
            missing = expected - {(sha.lower(), ref) for sha, ref in actual}
            if missing:
                raise RuntimeError(f"Refs in {refs_file} missing after bundle clone: {sorted(missing)[:5]}")
        results.append(target)
    return results

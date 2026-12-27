"""Command-line interface."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .archive import extract_auxiliary_archives, extract_repository_payloads, inspect_archive
from .config import load_config
from .forgejo import ForgejoClient
from .gitaly import reconstruct
from .manifests import inspect_manifests, write_manifest_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gitlab-migrator", description="Offline GitLab backup migration tools")
    parser.add_argument("--config", help="TOML configuration file")
    sub = parser.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="Inspect a GitLab backup TAR without extracting it")
    inspect.add_argument("archive")
    extract = sub.add_parser("extract-repositories", help="Extract and reconstruct Gitaly repository bundles")
    extract.add_argument("archive")
    extract.add_argument("--output", required=True, help="Working directory for extracted/reconstructed repos")
    auxiliary = sub.add_parser("extract-auxiliary", help="Safely extract nested LFS and uploads archives")
    auxiliary.add_argument("archive")
    auxiliary.add_argument("--output", required=True, help="Working directory for extracted LFS/uploads files")
    manifests = sub.add_parser("inspect-manifests", help="Validate Gitaly manifests and check referenced files")\n    manifests.add_argument("archive")\n    manifests.add_argument("--output", help="Optional JSON report path")\n    check = sub.add_parser("forgejo-check", help="Check Forgejo 15.0+ API connectivity and authentication")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "inspect":
            print(json.dumps(inspect_archive(args.archive), indent=2))
        elif args.command == "extract-repositories":
            root = Path(args.output).expanduser().resolve()
            payload = root / "payload"
            files = extract_repository_payloads(args.archive, payload)
            repos = reconstruct(payload, root / "bare")
            print(json.dumps({
                "payload_files_extracted": len(files),
                "bare_repositories_created": len(repos),
                "repositories": [str(p) for p in repos],
                "note": "Only full 001 bundle snapshots are reconstructed in this initial version; incremental chains are skipped.",
            }, indent=2))
        elif args.command == "extract-auxiliary":
            extracted = extract_auxiliary_archives(args.archive, args.output)
            print(json.dumps({kind: {"files": len(paths), "paths": [str(p) for p in paths]} for kind, paths in extracted.items()}, indent=2))
        elif args.command == "inspect-manifests":\n            report = inspect_manifests(args.archive)\n            if args.output:\n                write_manifest_report(report, args.output)\n                report["report_written"] = str(Path(args.output).expanduser())\n            print(json.dumps(report, indent=2))\n        elif args.command == "forgejo-check":
            config = load_config(args.config)
            version, user = ForgejoClient(config.forgejo).check()
            print(json.dumps({"forgejo_version": version, "authenticated_user": user}, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

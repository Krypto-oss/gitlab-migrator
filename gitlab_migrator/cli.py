"""Command-line interface."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .archive import extract_auxiliary_archives, extract_repository_payloads, inspect_archive
from .config import load_config
from .db_mapping import map_database_to_manifests, write_database_mapping
from .forgejo import ForgejoClient
from .gitaly import reconstruct
from .manifests import inspect_manifests, write_manifest_report
from .pipeline import push_existing_pipeline, run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gitlab-migrator", description="Offline GitLab backup migration tools")
    parser.add_argument("--config", help="TOML configuration file")
    sub = parser.add_subparsers(dest="command", required=True)

    inspect = sub.add_parser("inspect", help="Inspect a GitLab backup TAR without extracting it")
    inspect.add_argument("archive")

    extract = sub.add_parser("extract-repositories", help="Extract and reconstruct Gitaly repository bundles")
    extract.add_argument("archive")
    extract.add_argument("--output", required=True)

    auxiliary = sub.add_parser("extract-auxiliary", help="Safely extract nested LFS and uploads archives")
    auxiliary.add_argument("archive")
    auxiliary.add_argument("--output", required=True)

    manifests = sub.add_parser("inspect-manifests", help="Validate Gitaly manifests and referenced files")
    manifests.add_argument("archive")
    manifests.add_argument("--output")

    dbmap = sub.add_parser("map-database", help="Map GitLab database entities to Gitaly repository manifests")
    dbmap.add_argument("archive")
    dbmap.add_argument("--output", required=True, help="Output JSON mapping report")

    sub.add_parser("forgejo-check", help="Check Forgejo 15.0+ API connectivity and authentication")

    pipeline = sub.add_parser("run", help="Run offline extraction, database mapping, and Forgejo repository import stages")
    pipeline.add_argument("archive")
    pipeline.add_argument("--output", required=True, help="Working directory")
    pipeline.add_argument("--apply", action="store_true",
                          help="Perform Forgejo writes; without this flag run local-only dry-run")
    push = sub.add_parser("push-existing", help="Push existing artifacts without re-extracting or rebuilding")
    push.add_argument("--work-dir", required=True, help="Existing migration working directory")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "inspect":
            output = inspect_archive(args.archive)
        elif args.command == "extract-repositories":
            root = Path(args.output).expanduser().resolve()
            files = extract_repository_payloads(args.archive, root / "payload")
            repos = reconstruct(root / "payload", root / "bare")
            output = {
                "payload_files_extracted": len(files),
                "bare_repositories_created": len(repos),
                "repositories": [str(path) for path in repos],
                "note": "Numbered Gitaly bundle chains are reconstructed in sequence.",
            }
        elif args.command == "extract-auxiliary":
            extracted = extract_auxiliary_archives(args.archive, args.output)
            output = {kind: {"files": len(paths), "paths": [str(path) for path in paths]}
                      for kind, paths in extracted.items()}
        elif args.command == "inspect-manifests":
            output = inspect_manifests(args.archive)
            if args.output:
                write_manifest_report(output, args.output)
                output["report_written"] = str(Path(args.output).expanduser())
        elif args.command == "map-database":
            manifest_report = inspect_manifests(args.archive)
            output = map_database_to_manifests(args.archive, manifest_report)
            write_database_mapping(output, args.output)
            output["report_written"] = str(Path(args.output).expanduser())
        elif args.command == "forgejo-check":
            config = load_config(args.config)
            version, user = ForgejoClient(config.forgejo).check()
            output = {"forgejo_version": version, "authenticated_user": user}
        elif args.command == "push-existing":
            config = load_config(args.config)
            output = push_existing_pipeline(args.work_dir, ForgejoClient(config.forgejo))
        elif args.command == "run":
            client = None
            if args.apply:
                config = load_config(args.config)
                client = ForgejoClient(config.forgejo)
            output = run_pipeline(args.archive, args.output, client, dry_run=not args.apply)
        else:
            raise ValueError(f"Unsupported command: {args.command}")
        print(json.dumps(output, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

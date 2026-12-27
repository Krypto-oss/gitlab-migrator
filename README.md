# GitLab → Forgejo migrator

Offline-first migration tooling for GitLab backup archives. The destination is configurable; no GitLab container or running GitLab instance is required.

> **Status: early implementation.** The current CLI safely inspects GitLab backup archives, validates Gitaly repository manifests and their referenced payloads, extracts Gitaly bundle/ref payloads (including snippet paths when present), reconstructs available full bundle snapshots, and checks a Forgejo 15.0+ API endpoint. Database-backed project/user/group/MR conversion, LFS object transfer, uploads, and end-to-end snippet conversion are not yet implemented. Do not treat this release as a complete migration tool.

## Archive layout confirmed from the supplied GitLab 19.4.0 listing

The supplied listing contains:

- `db/database.sql.gz`
- Hashed project repository paths under `repositories/default/@hashed/`
- Separate wiki repository paths ending in `.wiki.git`
- Snippet repositories under `repositories/default/@snippets/`
- Repository manifests under `repositories/manifests/`
- Top-level `uploads.tar.gz` and `lfs.tar.gz`

The listing shows 70 project `001.bundle` files and 7 snippet `001.bundle` files. It shows 74 project `001.refs` files, 74 wiki `001.refs` files, and 7 snippet `001.refs` files. **No wiki `001.bundle` files appear in the supplied listing**, so wiki contents cannot currently be reconstructed from the listed payloads. This is a listing-level observation, not a verification of the archive's actual bytes.

Gitaly pointer-layout bundles are reconstructed with Git's bundle support. The adjacent `.refs` file is validated as a consistency check. A project ID/path mapping is needed to associate hashed repositories with GitLab projects; that mapping must be derived from the database dump and/or manifests.

## Requirements

- Python 3.11+
- Git 2.30+
- Forgejo 15.0+ for destination API operations (not required for offline inspection/extraction)

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e .

# Inspect archive structure without extracting it
gitlab-migrator inspect /path/to/*_gitlab_backup.tar

# Extract repository, wiki, and snippet bundle/ref payloads
gitlab-migrator extract-repositories /path/to/backup.tar --output ./work/repositories

# Validate manifests and write a local JSON report\ngitlab-migrator inspect-manifests /path/to/backup.tar --output ./work/manifest-report.json\n\n# Unpack nested LFS and uploads archives locally (does not upload them)\ngitlab-migrator extract-auxiliary /path/to/backup.tar --output ./work/auxiliary\n\n# Check the configured Forgejo server
export FORGEJO_URL=https://forgejo.example.com
export FORGEJO_TOKEN='...'
gitlab-migrator forgejo-check
```

The Forgejo URL is never hardcoded. Configure it with environment variables or a TOML file:

```toml
[forgejo]
url = "https://forgejo.example.com"
token_env = "FORGEJO_TOKEN"
api_base = "/api/v1"
```

Then run `gitlab-migrator --config migrator.toml forgejo-check`.

## Safety

- Never commit or upload a GitLab backup, `gitlab-secrets.json`, `gitlab.rb`, database dump, or Forgejo token.
- Extraction rejects path traversal and writes only beneath the selected output directory.
- The Forgejo token is read from an environment variable; it is never written to logs.
- Use a disposable output directory and retain the original backup unchanged.
- This tool does not alter GitLab or Forgejo during inspection/extraction.

## Current commands

| Command | Purpose |
|---|---|
| `inspect` | List backup metadata and relevant archive components |
| `extract-repositories` | Extract repository, wiki, and snippet Gitaly bundle/ref payloads and reconstruct available full snapshots |\n| `extract-auxiliary` | Safely unpack nested LFS and uploads TAR.GZ members into separate local directories |\n| `inspect-manifests` | Validate Gitaly TOML manifests and report whether each referenced bundle/ref is present |
| `forgejo-check` | Verify server identity/version and token authentication |

## Roadmap

1. Read-only database import and GitLab project/group/user/snippet/MR mapping.
2. Reconcile the new manifest inventory with GitLab database records to map hashed paths to project/snippet IDs.
3. Forgejo organization, team, user, and repository creation with an explicit mapping file.
4. Git LFS object extraction and transfer; handle `lfs.tar.gz`.
5. Upload migration where a compatible destination representation exists.
6. Snippets as standalone snippet repositories.
7. Merge requests as Forgejo pull requests, preserving descriptions, state, labels, and comments where the APIs permit.
8. Dry-run plan, resumable checkpoints, idempotency, and post-migration validation.

See [docs/FORMAT.md](docs/FORMAT.md) for the archive format notes.

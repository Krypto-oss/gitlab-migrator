# GitLab → Forgejo migrator

Offline-first migration tooling for GitLab backup archives. The destination is configurable; no GitLab container or running GitLab instance is required.

> **Status: early implementation.** The current CLI safely inspects GitLab backup archives, reconstructs Gitaly bundle snapshots (including wiki bundles), and checks a Forgejo 15.0+ API endpoint. Database-backed project/user/group/MR conversion, LFS object transfer, and snippet conversion are planned next and are not yet implemented. Do not treat this release as a complete migration tool.

## Supported input discovered so far

The initial target is GitLab **19.4.0** backup archives containing entries such as:

```
db/database.sql.gz
repositories/default/@hashed/.../<project>.git/<backup-id>/001.refs
repositories/default/@hashed/.../<project>.git/<backup-id>/001.bundle
repositories/default/@hashed/.../<project>.wiki.git/<backup-id>/001.bundle
```

Gitaly pointer-layout `.bundle` files are reconstructed with Git's bundle support. The adjacent `.refs` file is validated and used as a consistency check. A project ID/path mapping is needed to associate hashed repositories with GitLab projects; that comes from the database phase.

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

# Extract repository and wiki bundles into a working directory
gitlab-migrator extract-repositories /path/to/backup.tar --output ./work/repositories

# Check the configured Forgejo server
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

Then run `gitlab-migrator forgejo-check --config migrator.toml`.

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
| `extract-repositories` | Rebuild Gitaly repository and wiki bundles as bare Git repositories |
| `forgejo-check` | Verify server identity/version and token authentication |

## Roadmap

1. Read-only PostgreSQL dump import and GitLab project/group/user mapping.
2. Forgejo organization, team, user, and repository creation with an explicit mapping file.
3. Git LFS object extraction and transfer.
4. Snippets as standalone snippet repositories.
5. Merge requests as Forgejo pull requests, preserving descriptions, state, labels, and comments where the APIs permit.
6. Dry-run plan, resumable checkpoints, idempotency, and post-migration validation.

See [docs/FORMAT.md](docs/FORMAT.md) for the archive format notes.

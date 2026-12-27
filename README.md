# GitLab → Forgejo migrator

Offline-first migration tooling for GitLab backup archives. No running GitLab instance, Omnibus restore, or Docker restore is required. The backup, database dump, and secrets remain on the operator's machine.

> **Status: early implementation — not yet a complete migration.** The desktop app and one-shot CLI run archive inspection, manifest validation, local database identity mapping, repository payload extraction, supported full-bundle reconstruction, LFS/uploads archive extraction, Forgejo organization/repository creation or reuse, and Git branch/tag pushes. User accounts, snippets, LFS object transfer, wikis, merge requests, and incremental bundle chains remain out of scope for this implementation. The app clearly reports this and does not claim that migration is complete.

## Desktop app

Python 3.11+ and Git 2.30+ are required. Install the desktop and CLI dependencies:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate
uv pip install -r requirements.txt
gitlab-migrator-gui
```

In the app, select the GitLab backup TAR, choose a working directory, enter the Forgejo URL and an API token, then run the pipeline. The app asks for confirmation before it creates/reuses destination organizations and repositories and pushes branches/tags. The token is read into process memory and an ephemeral askpass helper environment only; it is not written to reports or Git remote URLs. The original backup is not modified.

## One-shot CLI

```bash
pip install -e .
export FORGEJO_URL=https://forgejo.example.com
export FORGEJO_TOKEN='your-token'
gitlab-migrator --config migrator.toml run /path/to/gitlab-backup.tar --output ./migration-work
```

The command runs all currently supported stages in order and writes:
- `manifest-report.json`\n- `database-mapping.json` (selected GitLab identities and manifest matches)
- `migration-report.json`
- extracted repository payloads under `payload/`
- reconstructed bare repositories under `bare/`
- nested LFS and uploads files under `auxiliary/`

The global `--config` option goes before the subcommand. Forgejo URL can be set with `FORGEJO_URL` or `[forgejo].url` in TOML. Token environment variable defaults to `FORGEJO_TOKEN`.

## Current pipeline stages and limits

1. Inspect the backup TAR and inventory its contents.
2. Parse Gitaly manifests and validate referenced payload paths.
3. Parse selected PostgreSQL COPY sections from `db/database.sql.gz` and map projects, namespaces, users, snippets, and merge requests to hashed repository paths.\n4. Extract repository `.bundle` and `.refs` payloads.
5. Reconstruct full `001.bundle` snapshots as bare Git repositories.
6. Extract nested `lfs.tar.gz` and `uploads.tar.gz` archives.
7. Check Forgejo 15.0+ API version and authentication.\n8. Create or reuse Forgejo organizations and repositories, then push Git branches and tags.

Not yet implemented:
- Forgejo organizations, users, repositories, LFS objects, snippets, and pull requests are not created or pushed.
- Applying incremental Gitaly bundle chains.
- Creating Forgejo users, organizations, teams, and repositories, then pushing Git refs.
- Transferring LFS objects and mapping uploads.
- Creating standalone snippet repositories and converting merge requests to Forgejo pull requests.

The supplied GitLab 19.4.0 archive listing showed 70 project `001.bundle` files and 7 snippet `001.bundle` files; it showed 74 project refs, 74 wiki refs, and 7 snippet refs, but no wiki bundle files. This is based on the listing only, not inspection of the archive bytes. Wiki recovery therefore cannot be assumed.

## Requirements

- Python 3.11+
- Git 2.30+
- Forgejo 15.0+ with a token permitted to create organizations/repositories and write repository contents
- CustomTkinter only for the desktop UI

## Safety

- Never commit or upload the backup, `gitlab-secrets.json`, `gitlab.rb`, database dump, or Forgejo token.
- The program does not need GitLab secrets for the current offline extraction stages.
- Extraction validates archive paths and writes under the selected working directory.
- Use a fresh working directory. Existing reconstructed repositories are not overwritten.
- The desktop app asks for confirmation before destination writes. CLI runs create/reuse organizations and repositories and push branches/tags when configured with a valid token.

See [docs/FORMAT.md](docs/FORMAT.md) and [docs/MIGRATION_SCOPE.md](docs/MIGRATION_SCOPE.md) for format notes and scope.

# GitLab → Forgejo migrator

Offline-first tooling for migrating a GitLab backup TAR into Forgejo 15+. It does not require a running GitLab instance, an Omnibus restore, or Docker restore. The backup, SQL dump, and any GitLab secrets remain on the operator's machine; do not upload them.

> **Status: implementation in progress; validate against a disposable Forgejo before production.** The pipeline supports ordered Gitaly bundle reconstruction, project repositories, standalone snippet repositories, available wiki repositories, Git LFS object transfer, and merge-request-to-pull-request conversion. Apply mode can create mapped Forgejo user accounts and place user-owned repositories under those accounts. Group/team membership, MR discussions/reviews, uploads-to-record associations, CI/CD, artifacts, package/container registries, and runners are not fully migrated.

## Safety: dry-run is the default

Both the GUI and CLI default to local-only dry-run. The dry-run:
- Reads the backup and SQL dump locally.
- Validates manifests, extracts payloads, reconstructs Git repositories, and extracts LFS/uploads archives.
- Writes local JSON reports and a destination naming plan.
- Makes **no Forgejo API calls** and performs **no destination writes**.

Do not use the apply mode against your only production Forgejo until the local plan, repository refs, snippet counts, LFS integrity, and destination mapping have been reviewed and you have a verified Forgejo backup. Apply mode is not transactional and has no automatic rollback. It does not force-push or delete remote-only refs, but API object creation and successful pushes are permanent destination changes unless manually reversed.

## Desktop app

Requirements: Python 3.11+, Git 2.30+, and Git LFS for LFS transfer.

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux:
source .venv/bin/activate
uv pip install -r requirements.txt
gitlab-migrator-gui
```

Select the local GitLab backup TAR and a working directory. Choose **Full pipeline** for the ordinary dry-run/apply flow, or **Push existing artifacts only** to reuse the completed dry-run outputs without rebuilding. Dry-run is checked by default for the full pipeline; push-only always performs a real apply after confirmation. Review `migration-report.json`, `manifest-report.json`, `database-mapping.json`, and `user-mapping.json`. Uncheck dry-run only for an explicitly confirmed apply run. The token is held in memory and passed to temporary Git askpass environments; it is not written to reports or remote URLs.

## CLI

Local-only dry-run (no Forgejo URL or token required):

```bash
gitlab-migrator run /path/to/gitlab-backup.tar --output ./migration-work
```

Apply mode requires an explicit `--apply` and Forgejo configuration:

```bash
export FORGEJO_URL=http://127.0.0.1:3000
export FORGEJO_TOKEN='your-token'
gitlab-migrator --config migrator.toml run /path/to/gitlab-backup.tar --output ./migration-work --apply
```

If you already completed the local dry-run and have reviewed the mappings, push the existing reconstructed artifacts without re-reading the TAR or rebuilding repositories:

```bash
gitlab-migrator --config migrator.toml push-existing --work-dir ./migration-work
```

This push-only command requires `database-mapping.json`, `user-mapping.json`, `bare/`, and `auxiliary/` from the completed dry-run. It still performs destination-name and LFS integrity preflights, then provisions only users enabled in `user-mapping.json`, creates/reuses destination repositories, pushes Git/LFS, snippets, available wikis, and merge-request pull requests. It writes `push-only-report.json`. It does not inspect the source archive, extract payloads, or reconstruct bundle chains. It is not a dry-run: it writes to Forgejo and is not transactional.

Never put a token in the config file or commit it. Use an administrator token with write access to admin, repository, organization, and issue/pull-request operations, and unrestricted access to all repositories (not a public-only or repository-restricted token). Forgejo 15 has scoped tokens; a token that can only read admin endpoints will not be able to create users. The app uses the configured direct Forgejo origin for Git and LFS pushes, even if the API returns a public clone URL. If Anubis blocks the public domain, set `FORGEJO_URL` to the direct local Forgejo URL (for example `http://127.0.0.1:3000`) only when the migrator runs on the Forgejo host. If it runs elsewhere, use a private network URL or SSH tunnel instead.

## Implemented stages

1. Inspect the backup TAR and parse Gitaly manifests.
2. Parse selected PostgreSQL COPY tables for namespaces, users, projects, snippets, and merge requests; create or refresh an editable local user mapping without overwriting operator changes.
3. Extract repository bundle/ref payloads and apply numbered Gitaly bundles in sequence. Missing sequence numbers, missing prerequisites, and ambiguous multiple chains fail closed.
4. Extract nested LFS and uploads archives.
5. In apply mode, create/reuse mapped Forgejo users, create/reuse Forgejo organizations, create user-owned/group-owned project repositories under their mapped owners, then push branches and tags.
6. Publish recoverable snippets as standalone repositories and record GitLab provenance in `GITLAB_MIGRATION.md`.
7. Push wiki repositories when a wiki bundle exists.
8. Find Git LFS pointers in project refs, hash-verify matching backup objects, stage them in each bare repository's LFS cache, and upload with Git LFS.
9. Convert merge requests to Forgejo pull requests. Existing imported requests are detected to support resume. GitLab merged requests are created as closed PRs with their original state/timestamps recorded; they are **not** automatically merged on Forgejo.

## Important fidelity limits

- User accounts are created for mapped active non-bot users by default when an email is present; edit `user-mapping.json` before apply to change `forgejo_username` or set `create_user` to false. Password hashes and sessions are not portable. Newly created accounts receive random initial passwords saved in the local `user-credentials.json` file (owner-only permissions where supported) and are marked to change password at first login. Distribute credentials securely; this file is not included in migration reports and is ignored by Git.
- Group/subgroup hierarchy is flattened into Forgejo organization/repository naming. Review collisions before apply.
- Snippets are standalone repositories, not native Forgejo snippets.
- Wiki import is conditional on wiki bundle availability. The supplied backup listing showed wiki refs but no wiki bundle files; the archive bytes must be checked.
- LFS import depends on Git LFS being installed and the archive containing the matching SHA-256 objects. Missing or mismatched objects are reported.
- Merge-request discussions, inline comments, approvals, reviewers, milestones, iterations, and system notes are not fully represented. Original description, source state, author, assignee ID, and timestamps are included in the PR body where available.
- Uploads are extracted locally but are not attached to Forgejo issues or pull requests.
- No automated production readiness certification is claimed. Validate destination refs, LFS objects, PRs, permissions, and counts before switching users.

## Local reports and working files

- `manifest-report.json`: parsed Gitaly manifests and referenced payload presence.
- `database-mapping.json`: selected GitLab identities and source object mapping; contains personal data.
- `user-mapping.json`: editable GitLab ID → Forgejo username mapping and per-user creation choices; contains personal data.\n- `user-credentials.json`: generated initial passwords for newly created users; highly sensitive, owner-only permissions where supported. Securely distribute passwords and delete this file when no longer needed.
- `migration-report.json`: stage counts, dry-run plan or apply results, skipped items, and limitations.
- `payload/`, `bare/`, `auxiliary/`: extracted source payloads, reconstructed bare Git repositories, and nested LFS/uploads files.

Use a new working directory for each backup. Keep reports and extracted data private. Never commit the backup, `gitlab-secrets.json`, `gitlab.rb`, database dump, reports, or API token.

See [docs/FORMAT.md](docs/FORMAT.md) and [docs/MIGRATION_SCOPE.md](docs/MIGRATION_SCOPE.md).

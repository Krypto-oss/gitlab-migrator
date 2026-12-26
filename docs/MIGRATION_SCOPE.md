# Migration scope and fidelity

## In scope

- Git repositories: branches, tags, commit history, and Git objects.
- GitLab wiki repositories where present.
- Git LFS objects when present in the backup and associated with a project.
- GitLab users and groups/subgroups mapped to Forgejo users and organizations/teams.
- GitLab snippets converted to standalone repositories (the chosen project policy).
- Merge requests converted to Forgejo pull requests where source/target refs and permissions allow.

## Explicitly out of scope

- CI/CD pipelines, runners, job logs, artifacts, and package/container registries.

## Important fidelity limitations

GitLab and Forgejo have different identity, authorization, and review models. Password hashes and active sessions are not portable. User accounts must be provisioned or mapped, and users will need to establish credentials on Forgejo.

GitLab group nesting does not map one-to-one to Forgejo organizations. The migration will need a deterministic namespace strategy and a reviewed mapping file for collisions and ownership.

A snippet is not a first-class Forgejo object. This project will create a standalone repository per snippet, with source metadata recorded in its README and migration manifest.

Merge request discussions, inline diff notes, approvals, reviewers, milestone/iteration data, and system notes may not have exact Forgejo equivalents. The converter should preserve the original content in a migration record when native API representation is unavailable, rather than silently dropping it.

## Planned execution model

1. Inspect the archive and produce a machine-readable inventory.
2. Import the SQL dump into a temporary local PostgreSQL instance or parse it with a supported offline method; never require GitLab to run.
3. Build a stable mapping from GitLab project IDs to hashed Gitaly repository paths.
4. Reconstruct and validate Git repositories and wiki repositories.
5. Produce a dry-run plan for Forgejo namespace and repository creation.
6. Create destination objects and push Git history.
7. Transfer LFS objects and create snippet repositories.
8. Convert merge requests after repositories and refs exist.
9. Validate counts, refs, LFS pointers/objects, and issue a migration report.

Every mutating phase must be resumable and idempotent, with a checkpoint manifest keyed by source project ID and destination owner/repository.

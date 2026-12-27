# GitLab backup format notes

The supplied GitLab 19.4.0 listing shows a Gitaly pointer-layout backup. Project repositories are stored under `repositories/default/@hashed/`; snippets are stored separately under `repositories/default/@snippets/`. Repository manifests appear under `repositories/manifests/`.

## Observed payloads

The supplied text listing contains:

| Payload | Entries observed |
|---|---:|
| Project `001.bundle` files | 70 |
| Project `001.refs` files | 74 |
| Wiki `001.bundle` files | 0 |
| Wiki `001.refs` files | 74 |
| Snippet `001.bundle` files | 7 |
| Snippet `001.refs` files | 7 |
| Project manifest TOML files | 149 |
| Snippet manifest TOML files | 7 |

It also lists `db/database.sql.gz`, `uploads.tar.gz`, and `lfs.tar.gz`.

**Important:** The listing contains wiki repository directories and refs but no wiki bundle files. We must not assume the wiki Git history/content is recoverable from these entries. The manifest TOML files are now parsed locally by `inspect-manifests`. The parser reads `object_format`, `head_reference`, empty/non-existent flags, and ordered `steps`; validates referenced relative paths; and checks whether each bundle/ref member exists in the TAR. The project ID and namespace/name mapping still requires database metadata.

## Gitaly bundle handling

A repository payload is represented by a path ending in `.git/<backup-id>/001.bundle` and its companion `001.refs`. Wiki repositories use the corresponding `.wiki.git` path; snippets use the `@snippets` storage root.

A full bundle can be checked with `git bundle verify` and cloned as a bare repository. Incremental backups use later numbered bundles and exclude prior ref tips; they must be applied in order. The current reconstruction code intentionally skips numbered increments other than `001` rather than silently producing incomplete repositories.

The hashed path alone does not identify the GitLab project namespace/name. The new manifest inspection command inventories storage-relative repository paths and each manifest step, but does not infer project IDs. Database metadata is still required to map hashed repository paths to projects, groups, users, snippets, and merge requests.

## LFS and uploads

The listing confirms top-level `lfs.tar.gz` and `uploads.tar.gz` members. The CLI can now unpack these nested archives locally with the extract-auxiliary command. It rejects unsafe paths and non-regular entries, and writes files beneath separate lfs/ and uploads/ directories. This is extraction only: LFS object association/transfer and uploads metadata mapping are not implemented yet.

References:
- [GitLab Gitaly backup format](https://gitlab.com/gitlab-org/gitaly/-/blob/master/doc/gitaly-backup.md)
- [Forgejo v15 documentation](https://forgejo.org/docs/v15.0/)

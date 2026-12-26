# GitLab backup format notes

The provided GitLab 19.4.0 archive uses Gitaly pointer-layout paths. A repository is represented by a path ending in `.git/<backup-id>/001.bundle` and its companion `001.refs`. Wiki repositories use the corresponding `.wiki.git` path.

GitLab's Gitaly backup documentation describes `001.refs` as a `git-show-ref`-format list and the bundle as a Git bundle generated from the listed refs. A full bundle can therefore be checked with `git bundle verify` and cloned as a bare repository. Incremental backups use later numbered bundles and exclude prior ref tips; they must be applied in order. The current reconstruction code intentionally skips numbered increments other than `001` rather than silently producing incomplete repositories.

The archive's hashed path alone does not identify the GitLab project namespace/name. The database dump is required to map hashed repository paths to projects, groups, users, snippets, and merge requests. This project has not yet implemented that database import/mapping phase.

References:
- [GitLab Gitaly backup format](https://gitlab.com/gitlab-org/gitaly/-/blob/master/doc/gitaly-backup.md)
- [Forgejo v15 admin/API configuration documentation](https://forgejo.org/docs/v15.0/)

## Expected follow-up inspection

Run:

```bash
tar -tf BACKUP.tar | grep -Ei '(^|/)(lfs|snippets|uploads|repositories/manifests)|\.wiki\.git|database\.sql'
```

This identifies additional archive components. LFS data may be a top-level `lfs.tar.gz` member rather than a path containing `lfs` under `repositories/`.

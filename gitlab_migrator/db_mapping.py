"""Offline PostgreSQL COPY-dump reader and GitLab repository identity mapper.

Only selected columns from selected tables are retained. The SQL dump is streamed
from the backup archive and is never written to disk or sent over the network.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import tarfile
from pathlib import Path
from typing import Any, Iterator

_COPY_RE = re.compile(
    r'^COPY\s+(?:"?public"?\.)?"?([a-zA-Z_][a-zA-Z0-9_]*)"?\s*\((.*?)\)\s+FROM\s+stdin;\s*$',
    re.IGNORECASE,
)
_IDENT_RE = re.compile(r'"((?:[^"]|"")*)"|([a-zA-Z_][a-zA-Z0-9_]*)')

# Keep data needed to identify ownership and later create destination objects.
_TABLE_COLUMNS = {
    "projects": {"id", "name", "path", "description", "namespace_id", "creator_id",
                 "visibility_level", "archived", "repository_storage", "created_at",
                 "updated_at", "default_branch"},
    "namespaces": {"id", "name", "path", "parent_id", "owner_id", "type",
                   "visibility_level", "description"},
    "users": {"id", "username", "name", "email", "state", "bot", "user_type"},
    "snippets": {"id", "title", "file_name", "description", "author_id", "project_id",
                 "visibility_level", "created_at", "updated_at"},
    "merge_requests": {"id", "iid", "project_id", "title", "description", "state",
                       "source_branch", "target_branch", "source_project_id", "target_project_id",
                       "author_id", "assignee_id", "created_at", "updated_at", "merged_at", "closed_at"},
}

def _columns(raw: str) -> list[str]:
    result = []
    for match in _IDENT_RE.finditer(raw):
        value = match.group(1) if match.group(1) is not None else match.group(2)
        result.append(value.replace('""', '"'))
    return result

def _decode_copy_field(value: str) -> str | None:
    if value == r"\N":
        return None
    out = []
    i = 0
    escapes = {"b": "\\b", "f": "\\f", "n": "\\n", "r": "\\r", "t": "\\t", "v": "\\v", "\\": "\\\\"}
    while i < len(value):
        if value[i] != "\\":
            out.append(value[i])
            i += 1
            continue
        i += 1
        if i >= len(value):
            out.append("\\")
            break
        ch = value[i]
        if ch in escapes:
            out.append(escapes[ch])
            i += 1
        elif ch in "01234567":
            digits = ch
            i += 1
            for _ in range(2):
                if i < len(value) and value[i] in "01234567":
                    digits += value[i]
                    i += 1
                else:
                    break
            out.append(chr(int(digits, 8)))
        elif ch == "x":
            i += 1
            digits = ""
            for _ in range(2):
                if i < len(value) and value[i] in "0123456789abcdefABCDEF":
                    digits += value[i]
                    i += 1
                else:
                    break
            out.append(chr(int(digits, 16)) if digits else "x")
        else:
            out.append(ch)
            i += 1
    return "".join(out)

def _copy_rows(lines: Iterator[str], columns: list[str], wanted: set[str]) -> Iterator[dict[str, str | None]]:
    indices = [(i, name) for i, name in enumerate(columns) if name in wanted]
    for line in lines:
        if line == r"\.":
            return
        fields = line.split("\t")
        row = {}
        for index, name in indices:
            row[name] = _decode_copy_field(fields[index]) if index < len(fields) else None
        yield row

def _iter_dump_tables(stream) -> Iterator[tuple[str, list[str], Iterator[dict[str, str | None]]]]:
    """Yield relevant COPY tables from a decompressed pg_dump SQL stream."""
    pending: list[str] = []
    for raw in stream:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not pending and not line.upper().startswith("COPY "):
            continue
        pending.append(line)
        if line.endswith("FROM stdin;"):
            header = " ".join(pending)
            pending.clear()
            match = _COPY_RE.match(header)
            if not match:
                continue
            table = match.group(1)
            columns = _columns(match.group(2))
            wanted = _TABLE_COLUMNS.get(table)
            if wanted is None:
                # Skip an unneeded COPY data block without retaining it.
                for data_line in stream:
                    if data_line.rstrip(b"\r\n") == b"\.":
                        break
                continue
            def data_lines():
                for data_line in stream:
                    yield data_line.decode("utf-8", errors="replace").rstrip("\r\n")
            yield table, columns, _copy_rows(data_lines(), columns, wanted)

def _as_int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None

def _hashed_path(identifier: int, suffix: str = ".git") -> str:
    digest = hashlib.sha256(str(identifier).encode("ascii")).hexdigest()
    return f"@hashed/{digest[:2]}/{digest[2:4]}/{digest}{suffix}"

def _snippet_path(identifier: int) -> str:
    digest = hashlib.sha256(str(identifier).encode("ascii")).hexdigest()
    return f"@snippets/{digest[:2]}/{digest[2:4]}/{digest}.git"

def _nested_namespace_path(namespace_id: int, namespaces: dict[int, dict[str, Any]]) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    current = namespace_id
    while current in namespaces and current not in seen:
        seen.add(current)
        item = namespaces[current]
        segment = item.get("path") or item.get("name")
        if segment:
            parts.append(str(segment))
        parent = _as_int(item.get("parent_id"))
        if parent is None:
            break
        current = parent
    return "/".join(reversed(parts))

def map_database_to_manifests(archive: str | Path, manifest_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Parse GitLab's gzip-compressed pg_dump COPY sections and map repositories."""
    with tarfile.open(archive, "r:*") as outer:
        candidates = [m for m in outer.getmembers()
                      if m.isfile() and m.name in {"db/database.sql.gz", "database.sql.gz"}]
        if not candidates:
            raise ValueError("Backup archive does not contain db/database.sql.gz")
        member = candidates[0]
        source = outer.extractfile(member)
        if source is None:
            raise ValueError("Unable to read database dump from backup archive")
        with source, gzip.GzipFile(fileobj=source, mode="rb") as dump:
            tables: dict[str, list[dict[str, str | None]]] = {name: [] for name in _TABLE_COLUMNS}
            for table, _cols, rows in _iter_dump_tables(dump):
                tables[table].extend(rows)

    namespaces = {}
    for row in tables["namespaces"]:
        ident = _as_int(row.get("id"))
        if ident is not None:
            namespaces[ident] = row
    users = {}
    for row in tables["users"]:
        ident = _as_int(row.get("id"))
        if ident is not None:
            users[ident] = {k: row.get(k) for k in ("id", "username", "name", "email", "state", "bot", "user_type")}

    manifests = (manifest_report or {}).get("manifests", [])
    manifest_by_path: dict[str, list[dict[str, Any]]] = {}
    for item in manifests:
        manifest_by_path.setdefault(str(item.get("repository_path", "")), []).append(item)

    projects = []
    for row in tables["projects"]:
        ident = _as_int(row.get("id"))
        namespace_id = _as_int(row.get("namespace_id"))
        if ident is None:
            continue
        repo_path = _hashed_path(ident)
        namespace_path = _nested_namespace_path(namespace_id, namespaces) if namespace_id is not None else ""
        project_path = "/".join(p for p in (namespace_path, row.get("path") or "") if p)
        projects.append({
            "id": ident, "name": row.get("name"), "path": row.get("path"),
            "full_path": project_path, "description": row.get("description"),
            "namespace_id": namespace_id, "namespace_path": namespace_path,
            "creator_id": _as_int(row.get("creator_id")),
            "creator": users.get(_as_int(row.get("creator_id"))),
            "visibility_level": row.get("visibility_level"), "archived": row.get("archived"),
            "repository_storage": row.get("repository_storage") or "default",
            "default_branch": row.get("default_branch"), "repository_path": repo_path,
            "wiki_repository_path": repo_path[:-4] + ".wiki.git",
            "manifest_matches": manifest_by_path.get(repo_path, []),
        })

    snippets = []
    for row in tables["snippets"]:
        ident = _as_int(row.get("id"))
        if ident is None:
            continue
        repo_path = _snippet_path(ident)
        matches = manifest_by_path.get(repo_path, [])
        if not matches:
            digest = hashlib.sha256(str(ident).encode("ascii")).hexdigest()
            matches = [
                item for item in manifests
                if "@snippets/" in str(item.get("repository_path", ""))
                and str(item.get("repository_path", "")).endswith(digest + ".git")
            ]
            if len(matches) == 1:
                repo_path = str(matches[0]["repository_path"])
        snippets.append({
            "id": ident, "title": row.get("title"), "file_name": row.get("file_name"),
            "description": row.get("description"), "author_id": _as_int(row.get("author_id")),
            "author": users.get(_as_int(row.get("author_id"))),
            "project_id": _as_int(row.get("project_id")),
            "visibility_level": row.get("visibility_level"), "repository_path": repo_path,
            "manifest_matches": matches,
        })

    merge_requests = []
    for row in tables["merge_requests"]:
        ident = _as_int(row.get("id"))
        if ident is None:
            continue
        merge_requests.append({
            "id": ident, "iid": _as_int(row.get("iid")),
            "project_id": _as_int(row.get("project_id")),
            "source_project_id": _as_int(row.get("source_project_id")),
            "target_project_id": _as_int(row.get("target_project_id")),
            "title": row.get("title"),
            "description": row.get("description"), "state": row.get("state"),
            "source_branch": row.get("source_branch"), "target_branch": row.get("target_branch"),
            "author_id": _as_int(row.get("author_id")),
            "author": users.get(_as_int(row.get("author_id"))),
            "assignee_id": _as_int(row.get("assignee_id")),
            "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
            "merged_at": row.get("merged_at"), "closed_at": row.get("closed_at"),
        })

    project_manifest_matches = sum(bool(p["manifest_matches"]) for p in projects)
    snippet_manifest_matches = sum(bool(s["manifest_matches"]) for s in snippets)
    return {
        "source_member": member.name,
        "format": "PostgreSQL pg_dump SQL COPY sections",
        "table_rows": {name: len(rows) for name, rows in tables.items()},
        "namespace_count": len(namespaces), "user_count": len(users),
        "project_count": len(projects), "snippet_count": len(snippets),
        "merge_request_count": len(merge_requests),
        "projects_with_repository_manifest": project_manifest_matches,
        "projects_without_repository_manifest": len(projects) - project_manifest_matches,
        "snippets_with_repository_manifest": snippet_manifest_matches,
        "snippets_without_repository_manifest": len(snippets) - snippet_manifest_matches,
        "namespaces": [
            {**{k: row.get(k) for k in ("id", "name", "path", "parent_id", "owner_id", "type",
                                        "visibility_level", "description")},
             "full_path": _nested_namespace_path(int(row["id"]), namespaces)}
            for row in namespaces.values()
        ],
        "users": list(users.values()),
        "projects": projects,
        "snippets": snippets,
        "merge_requests": merge_requests,
        "notes": [
            "Only selected columns from projects, namespaces, users, snippets, and merge_requests are read.",
            "User email/name and project/snippet descriptions are included in this local report for migration mapping; protect the report as personal data.",
            "Hashed project repository paths use SHA256(project.id), as documented by GitLab.",
            "Snippet repository paths are derived using the GitLab @snippets hashed-ID convention, with a manifest-path fallback when exactly one matching hash is found.",
            "Only manifests supplied to this function are matched; legacy or custom storage paths may need additional mapping.",
        ],
    }

def write_database_mapping(report: dict[str, Any], output: str | Path) -> None:
    target = Path(output).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

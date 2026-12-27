import gzip
import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from gitlab_migrator.db_mapping import map_database_to_manifests


class DatabaseMappingTests(unittest.TestCase):
    """Regression tests for PostgreSQL COPY end-of-data markers and mappings."""
    def _archive(self, target: Path):
        sql = b"""--
-- PostgreSQL database dump
--
COPY public.namespaces (id, name, path, parent_id, owner_id, type, visibility_level, description) FROM stdin;
1\tAcme\tacme\t\\N\t\\N\tGroup\t20\tTop group
2\tPlatform\tplatform\t1\t\\N\tGroup\t20\tChild group
\\.
COPY public.users (id, username, name, email, state, bot, user_type) FROM stdin;
7\talice\tAlice Example\talice@example.invalid\tactive\tf\t0
\\.
COPY public.projects (id, name, path, description, namespace_id, creator_id, visibility_level, archived, repository_storage, created_at, updated_at, default_branch) FROM stdin;
42\tDemo\tdemo\tA project\t2\t7\t20\tf\tdefault\t2025-01-01\t2025-01-02\tmain
\\.
COPY public.snippets (id, title, file_name, description, author_id, project_id, visibility_level, created_at, updated_at) FROM stdin;
99\tUseful snippet\thello.py\tA snippet\t7\t\\N\t20\t2025-01-01\t2025-01-02
\\.
COPY public.merge_requests (id, iid, project_id, title, description, state, source_branch, target_branch, source_project_id, target_project_id, author_id, assignee_id, created_at, updated_at, merged_at, closed_at) FROM stdin;
123\t4\t42\tAdd feature\tDetails\tmerged\tfeature\tmain\t43\t42\t7\t\\N\t2025-01-01\t2025-01-02\t2025-01-02\t\\N
\\.

"""
        compressed = gzip.compress(sql)
        with tarfile.open(target, "w") as tar:
            info = tarfile.TarInfo("db/database.sql.gz")
            info.size = len(compressed)
            tar.addfile(info, io.BytesIO(compressed))

    def test_maps_projects_namespaces_users_snippets_and_mrs(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            self._archive(archive)
            report = map_database_to_manifests(archive)
            self.assertEqual(report["project_count"], 1)
            self.assertEqual(report["snippet_count"], 1)
            self.assertEqual(report["merge_request_count"], 1)
            project = report["projects"][0]
            self.assertEqual(project["id"], 42)
            self.assertEqual(project["full_path"], "acme/platform/demo")
            self.assertTrue(project["repository_path"].startswith("@hashed/"))
            self.assertEqual(project["creator"]["username"], "alice")
            self.assertEqual(report["snippets"][0]["author"]["username"], "alice")
            self.assertEqual(report["merge_requests"][0]["iid"], 4)
            self.assertEqual(report["merge_requests"][0]["source_project_id"], 43)
            self.assertEqual(report["merge_requests"][0]["target_project_id"], 42)

    def test_matches_repository_manifest_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            self._archive(archive)
            from gitlab_migrator.db_mapping import _hashed_path
            manifest_report = {"manifests": [{
                "repository_path": _hashed_path(42),
                "backup_id": "test",
            }]}
            report = map_database_to_manifests(archive, manifest_report)
            self.assertEqual(report["projects_with_repository_manifest"], 1)
            self.assertEqual(report["projects"][0]["manifest_matches"][0]["backup_id"], "test")


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gitlab_migrator.pipeline import push_existing_pipeline


class PushExistingPipelineTests(unittest.TestCase):
    def test_push_only_uses_existing_files_and_skips_source_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database-mapping.json").write_text(json.dumps({
                "users": [], "namespaces": [], "projects": [], "snippets": [],
                "merge_requests": [],
            }))
            (root / "user-mapping.json").write_text("[]")
            bare = root / "bare" / "default" / "repo.git"
            bare.mkdir(parents=True)
            (bare / "HEAD").write_text("ref: refs/heads/main\n")
            (root / "auxiliary" / "lfs").mkdir(parents=True)
            client = Mock()
            client.check.return_value = ("15.0.15", {"login": "admin"})

            with patch("gitlab_migrator.pipeline.validate_destination_names", return_value={"validated": True}), \
                 patch("gitlab_migrator.pipeline.validate_lfs_preflight", return_value={"validated": True}), \
                 patch("gitlab_migrator.pipeline.provision_users", return_value={"users_created": []}), \
                 patch("gitlab_migrator.pipeline.migrate_repositories", return_value={
                     "organizations_created": [], "repositories_created": [],
                     "repositories_reused": [], "repositories_pushed": [],
                     "repositories_skipped": [], "project_destinations": {},
                 }), \
                 patch("gitlab_migrator.pipeline.migrate_snippets", return_value={
                     "repositories_created": [], "repositories_pushed": [],
                 }), \
                 patch("gitlab_migrator.pipeline.migrate_wikis", return_value={"pushed": []}), \
                 patch("gitlab_migrator.pipeline.migrate_lfs", return_value={"pushed": []}), \
                 patch("gitlab_migrator.pipeline.migrate_merge_requests", return_value={"created": []}):
                report = push_existing_pipeline(root, client)

            self.assertEqual(report["mode"], "push-only")
            self.assertFalse(report["source_archive_read"])
            self.assertFalse(report["extraction_performed"])
            self.assertFalse(report["reconstruction_performed"])
            self.assertTrue((root / "push-only-report.json").is_file())
            client.check.assert_called_once()


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gitlab_migrator.extended import build_migration_plan, migrate_merge_requests, validate_destination_names
from gitlab_migrator.forgejo import ForgejoAPIError


class ExtendedMigrationTests(unittest.TestCase):
    def test_dry_run_plan_does_not_touch_forgejo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = build_migration_plan(
                {"projects": [{"id": 7, "path": "demo", "full_path": "acme/demo",
                               "repository_storage": "default", "repository_path": "@hashed/missing"}],
                 "snippets": [], "merge_requests": [{"id": 9}]},
                root / "bare", root / "auxiliary",
            )
        self.assertFalse(plan["forgejo_api_called"])
        self.assertFalse(plan["destination_writes_performed"])
        self.assertEqual(plan["merge_requests_to_convert"], 1)
        self.assertFalse(plan["projects"][0]["repository_available"])

    def test_merge_request_import_reuses_existing_pull_request(self):
        client = Mock()
        client._quote = lambda value: value
        def request(*args):
            if args[0].endswith("?state=all&limit=50&page=1"):
                return [{"number": 14, "body": "Imported from GitLab merge request !3 (ID 55)."}]
            return None
        client.request.side_effect = request
        mapping = {"merge_requests": [{
            "id": 55, "iid": 3, "project_id": 7, "title": "Fix bug",
            "description": "Details", "state": "merged", "source_branch": "fix",
            "target_branch": "main", "author": {"username": "alice"},
        }]}
        destinations = {"7": {"owner": "acme", "repo": "demo"}}
        result = migrate_merge_requests(mapping, destinations, client)
        self.assertEqual(result["created"][0]["pull_request"], 14)
        self.assertTrue(result["created"][0]["already_existed"])
        self.assertEqual(result["closed"][0]["source_state"], "merged")
        self.assertEqual(client.request.call_count, 2)
        self.assertEqual(client.request.call_args.args[1], "PATCH")

    def test_destination_name_collision_is_rejected(self):
        mapping = {
            "namespaces": [],
            "projects": [
                {"id": 1, "path": "same", "namespace_id": None, "creator_id": 10},
                {"id": 2, "path": "same", "namespace_id": None, "creator_id": 10},
            ],
            "snippets": [],
        }
        with self.assertRaisesRegex(ValueError, "destination collision"):
            validate_destination_names(mapping, [{"gitlab_user_id": 10, "forgejo_username": "alice"}])

    def test_merge_request_without_imported_project_is_skipped(self):
        result = migrate_merge_requests(
            {"merge_requests": [{"id": 1, "project_id": 99}]}, {}, Mock()
        )
        self.assertEqual(result["skipped"][0]["reason"], "target project repository was not imported")


if __name__ == "__main__":
    unittest.main()

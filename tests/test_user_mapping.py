import json
import tempfile
import unittest
from pathlib import Path

from gitlab_migrator.pipeline import _load_user_mapping


class UserMappingTests(unittest.TestCase):
    def test_mapping_is_created_with_active_user_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            mapping = _load_user_mapping(Path(tmp), [{
                "id": 12, "username": "alice", "name": "Alice", "email": "alice@example.invalid",
                "state": "active", "bot": "f",
            }])
            self.assertEqual(mapping[0]["forgejo_username"], "alice")
            self.assertTrue(mapping[0]["create_user"])

    def test_operator_choices_are_preserved_on_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user-mapping.json"
            path.write_text(json.dumps([{
                "gitlab_user_id": 12, "forgejo_username": "alice-new", "create_user": False,
                "operator_note": "existing account",
            }]))
            mapping = _load_user_mapping(Path(tmp), [{
                "id": 12, "username": "alice", "name": "Alice", "email": "alice@example.invalid",
                "state": "active", "bot": "f",
            }])
            self.assertEqual(mapping[0]["forgejo_username"], "alice-new")
            self.assertFalse(mapping[0]["create_user"])
            self.assertEqual(mapping[0]["operator_note"], "existing account")


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import Mock

from gitlab_migrator.forgejo import ForgejoClient, _forgejo_slug


class ForgejoDestinationTests(unittest.TestCase):
    """Exercise API idempotency and repository naming."""
    def test_git_clone_url_is_rewritten_to_direct_local_origin(self):
        from gitlab_migrator.config import ForgejoConfig
        client = ForgejoClient(ForgejoConfig(url="http://127.0.0.1:3000"))
        self.assertEqual(
            client.local_clone_url("https://forgejo.example.org/alice/demo.git", "alice", "demo"),
            "http://127.0.0.1:3000/alice/demo.git",
        )

    def test_git_clone_url_preserves_configured_context_path(self):
        from gitlab_migrator.config import ForgejoConfig
        client = ForgejoClient(ForgejoConfig(url="http://127.0.0.1:3000/forgejo"))
        self.assertEqual(
            client.local_clone_url("https://forgejo.example.org/alice/demo.git", "alice", "demo"),
            "http://127.0.0.1:3000/forgejo/alice/demo.git",
        )

    def test_slug_normalizes_nested_names(self):
        self.assertEqual(_forgejo_slug("Platform / Core Services"), "platform-core-services")

    def test_ensure_organization_reuses_existing(self):
        client = ForgejoClient.__new__(ForgejoClient)
        client.request = Mock(return_value={"username": "acme"})
        result, created = client.ensure_organization("acme", "Acme Inc")
        self.assertFalse(created)
        self.assertEqual(result["username"], "acme")
        client.request.assert_called_once_with("/orgs/acme")

    def test_user_owned_project_uses_mapped_forgejo_owner(self):
        import tempfile
        from pathlib import Path
        from gitlab_migrator.forgejo import migrate_repositories

        with tempfile.TemporaryDirectory() as tmp:
            bare = Path(tmp) / "bare"
            repo_path = "@hashed/aa/bb/" + "a" * 64 + ".git"
            (bare / "default" / repo_path).mkdir(parents=True)
            client = ForgejoClient.__new__(ForgejoClient)
            from gitlab_migrator.config import ForgejoConfig
            client.config = ForgejoConfig(url="http://127.0.0.1:3000")
            client.check = Mock(return_value=("15.0.15", {"login": "admin"}))
            client.ensure_user_repository = Mock(return_value=(
                {"full_name": "alice/demo", "clone_url": "http://localhost/alice/demo.git"}, True
            ))
            client.push_repository = Mock()
            mapping = {
                "namespaces": [{"id": 17, "type": "User", "owner_id": 7, "path": "alice"}],
                "projects": [{
                    "id": 42, "namespace_id": 17, "creator_id": 7,
                    "repository_storage": "default", "repository_path": repo_path,
                    "path": "demo", "namespace_path": "alice", "visibility_level": "0",
                }],
            }
            report = migrate_repositories(
                mapping, bare, client,
                user_mapping=[{"gitlab_user_id": 7, "forgejo_username": "alice"}],
            )
            client.ensure_user_repository.assert_called_once()
            self.assertEqual(client.ensure_user_repository.call_args.args[0], "alice")
            client.push_repository.assert_called_once()
            self.assertEqual(report["repositories_pushed"], ["alice/demo"])

    def test_admin_user_and_user_repository_endpoints(self):
        client = ForgejoClient.__new__(ForgejoClient)
        client.get_user = Mock(return_value=None)
        client.get_repository = Mock(return_value=None)
        client.request = Mock(side_effect=[
            {"login": "alice"},
            {"full_name": "alice/project"},
        ])
        user, created_user = client.ensure_user("alice", "alice@example.invalid", "Alice", "temporary")
        self.assertTrue(created_user)
        self.assertEqual(user["login"], "alice")
        self.assertEqual(client.request.call_args_list[0].args[0], "/admin/users")
        self.assertTrue(client.request.call_args_list[0].args[2]["must_change_password"])
        repo, created_repo = client.ensure_user_repository("alice", "project", private=True)
        self.assertTrue(created_repo)
        self.assertEqual(repo["full_name"], "alice/project")
        self.assertEqual(client.request.call_args_list[1].args[0], "/admin/users/alice/repos")

    def test_required_owner_without_creatable_account_fails_before_user_creation(self):
        import tempfile
        from pathlib import Path
        from gitlab_migrator.forgejo import provision_users

        client = Mock()
        client.get_user.return_value = None
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "cannot be created"):
                provision_users([{
                    "gitlab_user_id": 7, "forgejo_username": "alice",
                    "email": "", "create_user": False,
                }], client, Path(tmp) / "credentials.json", required_user_ids={7})
            client.ensure_user.assert_not_called()

    def test_provision_users_keeps_password_out_of_report(self):
        import json
        import tempfile
        from pathlib import Path
        from gitlab_migrator.forgejo import provision_users

        client = Mock()
        client.get_user.return_value = None
        client.ensure_user.return_value = ({"login": "alice"}, True)
        with tempfile.TemporaryDirectory() as tmp:
            credentials_path = Path(tmp) / "user-credentials.json"
            mapping = [{
                "gitlab_user_id": 7, "forgejo_username": "alice",
                "email": "alice@example.invalid", "full_name": "Alice",
                "create_user": True,
            }]
            report = provision_users(mapping, client, credentials_path)
            credentials = json.loads(credentials_path.read_text())
            self.assertIn("alice", credentials)
            self.assertTrue(credentials["alice"]["password"])
            self.assertTrue(credentials["alice"]["must_change_password"])
            self.assertFalse(any("password" in key.lower() for key in report))
            self.assertEqual(report["users_created"], ["alice"])

    def test_ensure_repository_creates_when_missing(self):
        client = ForgejoClient.__new__(ForgejoClient)
        client.get_repository = Mock(return_value=None)
        client.request = Mock(return_value={"full_name": "acme/demo"})
        result, created = client.ensure_repository(
            "acme", "demo", "description", private=True, organization=True,
        )
        self.assertTrue(created)
        self.assertEqual(result["full_name"], "acme/demo")
        args = client.request.call_args
        self.assertEqual(args.args[0], "/orgs/acme/repos")
        self.assertEqual(args.args[1], "POST")
        self.assertFalse(args.args[2]["auto_init"])


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import Mock

from gitlab_migrator.forgejo import ForgejoClient, _forgejo_slug


class ForgejoDestinationTests(unittest.TestCase):
    """Exercise API idempotency and repository naming."""
    def test_slug_normalizes_nested_names(self):
        self.assertEqual(_forgejo_slug("Platform / Core Services"), "platform-core-services")

    def test_ensure_organization_reuses_existing(self):
        client = ForgejoClient.__new__(ForgejoClient)
        client.request = Mock(return_value={"username": "acme"})
        result, created = client.ensure_organization("acme", "Acme Inc")
        self.assertFalse(created)
        self.assertEqual(result["username"], "acme")
        client.request.assert_called_once_with("/orgs/acme")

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

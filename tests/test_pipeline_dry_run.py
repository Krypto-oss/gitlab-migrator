import gzip
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gitlab_migrator.pipeline import run_pipeline


class PipelineDryRunTests(unittest.TestCase):
    def test_dry_run_never_calls_forgejo_and_writes_local_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "backup.tar"
            sql = gzip.compress(b"-- PostgreSQL dump with no selected tables\n")
            with tarfile.open(archive, "w") as tar:
                info = tarfile.TarInfo("db/database.sql.gz")
                info.size = len(sql)
                tar.addfile(info, io.BytesIO(sql))
            client = Mock()
            result = run_pipeline(archive, root / "work", client, dry_run=True)
            self.assertEqual(result["mode"], "dry-run")
            self.assertFalse(result["destination_writes_performed"])
            client.check.assert_not_called()
            client.request.assert_not_called()
            saved = json.loads((root / "work" / "migration-report.json").read_text())
            self.assertEqual(saved["mode"], "dry-run")
            self.assertFalse(saved["stages"]["plan"]["forgejo_api_called"])
            self.assertTrue((root / "work" / "user-mapping.json").is_file())


if __name__ == "__main__":
    unittest.main()

import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from gitlab_migrator.archive import extract_auxiliary_archives, extract_repository_payloads, inspect_archive
from gitlab_migrator.manifests import inspect_manifests


class ArchiveTests(unittest.TestCase):
    def make_archive(self, path: Path):
        with tarfile.open(path, "w") as tar:
            for name, data in [
                ("backup_information.yml", b"version: 19.4.0\n"),
                ("db/database.sql.gz", b"not-a-real-dump"),
                ("repositories/default/@hashed/aa/repo.git/backup/001.bundle", b"bundle"),
                ("repositories/default/@hashed/aa/repo.git/backup/001.refs", b"refs"),
                ("uploads/secret.txt", b"ignored"),
            ]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def test_inspect_counts_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            self.make_archive(archive)
            result = inspect_archive(archive)
            self.assertEqual(result["counts"]["repositories"], 2)
            self.assertEqual(result["counts"]["database"], 1)
            self.assertIn("backup_information.yml", result["samples"]["other"])

    def test_extract_only_repository_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            output = Path(tmp) / "out"
            self.make_archive(archive)
            files = extract_repository_payloads(archive, output)
            self.assertEqual(len(files), 2)
            self.assertTrue((output / "default/@hashed/aa/repo.git/backup/001.bundle").is_file())
            self.assertFalse((output / "uploads/secret.txt").exists())

    def test_extracts_nested_lfs_and_upload_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            output = Path(tmp) / "aux"
            nested_data = io.BytesIO()
            with tarfile.open(fileobj=nested_data, mode="w:gz") as nested:
                directory = tarfile.TarInfo("objects/aa/")
                directory.type = tarfile.DIRTYPE
                nested.addfile(directory)
                data = b"object-data"
                info = tarfile.TarInfo("objects/aa/object")
                info.size = len(data)
                nested.addfile(info, io.BytesIO(data))
            nested_bytes = nested_data.getvalue()
            with tarfile.open(archive, "w") as outer:
                for name in ("lfs.tar.gz", "uploads.tar.gz"):
                    info = tarfile.TarInfo(name)
                    info.size = len(nested_bytes)
                    outer.addfile(info, io.BytesIO(nested_bytes))
            result = extract_auxiliary_archives(archive, output)
            self.assertEqual(len(result["lfs"]), 1)
            self.assertEqual(len(result["uploads"]), 1)
            self.assertEqual((output / "lfs/objects/aa/object").read_bytes(), b"object-data")
            self.assertEqual((output / "uploads/objects/aa/object").read_bytes(), b"object-data")

    def test_rejects_unsafe_nested_auxiliary_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            nested_data = io.BytesIO()
            with tarfile.open(fileobj=nested_data, mode="w:gz") as nested:
                data = b"escape"
                info = tarfile.TarInfo("../escape")
                info.size = len(data)
                nested.addfile(info, io.BytesIO(data))
            nested_bytes = nested_data.getvalue()
            with tarfile.open(archive, "w") as outer:
                info = tarfile.TarInfo("lfs.tar.gz")
                info.size = len(nested_bytes)
                outer.addfile(info, io.BytesIO(nested_bytes))
            with self.assertRaises(ValueError):
                extract_auxiliary_archives(archive, Path(tmp) / "out")

    def test_inspects_manifest_steps_and_checks_payload_presence(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            manifest = b"""object_format = 'sha1'
head_reference = 'refs/heads/main'
[[steps]]
bundle_path = '@hashed/aa/bb/repo.git/backup/001.bundle'
ref_path = '@hashed/aa/bb/repo.git/backup/001.refs'
"""
            with tarfile.open(archive, "w") as tar:
                entries = [
                    ("repositories/manifests/default/@hashed/aa/bb/repo.git/backup-id.toml", manifest),
                    ("repositories/default/@hashed/aa/bb/repo.git/backup/001.bundle", b"bundle"),
                    ("repositories/default/@hashed/aa/bb/repo.git/backup/001.refs", b"refs"),
                ]
                for name, data in entries:
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            report = inspect_manifests(str(archive))
            self.assertEqual(report["manifest_count"], 1)
            self.assertEqual(report["step_count"], 1)
            self.assertEqual(report["bundle_paths_present"], 1)
            self.assertEqual(report["ref_paths_present"], 1)
            self.assertEqual(report["invalid_manifest_count"], 0)
            self.assertEqual(report["manifests"][0]["repository_path"], "@hashed/aa/bb/repo.git")

    def test_rejects_manifest_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup.tar"
            manifest = b"""[[steps]]
bundle_path = '../outside.bundle'
"""
            with tarfile.open(archive, "w") as tar:
                info = tarfile.TarInfo("repositories/manifests/default/@hashed/repo.git/backup.toml")
                info.size = len(manifest)
                tar.addfile(info, io.BytesIO(manifest))
            report = inspect_manifests(str(archive))
            self.assertEqual(report["invalid_manifest_count"], 1)
            self.assertIn("Unsafe bundle_path", report["errors"][0]["error"])

    def test_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "bad.tar"
            with tarfile.open(archive, "w") as tar:
                data = b"bad"
                info = tarfile.TarInfo("../escape")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            with self.assertRaises(ValueError):
                inspect_archive(archive)


if __name__ == "__main__":
    unittest.main()

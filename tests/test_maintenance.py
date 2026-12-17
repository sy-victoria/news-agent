import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from news_agent.episode import EpisodeStore
from news_agent.jobs import JobStore
from news_agent.maintenance import create_backup, restore_backup, verify_backup


class MaintenanceTests(unittest.TestCase):
    def test_backup_verify_and_restore_preserve_databases_and_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            runs = base / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("News event")
            finally:
                store.close()
            queue = JobStore(runs)
            try:
                job_id = queue.submit("research", {"topic": "News event"})
            finally:
                queue.close()
            evidence = runs / "attempts" / "one" / "evidence"
            evidence.mkdir(parents=True)
            (evidence / "source.html").write_text("<article>Saved original</article>", encoding="utf-8")
            archive = base / "snapshot.tar.gz"
            manifest = create_backup(runs, archive)
            self.assertEqual(verify_backup(archive), manifest)
            restored = base / "restored"
            restore_backup(archive, restored)
            self.assertEqual((restored / "attempts" / "one" / "evidence" / "source.html")
                             .read_text(encoding="utf-8"), "<article>Saved original</article>")
            reopened = EpisodeStore(restored)
            try:
                self.assertEqual(reopened.manifest(revision)["revision"]["episode_id"], episode)
            finally:
                reopened.close()
            restored_queue = JobStore(restored)
            try:
                self.assertEqual(restored_queue.get(job_id)["status"], "queued")
            finally:
                restored_queue.close()

    def test_backup_refuses_running_jobs(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            runs = base / "runs"
            queue = JobStore(runs)
            try:
                queue.submit("research", {"topic": "News event"})
                queue.claim()
                with self.assertRaisesRegex(ValueError, "Stop running jobs"):
                    create_backup(runs, base / "snapshot.tar.gz")
            finally:
                queue.close()

    def test_restore_rejects_tampered_or_traversal_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            runs = base / "runs"
            runs.mkdir()
            (runs / "source.html").write_text("original", encoding="utf-8")
            archive = base / "snapshot.tar.gz"
            create_backup(runs, archive)
            bad = base / "tampered.tar.gz"
            with tarfile.open(bad, "w:gz") as bundle:
                content = b"modified"
                item = tarfile.TarInfo("source.html")
                item.size = len(content)
                bundle.addfile(item, io.BytesIO(content))
                manifest = json.dumps({"format": 1, "files": [{"path": "source.html", "size": 8,
                    "sha256": "0" * 64}]}).encode()
                item = tarfile.TarInfo("__backup_manifest__.json")
                item.size = len(manifest)
                bundle.addfile(item, io.BytesIO(manifest))
            with self.assertRaisesRegex(ValueError, "manifest differs"):
                restore_backup(bad, base / "bad-restored")
            self.assertFalse((base / "bad-restored").exists())
            with tarfile.open(bad, "w:gz") as bundle:
                item = tarfile.TarInfo("../escape.txt")
                item.size = 1
                bundle.addfile(item, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                restore_backup(bad, base / "bad-restored")
            self.assertFalse((base / "escape.txt").exists())

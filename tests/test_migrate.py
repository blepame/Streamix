import sqlite3
import tempfile
import unittest
from pathlib import Path

from streamix.core.database import Database, NewClip
from streamix.core.migrate import migrate_from_store
from streamix.core.paths import AppPaths


class MigrateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.local = self.base / "Local"
        cache = self.local / "Packages/PythonSoftwareFoundation.Python.3.11_x/LocalCache"
        self.old_config = cache / "Roaming/Streamix"
        self.old_data = cache / "Local/Streamix"
        self.old_config.mkdir(parents=True)
        self.old_data.mkdir(parents=True)
        self.paths = AppPaths(self.base / "new/config", self.base / "new/data")

    def test_copies_settings_and_database_once(self):
        (self.old_config / "settings.json").write_text('{"theme": "vibe"}', encoding="utf-8")
        old = Database(self.old_data / "library.db")
        clip_id = old.add_clip(NewClip(
            streamer="Sky", title="a", file_path="a.mp4", stream_date="2026-12-01",
            duration=20, size_bytes=1, score=80, event_start=1, event_end=2,
        ))
        old.set_feedback(clip_id, False, ("silent",))
        # База открыта: запись может быть только в журнале WAL.
        copied = migrate_from_store(self.paths, self.local)
        old.close()
        self.assertEqual(copied, ["settings.json", "library.db"])
        new = Database(self.paths.database_file)
        self.assertEqual(new.feedback(clip_id), (False, ("silent",)))
        new.close()
        self.assertTrue((self.old_data / "library.db").exists())

        (self.paths.config_dir / "settings.json").write_text("{}", encoding="utf-8")
        self.assertEqual(migrate_from_store(self.paths, self.local), [])
        self.assertEqual((self.paths.config_dir / "settings.json").read_text(), "{}")

    def test_nothing_to_copy(self):
        self.assertEqual(migrate_from_store(self.paths, self.base / "empty"), [])
        self.assertFalse(self.paths.database_file.exists())


if __name__ == "__main__":
    unittest.main()

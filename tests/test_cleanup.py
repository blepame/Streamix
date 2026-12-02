import tempfile
import unittest
from datetime import date
from pathlib import Path

from streamix import cleanup


class CleanupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "library"

    def file(self, name, base=None):
        path = (base or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"12345")
        return path

    def clip(self, name, day, source=None, owned=True, thumbnail=None):
        path = self.file(f"Lists/Sky/{day}/{name}.mp4")
        return {
            "file_path": str(path), "stream_date": day, "source_owned": owned,
            "source_path": str(source) if source else None,
            "thumbnail_path": str(thumbnail) if thumbnail else None,
        }

    def test_cache_keeps_everything_in_use(self):
        used_source = self.file(".sources/used.ts")
        used_thumb = self.file(".thumbnails/used.jpg")
        clip = self.clip("a", "2026-12-01", used_source, thumbnail=used_thumb)
        junk = [
            self.file(".streamix_buffer/sky_1/seg_000000.ts"), self.file(".sources/orphan.ts"),
            self.file(".thumbnails/orphan.jpg"), self.file("Lists/Sky/2026-12-01/x.part.mp4"),
            self.file("Lists/Sky/2026-12-01/a.edit-5.mp4"),
        ]
        mine = self.file("my video.mp4", self.base)
        in_root = self.file("holiday.mp4")
        found = cleanup.find_cache(str(self.root), [clip])
        self.assertEqual(found, sorted(junk))
        self.assertEqual(cleanup.remove_cache(str(self.root), found), (5, 0))
        for path in (used_source, used_thumb, mine, in_root, Path(clip["file_path"])):
            self.assertTrue(path.exists(), path)
        self.assertEqual(list((self.root / ".streamix_buffer").iterdir()), [])

    def test_old_recordings(self):
        old_source = self.file(".sources/old.ts")
        new_source = self.file(".sources/new.ts")
        user_video = self.file("stream.mp4", self.base)
        clips = [
            self.clip("old", "2026-11-01", old_source),
            self.clip("new", "2026-12-01", new_source),
            self.clip("local", "2026-11-01", user_video, owned=False),
        ]
        find = lambda days, c, s: {
            p.name for p in cleanup.old_recordings(
                str(self.root), clips, days, date(2026, 12, 2), c, s)
        }
        self.assertEqual(find(7, False, True), {"old.ts"})
        self.assertEqual(find(7, True, False), {"old.mp4", "local.mp4", "old.ts"})
        self.assertEqual(find(0, True, True),
                         {"old.mp4", "new.mp4", "local.mp4", "old.ts", "new.ts"})
        self.assertEqual(find(7, False, False), set())

    def test_shared_source_stays_while_a_clip_needs_it(self):
        source = self.file(".sources/shared.ts")
        clips = [self.clip("a", "2026-11-01", source), self.clip("b", "2026-12-01", source)]
        found = cleanup.old_recordings(str(self.root), clips, 7, date(2026, 12, 2), True, True)
        self.assertEqual([p.name for p in found], ["a.mp4"])

    def test_no_folder_selected(self):
        self.assertEqual(cleanup.find_cache("", []), [])
        self.assertEqual(cleanup.old_recordings("", [], 0, date(2026, 12, 2), True, True), [])

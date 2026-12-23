"""Доступ с телефона: код и ключи, защита сервера и действия с клипами из настоящих запросов."""

import hashlib
import hmac
import http.client
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from streamix.clips import timeline
from streamix.clips.presets import PresetManager
from streamix.core.database import Database, NewClip
from streamix.core.environment import find_tool
from streamix.media.probe import probe
from streamix.core.settings import SettingsManager
from streamix.phone import server
from streamix.phone.access import CODE_ATTEMPTS, Access
from streamix.ui.pages.library import LibraryPage
from streamix.ui.phone_link import PhoneService


class AccessTests(unittest.TestCase):
    def test_code_works_once_and_the_key_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            access = Access(Path(temp))
            code = access.new_code()
            token = access.pair(code, "Android")
            self.assertRaises(ValueError, access.pair, code, "второй")
            again = Access(Path(temp))
            self.assertTrue(again.allowed(token))
            self.assertFalse(again.allowed(token + "x"))
            self.assertNotIn(token, again.path.read_text(encoding="utf-8"))  # только отпечаток
            again.forget(again.phones[0]["id"])
            self.assertFalse(Access(Path(temp)).allowed(token))

    def test_code_cannot_be_guessed_and_expires(self):
        with tempfile.TemporaryDirectory() as temp:
            access = Access(Path(temp))
            code = access.new_code()
            wrong = "000000" if code != "000000" else "111111"
            for _ in range(CODE_ATTEMPTS):
                self.assertRaises(ValueError, access.pair, wrong, "x")
            self.assertRaises(ValueError, access.pair, code, "x")  # код сгорел
            code = access.new_code()
            with mock.patch("streamix.phone.access.time.monotonic",
                            return_value=time.monotonic() + 301):
                self.assertRaises(ValueError, access.pair, code, "x")
            self.assertEqual(access.phones, [])

    def test_only_home_addresses_and_ranges(self):
        self.assertTrue(server.is_home_address("192.168.1.20"))
        self.assertFalse(server.is_home_address("8.8.8.8"))
        self.assertTrue(server.is_safe_host("192.168.1.20:8765"))
        self.assertFalse(server.is_safe_host("evil.example:8765"))
        self.assertEqual(server.parse_range("bytes=2-5", 10), (2, 5))
        self.assertEqual(server.parse_range("bytes=4-", 10), (4, 9))
        self.assertEqual(server.parse_range("bytes=-3", 10), (7, 9))
        self.assertIsNone(server.parse_range("bytes=20-", 10))
        self.assertIsNone(server.parse_range("bytes=-", 10))


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = Database(self.root / "db.sqlite")
        self.addCleanup(self.database.close)
        self.ids = []
        for number in range(3):
            path = self.root / f"{number}.mp4"
            path.write_bytes(b"0123456789")
            self.ids.append(self.database.add_clip(NewClip(
                streamer="Sky", title=f"Клип {number}", file_path=str(path),
                stream_date="2026-12-01", duration=20, size_bytes=10, score=90,
                event_start=1, event_end=2)))
        self.page = LibraryPage(self.database, SettingsManager(self.root / "s.json"),
                                PresetManager(self.root / "p.json"))
        self.service = PhoneService(self.database, self.page, host="127.0.0.1", discovery_port=0)
        self.addCleanup(self.service.stop)
        self.cookie = ""
        code = self.service.access.new_code()
        self.service.start()
        status, headers, _ = self.request("POST", "/api/pair", {"code": code, "name": "Тест"})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";")[0]

    def request(self, method, path, body=None, headers=None):
        """Запрос из другого потока, как с телефона; главный поток в это время обслуживает окно."""
        result = []

        def run():
            connection = http.client.HTTPConnection("127.0.0.1", self.service.server.port,
                                                    timeout=20)
            sent = {"Cookie": self.cookie, **({"X-Streamix": "1"} if method == "POST" else {}),
                    **(headers or {})}
            try:
                data = body if body is None or isinstance(body, bytes) else json.dumps(body)
                connection.request(method, path, data, sent)
                response = connection.getresponse()
                result.append((response.status, dict(response.getheaders()), response.read()))
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.time() + 25
        while thread.is_alive():
            self.assertLess(time.time(), deadline)
            self.app.processEvents()
            time.sleep(0.005)
        return result[0]

    def clips(self):
        status, _, body = self.request("GET", "/api/clips")
        self.assertEqual(status, 200)
        return {c["id"]: c for c in json.loads(body)["clips"]}

    def editable_clip(self) -> int:
        """Клип с настоящим исходником: 8 секунд, сам клип — с 2-й по 6-ю."""
        ffmpeg = str(find_tool("ffmpeg", ""))
        source, clip = self.root / "source.mp4", self.root / "edit.mp4"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                        "-f", "lavfi", "-i", "sine", "-t", "8", "-pix_fmt", "yuv420p",
                        "-shortest", str(source)], check=True)
        clip.write_bytes(b"old")
        return self.database.add_clip(NewClip(
            streamer="Sky", title="edit", file_path=str(clip), stream_date="2026-12-01",
            duration=4, size_bytes=3, score=50, event_start=3, event_end=4,
            source_path=str(source), source_start=2, source_duration=4))

    def wait_save(self) -> dict:
        deadline = time.time() + 90
        while True:
            state = json.loads(self.request("GET", "/api/edit/status")[2])
            if not state["busy"]:
                return state
            self.assertLess(time.time(), deadline)
            time.sleep(0.2)

    def test_editor_draws_the_frame_and_saves_on_the_computer(self):
        clip_id = self.editable_clip()
        data = json.loads(self.request("GET", f"/api/edit/{clip_id}")[2])
        self.assertEqual((data["start"][0], data["end"][1]), (-2.0, 2.0))  # до краёв исходника

        picture = QImage(64, 64, QImage.Format.Format_RGB32)
        picture.fill(QColor("#ff0000"))
        raw = QByteArray()
        buffer = QBuffer(raw)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        picture.save(buffer, "PNG")
        status, _, body = self.request("POST", "/api/edit/picture", bytes(raw))
        self.assertEqual(status, 200, body)
        values = {**data["values"], "mode": "game_cam", "cam_on_top": True, "title": "Привет",
                  "picture_file": json.loads(body)["picture_file"],
                  "start_shift": -1, "end_shift": 1, "moment": 1}

        status, headers, body = self.request("POST", "/api/edit/frame",
                                             {"id": clip_id, "values": values})
        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"), body)
        frame = QImage.fromData(body)
        self.assertEqual((frame.width(), frame.height()), (540, 960))
        self.assertGreater(frame.pixelColor(20, 20).red(), 200)   # картинка на месте вебки
        self.assertLess(frame.pixelColor(20, 20).green(), 60)

        banner = self.root / "banner.png"
        picture.save(str(banner))
        self.page.settings.update(banner_path=str(banner))
        status, _, body = self.request("POST", "/api/edit/frame",
                                       {"id": clip_id, "values": {**values, "banner": True}})
        self.assertEqual(status, 200, body)
        self.assertNotEqual(QImage.fromData(body), frame)  # баннер виден на кадре

        self.assertEqual(self.request("POST", "/api/edit/save",
                                      {"id": clip_id, "values": values, "copy": True})[0], 200)
        state = self.wait_save()
        self.assertTrue(state["message"].startswith("Готово"), state)
        copy = self.database.get_clip(state["done"])
        self.assertNotEqual(state["done"], clip_id)
        self.assertEqual((copy["source_start"], copy["source_duration"]), (1.0, 6.0))
        info = probe(str(find_tool("ffprobe", "")), Path(copy["file_path"]))
        self.assertAlmostEqual(info.duration, 6.0, delta=0.2)
        self.assertEqual(Path(self.database.get_clip(clip_id)["file_path"]).read_bytes(), b"old")
        again = json.loads(self.request("GET", f"/api/edit/{state['done']}")[2])
        self.assertEqual(again["values"]["title"], "Привет")
        self.assertTrue(again["values"]["picture"])

    def test_editor_keeps_cuts_made_on_the_computer(self):
        clip_id = self.editable_clip()
        clip = self.database.get_clip(clip_id)
        path = timeline.project_path(self.database.path.parent, clip_id)
        preset = json.loads(self.request("GET", f"/api/edit/{clip_id}")[2])["values"]
        timeline.save_project(path, {
            "source": clip["source_path"], "base": [2.0, 4.0], "segments": [[2, 3], [5, 6]],
            "removed": [[3, 5]], "preset": {"mode": preset["mode"]}, "layers": [],
            "banner": False, "pause": 1.5})
        self.assertEqual(self.request("POST", "/api/edit/save", {
            "id": clip_id, "values": {"end_shift": 1}, "copy": False})[0], 200)
        state = self.wait_save()
        self.assertTrue(state["message"].startswith("Готово"), state)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["segments"], [[2.0, 3.0], [5.0, 7.0]])
        self.assertEqual(self.database.get_clip(clip_id)["duration"], 3.0)

    def test_editor_refuses_what_it_cannot_edit(self):
        status, _, body = self.request("GET", f"/api/edit/{self.ids[0]}")  # без исходника
        self.assertEqual(status, 400, body)
        self.assertEqual(self.request("POST", "/api/edit/picture", b"not a picture")[0], 400)
        clip_id = self.editable_clip()
        self.assertEqual(self.request("POST", "/api/edit/save", {
            "id": clip_id, "values": {"picture_file": "../../db.sqlite"}})[0], 400)

    def test_page_learns_that_the_program_was_updated(self):
        build = json.loads(self.request("GET", "/api/clips")[2])["build"]
        self.assertEqual(build, self.service.server.build)
        self.assertTrue(build)

    def test_strangers_see_only_the_page(self):
        self.cookie = ""
        self.assertEqual(self.request("POST", "/api/edit/picture", b"x")[0], 401)
        for path in ("/api/clips", "/api/tiktok", f"/video/{self.ids[0]}", "/api/edit/1"):
            self.assertEqual(self.request("GET", path)[0], 401, path)
        self.assertEqual(self.request("POST", "/api/delete", {"ids": self.ids})[0], 401)
        for path in ("/", "/app.js", "/errors.js", "/editor.js", "/app.css", "/theme.css", "/icon.png", "/manifest.json"):
            self.assertEqual(self.request("GET", path)[0], 200, path)
        self.assertEqual(self.request("GET", "/../access.py")[0], 401)
        self.assertEqual(len(self.database.existing_clips()), 3)

    def test_foreign_pages_cannot_act(self):
        body = {"ids": self.ids}
        self.assertEqual(self.request("POST", "/api/delete", body, {"X-Streamix": "0"})[0], 400)
        self.assertEqual(self.request("GET", "/api/clips",
                                      headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(len(self.database.existing_clips()), 3)

    def test_list_video_rating_rename_and_delete(self):
        first, second, third = self.ids
        self.assertEqual(self.clips()[first]["title"], "Клип 0")
        status, headers, body = self.request("GET", f"/video/{first}",
                                             headers={"Range": "bytes=2-5"})
        self.assertEqual((status, body, headers["Content-Range"]), (206, b"2345", "bytes 2-5/10"))
        self.assertEqual(self.request("GET", f"/video/{first}")[2], b"0123456789")

        rating = {"ids": [first, second], "liked": False, "reasons": ["silent", "чушь"]}
        self.assertEqual(self.request("POST", "/api/rate", rating)[0], 200)
        self.assertEqual(self.database.feedback(second), (False, ("silent",)))
        self.assertIs(self.clips()[first]["liked"], False)

        renamed = {"id": first, "title": "С телефона"}
        self.assertEqual(self.request("POST", "/api/rename", renamed)[0], 200)
        self.assertTrue((self.root / "С телефона.mp4").exists())
        status, _, body = self.request("POST", "/api/rename", {"id": first, "title": "a/b"})
        self.assertEqual(status, 400)
        self.assertIn("Имя", json.loads(body)["error"])

        with mock.patch("streamix.ui.pages.library.QFile.moveToTrash",
                        side_effect=lambda p: Path(p).unlink() or True):
            self.assertEqual(self.request("POST", "/api/delete", {"ids": [third]})[0], 200)
        self.assertNotIn(third, self.clips())
        self.assertEqual(self.request("POST", "/api/delete", {"ids": [third]})[0], 400)

    def test_send_to_tiktok_uses_the_program(self):
        status, _, body = self.request("POST", "/api/tiktok", {"id": self.ids[0], "account": "a"})
        self.assertEqual(status, 400)  # аккаунтов нет
        with mock.patch("streamix.ui.phone_link.tiktok.names", return_value={"a": "Канал"}), \
                mock.patch("streamix.ui.phone_link.tiktok.remember"), \
                mock.patch.object(self.page, "_start_upload") as upload:
            status = self.request("POST", "/api/tiktok", {"id": self.ids[0], "account": "a"})[0]
        self.assertEqual(status, 200)
        self.assertEqual(upload.call_args.args[1:], (self.root / "0.mp4", None, "a"))

    def test_app_finds_the_computer_and_checks_it(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as phone:
            phone.settimeout(5)
            phone.sendto(server.QUESTION, ("127.0.0.1", self.service.server.discovery.port))
            self.assertEqual(phone.recv(64).decode(), f"STREAMIX {self.service.server.port}")
        token, self.cookie = self.cookie.split("=", 1)[1], ""  # ключ по сети не передаётся
        status, _, body = self.request("GET", "/api/hello?nonce=abc123")
        key = hashlib.sha256(token.encode()).hexdigest().encode()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["proofs"],
                         [hmac.new(key, b"abc123", hashlib.sha256).hexdigest()])

    def test_forgotten_phone_is_told_and_later_nothing_listens(self):
        self.service.forget(self.service.access.phones[0]["id"])
        self.assertEqual(self.request("GET", "/api/clips")[0], 401)  # телефон узнаёт и выходит
        again = PhoneService(self.database, self.page, host="127.0.0.1", discovery_port=0)
        self.addCleanup(again.stop)
        again.update()  # следующий запуск программы
        self.assertIsNone(again.server)


if __name__ == "__main__":
    unittest.main()

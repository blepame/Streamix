import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from streamix.sources import tiktok
from streamix.ui.tiktok_panel import TikTokPanel

app = QApplication.instance() or QApplication([])


def answers(*items, seen=None):
    """Подмена сети: по ответу на запрос."""
    queue = list(items)

    def opener(request):
        if seen is not None:
            seen.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return io.BytesIO(json.dumps(item).encode())
    return opener


TOKEN = {"access_token": "a1", "refresh_token": "r1", "expires_in": 7200}
OK = {"code": "ok"}


class TikTokTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def keys(self, **extra):
        tiktok.save(self.folder, {"client_key": "KEY123", "client_secret": "SECRET456", **extra})

    def test_secrets_are_encrypted_on_disk(self):
        self.keys()
        raw = (self.folder / tiktok.FILE).read_bytes()
        self.assertNotIn(b"SECRET456", raw)
        self.assertEqual(tiktok.load(self.folder)["client_secret"], "SECRET456")
        tiktok.save(self.folder, {})
        self.assertFalse((self.folder / tiktok.FILE).exists())

    def test_login_through_local_callback(self):
        self.keys()
        seen, opened = [], []

        def browser(url):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            opened.append(query)

            def answer():
                for state in ("чужой", query["state"]):
                    target = query["redirect_uri"] + "?" + urllib.parse.urlencode(
                        {"code": "c1", "state": state})
                    try:
                        urllib.request.urlopen(target, timeout=5).read()
                    except urllib.error.HTTPError:
                        pass
            threading.Thread(target=answer, daemon=True).start()

        opener = answers(TOKEN, {"data": {"user": {"display_name": "Имя"}}, "error": OK}, seen=seen)
        name = tiktok.connect(self.folder, threading.Event(), opener, browser, seconds=20)
        self.assertEqual(name, "Имя")
        self.assertEqual(opened[0]["scope"], "user.info.basic,video.upload")
        self.assertEqual(len(opened[0]["code_challenge"]), 64)  # hex
        sent = dict(urllib.parse.parse_qsl(seen[0].data.decode()))
        self.assertEqual(sent["redirect_uri"], opened[0]["redirect_uri"])
        self.assertEqual(sent["code"], "c1")
        self.assertTrue(tiktok.connected(tiktok.load(self.folder)))

    def test_login_can_be_cancelled(self):
        self.keys()
        cancel = threading.Event()
        with self.assertRaises(tiktok.TikTokError):
            tiktok.connect(self.folder, cancel, answers(), lambda _: cancel.set(), seconds=20)

    def test_expired_token_is_refreshed_and_saved(self):
        self.keys(access_token="old", refresh_token="r0", expires_at=0)
        new = {**TOKEN, "refresh_token": "r2"}
        self.assertEqual(tiktok.access_token(self.folder, answers(new)), "a1")
        self.assertEqual(tiktok.accounts(tiktok.load(self.folder))[0]["refresh_token"], "r2")

    def test_upload_to_inbox(self):
        self.keys(access_token="a1", refresh_token="r1", expires_at=4e10)
        video = self.folder / "clip.mp4"
        video.write_bytes(b"0123456789")
        seen, done = [], []
        opener = answers(
            {"data": {"publish_id": "p", "upload_url": "https://upload.example/x"}, "error": OK},
            {}, {"data": {"status": "SEND_TO_USER_INBOX"}, "error": OK}, seen=seen,
        )
        self.assertIn("Входящих", tiktok.upload_draft(
            self.folder, video, opener, lambda _: None, done.append))
        self.assertEqual(seen[1].get_method(), "PUT")
        self.assertEqual(seen[1].get_header("Content-range"), "bytes 0-9/10")
        self.assertEqual(seen[1].data.read(), b"0123456789")
        self.assertEqual(done, [100, 99])

    def test_api_error_is_explained(self):
        self.keys(access_token="a1", refresh_token="r1", expires_at=4e10)
        video = self.folder / "clip.mp4"
        video.write_bytes(b"x")
        body = json.dumps({"error": {"code": "spam_risk_too_many_pending_share"}}).encode()
        error = urllib.error.HTTPError("u", 403, "no", {}, io.BytesIO(body))
        with self.assertRaisesRegex(tiktok.TikTokError, "черновиков"):
            tiktok.upload_draft(self.folder, video, answers(error), lambda _: None)

    def test_chunks_cover_the_file(self):
        mb = 1024 ** 2
        self.assertEqual(tiktok.chunks(64 * mb), [(0, 64 * mb - 1)])
        parts = tiktok.chunks(100 * mb + 5)
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[-1][1], 100 * mb + 4)
        self.assertTrue(all(a[1] + 1 == b[0] for a, b in zip(parts, parts[1:])))

    def test_panel_saves_keys(self):
        panel = TikTokPanel(self.folder)
        self.assertFalse(panel.connect_button.isEnabled())
        panel.key.setText("KEY123")
        panel.save_keys()
        self.assertFalse((self.folder / tiktok.FILE).exists())
        panel.secret.setText("SECRET456")
        panel.save_keys()
        self.assertTrue(panel.connect_button.isEnabled())
        self.assertEqual(panel.secret.text(), "")

    def login(self, open_id, name):
        """Вход под аккаунтом: подмена браузера и сети."""
        def browser(url):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            target = query["redirect_uri"] + "?" + urllib.parse.urlencode(
                {"code": "c", "state": query["state"]})
            threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=5).read(),
                             daemon=True).start()

        user = {"data": {"user": {"open_id": open_id, "display_name": name}}, "error": OK}
        token = {**TOKEN, "access_token": f"a-{open_id}", "refresh_token": f"r-{open_id}"}
        return tiktok.connect(self.folder, threading.Event(), answers(token, user), browser,
                              seconds=20)

    def test_several_accounts(self):
        self.keys()
        self.assertEqual(self.login("o1", "Первый"), "Первый")
        self.assertEqual(self.login("o2", "Второй"), "Второй")
        self.login("o1", "Первый")  # повторный вход не дублирует аккаунт
        data = tiktok.load(self.folder)
        self.assertEqual(tiktok.names(data), {"o2": "Второй", "o1": "Первый"})
        self.assertEqual(data["last"], "o1")
        self.assertEqual(tiktok.pick(data)["id"], "o1")
        self.assertEqual(tiktok.pick(data, "o2")["id"], "o2")
        tiktok.remember(self.folder, "o2")
        self.assertEqual(tiktok.pick(tiktok.load(self.folder))["id"], "o2")
        tiktok.remember(self.folder, "нет такого")
        self.assertEqual(tiktok.load(self.folder)["last"], "o2")

    def test_upload_goes_to_the_chosen_account(self):
        self.keys()
        self.login("o1", "Первый")
        self.login("o2", "Второй")
        video = self.folder / "clip.mp4"
        video.write_bytes(b"0123456789")
        for chosen in ("o1", "o2"):
            seen = []
            opener = answers(
                {"data": {"publish_id": "p", "upload_url": "https://upload.example/x"}, "error": OK},
                {}, {"data": {"status": "SEND_TO_USER_INBOX"}, "error": OK}, seen=seen)
            tiktok.upload_draft(self.folder, video, opener, lambda _: None, account_id=chosen)
            self.assertEqual(seen[0].get_header("Authorization"), f"Bearer a-{chosen}")

    def test_disconnect_one_account_keeps_the_other(self):
        self.keys()
        self.login("o1", "Первый")
        self.login("o2", "Второй")
        seen = []
        tiktok.disconnect(self.folder, answers({}, seen=seen), "o2")
        self.assertIn("a-o2", seen[0].data.decode())  # отозван именно этот токен
        data = tiktok.load(self.folder)
        self.assertEqual(list(tiktok.names(data)), ["o1"])
        self.assertEqual(data["last"], "o1")
        self.assertEqual(data["client_key"], "KEY123")
        tiktok.disconnect(self.folder, answers({}), "")
        self.assertFalse(tiktok.connected(tiktok.load(self.folder)))
        self.assertEqual(tiktok.load(self.folder)["client_secret"], "SECRET456")

    def test_old_single_account_file_is_migrated(self):
        self.keys(access_token="a1", refresh_token="r1", expires_at=4e10, name="Старый")
        data = tiktok.load(self.folder)
        self.assertEqual(tiktok.names(data), {"legacy": "Старый"})
        self.assertEqual(tiktok.access_token(self.folder, answers()), "a1")
        self.assertEqual(tiktok.names({"accounts": [
            {"id": "a", "name": "Ник", "refresh_token": "x"},
            {"id": "b", "name": "Ник", "refresh_token": "y"}]}), {"a": "Ник", "b": "Ник (2)"})

    def test_panel_lists_and_disconnects_accounts(self):
        self.keys()
        self.login("o1", "Первый")
        self.login("o2", "Второй")
        panel = TikTokPanel(self.folder)
        self.assertEqual([panel.accounts.itemText(i) for i in range(panel.accounts.count())],
                         ["Первый", "Второй"])
        self.assertTrue(panel.connect_button.isEnabled())
        self.assertEqual(panel.connect_button.text(), "Подключить ещё аккаунт")
        self.assertTrue(panel.disconnect_button.isEnabled())

    def slow_upload(self):
        """Отправка, при которой TikTok за отведённую минуту черновик не доставил."""
        self.keys(access_token="a1", refresh_token="r1", expires_at=4e10)
        video = self.folder / "clip.mp4"
        video.write_bytes(b"0123456789")
        processing = {"data": {"status": "PROCESSING_UPLOAD"}, "error": OK}
        opener = answers(
            {"data": {"publish_id": "p", "upload_url": "https://upload.example/x"}, "error": OK},
            {}, OSError("обрыв связи"), *[processing] * 19)
        return tiktok.upload_draft(self.folder, video, opener, lambda _: None)

    def test_slow_draft_is_followed_until_it_arrives(self):
        # обрыв связи после передачи файла не выдаётся за неудачную отправку
        self.assertIn("проверит сама", self.slow_upload())
        self.assertEqual(tiktok.sent_today(self.folder, "legacy"), 1)
        self.assertEqual(len(tiktok.waiting(self.folder)), 1)
        processing = {"data": {"status": "PROCESSING_UPLOAD"}, "error": OK}
        self.assertEqual(tiktok.check_waiting(self.folder, answers(processing)), [])
        done = {"data": {"status": "SEND_TO_USER_INBOX"}, "error": OK}
        settled = tiktok.check_waiting(self.folder, answers(done))
        self.assertEqual([(r["name"], r["status"]) for r in settled],
                         [("clip", "SEND_TO_USER_INBOX")])
        self.assertEqual(tiktok.waiting(self.folder), [])
        self.assertEqual(tiktok.sent_today(self.folder, "legacy"), 1)

    def test_rejected_and_old_drafts_leave_the_count(self):
        self.slow_upload()
        failed = {"data": {"status": "FAILED", "fail_reason": "internal"}, "error": OK}
        self.assertEqual(tiktok.check_waiting(self.folder, answers(failed))[0]["reason"],
                         "internal")
        self.assertEqual(tiktok.sent_today(self.folder, "legacy"), 0)
        tiktok._record(self.folder, "old", account="legacy", status="PROCESSING_UPLOAD",
                       sent=time.time() - tiktok.DAY - 1)
        self.assertEqual(tiktok.sent_today(self.folder, "legacy"), 0)
        self.assertEqual(len(tiktok.waiting(self.folder)), 1)  # ждать ещё можно
        tiktok.disconnect(self.folder, answers({}))
        self.assertEqual(tiktok.check_waiting(self.folder, answers()), [])


if __name__ == "__main__":
    unittest.main()

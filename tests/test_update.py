"""Обновление из релизов GitHub. Сеть не используется, установщик не запускается."""

import hashlib
import importlib.util
import io
import json
import os
import ssl
import tempfile
import threading
import time
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path
from unittest import mock

from streamix.core import update

HAS_QT = importlib.util.find_spec("PySide6") is not None
DATA = b"installer" * 1000
URL = update.DOWNLOAD_PREFIX + "v9.0.0/StreamixSetup.exe"


def release_json(**asset):
    values = {"name": "StreamixSetup.exe", "size": len(DATA), "browser_download_url": URL,
              "digest": "sha256:" + hashlib.sha256(DATA).hexdigest(), **asset}
    return json.dumps({"tag_name": "v9.0.0", "body": "Новое", "assets": [values]}).encode()


def opener(data):
    return lambda url: io.BytesIO(data)


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.release = update.latest_release(opener(release_json()))

    def test_versions(self):
        self.assertTrue(update.is_newer("v0.4.10", "0.4.9"))
        self.assertTrue(update.is_newer("0.5.1", "0.4.9"))
        for other in ("0.4.2", "0.4.1", "beta", ""):
            self.assertFalse(update.is_newer(other, "0.4.2"), other)

    def test_release_must_be_complete_and_from_our_repository(self):
        self.assertEqual((self.release.version, self.release.notes), ("9.0.0", "Новое"))
        for bad in ({"digest": None}, {"digest": "md5:abc"}, {"size": 0},
                    {"browser_download_url": "https://example.com/StreamixSetup.exe"},
                    {"name": "other.exe"}):
            with self.assertRaises(update.UpdateError, msg=bad):
                update.latest_release(opener(release_json(**bad)))

        def offline(url):
            raise OSError("нет сети")

        with self.assertRaises(update.UpdateError):
            update.latest_release(offline)

    def test_certificate_error_is_named(self):
        def untrusted(url):
            raise urllib.error.URLError(ssl.SSLCertVerificationError("unable to get issuer"))

        for call in (
            lambda: update.latest_release(untrusted),
            lambda: update.download(self.release, self.folder, threading.Event(), opener=untrusted),
        ):
            with self.assertRaisesRegex(update.UpdateError, "сертификат"):
                call()

    def test_windows_checks_the_certificate(self):
        import truststore

        with mock.patch("urllib.request.urlopen") as urlopen:
            update.open_url(update.LATEST_URL)
        context = urlopen.call_args.kwargs["context"]
        self.assertIsInstance(context, truststore.SSLContext)
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))

    def test_download_is_verified(self):
        parts = []
        path = update.download(
            self.release, self.folder, threading.Event(), parts.append, opener(DATA)
        )
        self.assertEqual((path.read_bytes(), parts[-1]), (DATA, 1.0))
        for data in (DATA[:-1], DATA + b"x", b"y" * len(DATA)):
            with self.assertRaises(update.UpdateError):
                update.download(self.release, self.folder, threading.Event(), opener=opener(data))
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancelled_download_leaves_nothing(self):
        cancel = threading.Event()
        cancel.set()
        self.assertIsNone(update.download(self.release, self.folder, cancel, opener=opener(DATA)))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_installer_is_told_to_restart_the_program(self):
        command = update.install_command(Path("setup.exe"))
        self.assertIn("/UPDATE", command)
        self.assertIn("/SILENT", command)
        self.assertFalse(update.installed())  # запуск из исходников не обновляется


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class UpdaterWindowTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QWidget

        from streamix.ui.updater import Updater

        self.app = QApplication.instance() or QApplication([])
        self.window = QWidget()
        self.window.show()
        self.addCleanup(self.window.close)
        self.working = False
        self.updater = Updater(self.window, lambda: self.working)
        self.updater.can_install = True  # как в установленной программе
        self.states = []
        self.updater.status.connect(lambda kind, version: self.states.append((kind, version)))
        self.messages, self.told, self.installed, self.asked = [], [], [], []
        self.updater.message.connect(self.messages.append)
        self.updater._tell = self.told.append
        self.updater._ask = lambda release: self.asked.append(release.version) or self.answer
        self.answer = True
        self.release = update.latest_release(opener(release_json()))
        self.found = self.release
        for patch in (
            mock.patch.object(update, "latest_release", lambda: self.found),
            mock.patch.object(update, "download", lambda *args: Path("setup.exe")),
            mock.patch.object(update, "install", self.installed.append),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def run_check(self, manual=False):
        self.updater.check(manual)
        started = time.time()
        while self.updater._task or self.updater._dialog:
            self.assertLess(time.time() - started, 10)
            self.app.processEvents()
            time.sleep(0.01)

    def test_accepted_update_installs_and_closes_the_window(self):
        self.run_check()
        self.assertEqual(self.installed, [Path("setup.exe")])
        self.assertFalse(self.window.isVisible())

    def test_later_installs_nothing(self):
        self.answer = False
        self.run_check()
        self.assertEqual((self.asked, self.installed), (["9.0.0"], []))
        self.assertTrue(self.window.isVisible())

    def test_button_updates_after_later(self):
        self.answer = False
        self.run_check()
        self.assertEqual(self.states[-1], ("available", "9.0.0"))
        self.answer = True
        self.updater.update_now()
        started = time.time()
        while not self.installed:
            self.assertLess(time.time() - started, 10)
            self.app.processEvents()

    def test_sidebar_shows_state(self):
        from streamix import __version__
        from streamix.ui.version_box import VersionBox

        box = VersionBox(can_install=True)
        self.assertIn(f"v{__version__}", box.version.text())
        self.assertTrue(box.button.isHidden())
        box.show_state("available", "9.0.0")
        self.assertEqual(box.state.text(), "Вышла новая версия v9.0.0")
        self.assertFalse(box.button.isHidden())
        box.show_state("latest")
        self.assertTrue(box.button.isHidden())
        source = VersionBox(can_install=False)
        source.show_state("available", "9.0.0")
        self.assertTrue(source.button.isHidden())

    def test_no_update_during_analysis(self):
        self.working = True
        self.run_check()
        self.assertEqual(self.installed, [])
        self.assertIn("дождитесь", self.told[0])

    def test_same_version_is_only_reported(self):
        from streamix import __version__

        self.found = replace(self.release, version=__version__)
        self.run_check(manual=True)
        self.assertEqual((self.asked, self.installed), ([], []))
        self.assertIn("последняя", self.messages[-1])


if __name__ == "__main__":
    unittest.main()

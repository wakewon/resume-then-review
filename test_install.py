"""Installer compatibility tests. All generated files stay in a temporary directory."""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

import install


class Launchers(unittest.TestCase):
    def test_old_home_keeps_windows_drive_and_unc_paths(self):
        for home in (r"C:\Users\Alice\My State", r"\\server\shared\状态目录", "C:\\"):
            with self.subTest(home=home):
                old = f'@"C:\\Python\\python.exe" -E -s "C:\\app\\watch.py" --home "{home}" %*\r\n'
                self.assertEqual(install.old_home(old), pathlib.Path(home))

    def test_legacy_shell_home_still_expands(self):
        with mock.patch.dict(os.environ, {"HOME": str(pathlib.Path.home())}):
            before = 'exec python watch.py --home "$HOME/.local/state/session-watch" "$@"\n'
            self.assertEqual(install.old_home(before), pathlib.Path.home() / ".local/state/session-watch")

    def test_windows_starter_round_trip(self):
        for home in (r"C:\Users\Alice\.local\state", r"\\server\共享目录\状态 %APPDATA% !"):
            with self.subTest(home=home), tempfile.TemporaryDirectory() as base:
                text = install.windows_starter(r"C:\Program Files\Python\python.exe", r"C:\tools\watch.py", home)
                file = pathlib.Path(base) / "session-watch.cmd"
                install.write(file, text, 0o700)
                self.assertEqual(file.read_bytes(), text.encode("utf-8"))
                self.assertNotIn("\r\r\n", text)
                self.assertIn(' -X utf8 "C:\\tools\\watch.py" --home ', text)
                self.assertIn(" %*\r\n", text)
                self.assertEqual(install.old_home(file.read_text(encoding="utf-8")), pathlib.Path(home))
                if home.isascii():
                    self.assertNotIn("chcp", text)
                else:
                    self.assertIn("%%APPDATA%%", text)
                    self.assertIn("chcp 65001", text)
                    self.assertIn("chcp %_rtrcp%", text)

# SPDX-License-Identifier: GPL-3.0-only
"""Bridge tests against the installed BedrockOnLinux, in throwaway folders.

    python3 -m unittest discover tests
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from mclauncher import paths  # noqa: E402

BOL = paths.find_bol({})
MANIFEST = ('<Package><Identity Name="Microsoft.{name}" Publisher="x" '
            'Version="{version}"/></Package>')


@unittest.skipIf(BOL is None, "BedrockOnLinux is not installed")
class BridgeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.bol_home = self.tmp / "bol"
        self.imported = self.tmp / "share/mclauncher-linux/imported"

    def run_bridge(self, *args, code=0):
        env = {**os.environ, "BOL_HOME": str(self.bol_home),
               "XDG_DATA_HOME": str(self.tmp / "share")}
        done = subprocess.run(
            [sys.executable, str(REPO / "mclauncher/bridge.py"), str(BOL),
             *map(str, args)], env=env, capture_output=True, text=True,
            timeout=120)
        events = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(done.returncode, code, (events, done.stderr))
        return events

    def make_game(self, folder, version="1.26.7101.0", name="MinecraftUWP",
                  exe=b"MZ game", config=True):
        folder.mkdir(parents=True)
        (folder / "Minecraft.Windows.exe").write_bytes(exe)
        (folder / "appxmanifest.xml").write_text(
            MANIFEST.format(name=name, version=version))
        if config:
            (folder / "MicrosoftGame.Config").write_text("<Game/>")
        (folder / "data").mkdir()
        (folder / "data/pack.bin").write_bytes(b"x" * 5000)
        return folder

    def test_import_folder_and_remove(self):
        source = self.make_game(self.tmp / "in/nested/game")
        self.run_bridge("import", self.tmp / "in")
        game = self.imported / "1.26.71.1"
        self.assertEqual((game / "data/pack.bin").read_bytes(), b"x" * 5000)
        meta = json.loads((game / ".mclauncher-import.json").read_text())
        self.assertEqual((meta["version"], meta["edition"]),
                         ("1.26.71.1", "release"))
        self.run_bridge("import", source)
        self.assertTrue((self.imported / "1.26.71.1-2").is_dir())
        self.assertFalse((self.imported / ".staging").exists())

        self.run_bridge("remove", game)
        self.assertFalse(game.exists())
        self.assertTrue((self.imported / "1.26.71.1-2").is_dir())
        self.assertTrue((source / "Minecraft.Windows.exe").is_file())

    def test_remove_clears_the_selection(self):
        self.run_bridge("import", self.make_game(self.tmp / "game"))
        game = self.imported / "1.26.71.1"
        self.bol_home.mkdir(exist_ok=True)
        settings = self.bol_home / "settings.json"
        settings.write_text(json.dumps({"game_dir": str(game), "keep": 1}))
        (self.bol_home / "content").symlink_to(game)
        self.run_bridge("remove", game)
        saved = json.loads(settings.read_text())
        self.assertNotIn("game_dir", saved)
        self.assertEqual(saved["keep"], 1)
        self.assertFalse((self.bol_home / "content").is_symlink())

    def test_import_preview_zip(self):
        self.make_game(self.tmp / "z/Game", name="MinecraftWindowsBeta",
                       version="1.27.22.0")
        archive = self.tmp / "game.zip"
        with zipfile.ZipFile(archive, "w") as out:
            for path in (self.tmp / "z").rglob("*"):
                out.write(path, path.relative_to(self.tmp / "z"))
            out.writestr("Other/readme.txt", "not part of the game")
        self.run_bridge("import", archive)
        game, = self.imported.iterdir()
        self.assertTrue((game / "data/pack.bin").is_file())
        self.assertFalse((game / "Other").exists())
        meta = json.loads((game / ".mclauncher-import.json").read_text())
        self.assertEqual(meta["edition"], "preview")

    def test_assertions_are_switched_off_in_the_copy_only(self):
        trap = bytes.fromhex("4883ec28e80102030484c07401cc4883c428c3")
        for count, changed in ((1, True), (2, False)):
            exe = b"MZ" + b"\x90" * 50 + trap * count
            source = self.make_game(self.tmp / f"trap{count}", exe=exe)
            (source / "Minecraft.Windows.exe").chmod(0o444)
            self.run_bridge("import", source)
            game = max(self.imported.iterdir(), key=lambda p: len(p.name))
            copy = (game / "Minecraft.Windows.exe").read_bytes()
            self.assertEqual(copy, exe.replace(b"\x48", b"\xc3", 1)
                             if changed else exe)
            self.assertEqual(
                (source / "Minecraft.Windows.exe").read_bytes(), exe)

    def test_zip_cannot_write_outside(self):
        archive = self.tmp / "bad.zip"
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr("Minecraft.Windows.exe", "MZ")
            out.writestr("../../../escaped", "no")
        self.run_bridge("import", archive, code=1)
        self.assertEqual(list(self.tmp.rglob("escaped")), [])
        self.assertEqual(list(self.imported.iterdir()), [])

    def test_unusable_imports_are_refused(self):
        cases = {
            "encrypted": self.make_game(self.tmp / "a", exe=b"\x00\x01"),
            "UWP": self.make_game(self.tmp / "b", config=False),
            "no Minecraft": self.tmp / "empty",
        }
        cases["no Minecraft"].mkdir()
        for expected, source in cases.items():
            with self.subTest(expected):
                event = self.run_bridge("import", source, code=1)[-1]
                self.assertEqual(event["event"], "error")
                self.assertIn(expected.split()[-1], event["message"])
        self.assertEqual(list(self.imported.iterdir()), [])

    def test_only_imports_can_be_removed_or_launched_by_path(self):
        victim = self.make_game(self.tmp / "victim")
        for command in ("remove", "launch"):
            self.run_bridge(command, victim, code=1)
            self.run_bridge(command, self.imported, code=1)
        self.assertTrue((victim / "Minecraft.Windows.exe").is_file())

    def test_launch_needs_an_installed_version(self):
        event = self.run_bridge("launch", "release", "1.26.71.1", code=1)[-1]
        self.assertIn("not completely installed", event["message"])


if __name__ == "__main__":
    unittest.main()

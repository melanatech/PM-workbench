#!/usr/bin/env python3
"""Tests for pull_clips / watch_clips bridge out of Downloads."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
SCRIPTS = WORKBENCH / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pull_clips  # noqa: E402


class PullClipsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pmwb-clips-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.live = self.tmp / "live"
        self.downloads = self.tmp / "Downloads" / "pm-workbench-inbox" / "meetings"
        self.downloads.mkdir(parents=True)
        (self.live / "inbox").mkdir(parents=True)
        (self.downloads / "clip-one.md").write_text("---\ncapture_kind: page\n---\nhello\n", encoding="utf-8")
        original = pull_clips.clip_sources
        pull_clips.clip_sources = lambda: [str(self.tmp / "Downloads" / "pm-workbench-inbox")]
        self.addCleanup(setattr, pull_clips, "clip_sources", original)

    def test_pull_moves_into_live_inbox(self):
        count, moved = pull_clips.pull_clips(str(self.live))
        self.assertEqual(count, 1)
        self.assertEqual(moved, ["inbox/meetings/clip-one.md"])
        dest = self.live / "inbox" / "meetings" / "clip-one.md"
        self.assertTrue(dest.is_file())
        self.assertFalse((self.downloads / "clip-one.md").exists())

    def test_pull_moves_document_csv(self):
        docs = self.tmp / "Downloads" / "pm-workbench-inbox" / "documents"
        docs.mkdir(parents=True)
        (docs / "Reports Roadmap.csv").write_text(
            "Summary,Theme\nInteractive Transactions Report,Reporting\n",
            encoding="utf-8",
        )
        count, moved = pull_clips.pull_clips(str(self.live))
        self.assertEqual(count, 2)  # meetings md from setUp + documents csv
        self.assertIn("inbox/documents/Reports Roadmap.csv", moved)
        self.assertTrue((self.live / "inbox" / "documents" / "Reports Roadmap.csv").is_file())
        self.assertFalse((docs / "Reports Roadmap.csv").exists())

    def test_resolve_live_root_uses_marker(self):
        marker_dir = self.tmp / "marker-home" / ".pm-workbench"
        marker_dir.mkdir(parents=True)
        (marker_dir / "live-root").write_text(str(self.live) + "\n", encoding="utf-8")
        home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.tmp / "marker-home")
        self.addCleanup(os.environ.__setitem__, "HOME", home if home is not None else "")
        os.environ.pop("PM_LIVE_ROOT", None)
        old = os.getcwd()
        os.chdir(self.tmp)  # not a live-looking cwd
        self.addCleanup(os.chdir, old)
        self.assertEqual(
            os.path.realpath(pull_clips.resolve_live_root()),
            os.path.realpath(self.live),
        )

    def test_resolve_skips_once_fixture_marker(self):
        marker_dir = self.tmp / "marker-home" / ".pm-workbench"
        marker_dir.mkdir(parents=True)
        bad = self.tmp / "tmpjsdqwvse" / "once"
        bad.mkdir(parents=True)
        (bad / "inbox").mkdir()
        (marker_dir / "live-root").write_text(str(bad) + "\n", encoding="utf-8")
        good = self.tmp / "pm-live"
        good.mkdir()
        (good / "inbox").mkdir()
        (good / "archive").mkdir()
        home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.tmp / "marker-home")
        self.addCleanup(os.environ.__setitem__, "HOME", home if home is not None else "")
        os.environ.pop("PM_LIVE_ROOT", None)
        old = os.getcwd()
        os.chdir(good)
        self.addCleanup(os.chdir, old)
        self.assertEqual(
            os.path.realpath(pull_clips.resolve_live_root()),
            os.path.realpath(good),
        )

    def test_is_ephemeral_once(self):
        self.assertTrue(pull_clips._is_ephemeral_path("/var/folders/xx/T/tmpjs/once"))
        self.assertFalse(pull_clips._is_ephemeral_path(str(self.live)))


class WslClipSourcesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pmwb-wsl-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.users = self.tmp / "Users"
        self.users.mkdir()
        self.no_proc = str(self.tmp / "no-proc-version")

    def _downloads(self, user):
        folder = self.users / user / "Downloads"
        folder.mkdir(parents=True)
        return folder

    def test_is_wsl_from_env(self):
        self.assertTrue(pull_clips.is_wsl({"WSL_DISTRO_NAME": "Ubuntu"}, self.no_proc))

    def test_is_wsl_from_proc_version_case_insensitive(self):
        proc = self.tmp / "version"
        proc.write_text("Linux version 5.15.0-microsoft-standard-WSL2", encoding="utf-8")
        self.assertTrue(pull_clips.is_wsl({}, str(proc)))
        proc.write_text("Linux version 6.1 MICROSOFT", encoding="utf-8")
        self.assertTrue(pull_clips.is_wsl({}, str(proc)))

    def test_not_wsl_on_plain_linux(self):
        proc = self.tmp / "version"
        proc.write_text("Linux version 6.1.0-generic (buildd)", encoding="utf-8")
        self.assertFalse(pull_clips.is_wsl({}, str(proc)))
        self.assertFalse(pull_clips.is_wsl({}, self.no_proc))

    def test_discovers_windows_user_downloads_and_skips_system_profiles(self):
        self._downloads("nlee")
        self._downloads("Public")
        self._downloads("Default")
        self._downloads("Default User")
        self._downloads("All Users")
        (self.users / "nodownloads").mkdir()
        (self.users / "desktop.ini").write_text("", encoding="utf-8")
        found = pull_clips.wsl_windows_download_sources(str(self.users))
        self.assertEqual(found, [str(self.users / "nlee" / "Downloads" / "pm-workbench-inbox")])

    def test_missing_users_root_returns_empty(self):
        self.assertEqual(pull_clips.wsl_windows_download_sources(str(self.tmp / "absent")), [])

    def test_clip_sources_adds_windows_only_under_wsl(self):
        self._downloads("nlee")
        windows = str(self.users / "nlee" / "Downloads" / "pm-workbench-inbox")
        on_wsl = pull_clips.clip_sources({"WSL_DISTRO_NAME": "Ubuntu"}, self.no_proc, str(self.users))
        self.assertIn(windows, on_wsl)
        self.assertEqual(len(on_wsl), 3)
        elsewhere = pull_clips.clip_sources({}, self.no_proc, str(self.users))
        self.assertNotIn(windows, elsewhere)
        self.assertEqual(len(elsewhere), 2)

    def test_pull_reads_from_wsl_windows_downloads(self):
        clips = self._downloads("nlee") / "pm-workbench-inbox" / "captures"
        clips.mkdir(parents=True)
        (clips / "page.md").write_text("---\ncapture_kind: page\n---\nhi\n", encoding="utf-8")
        live = self.tmp / "live"
        (live / "inbox").mkdir(parents=True)
        original = pull_clips.clip_sources
        pull_clips.clip_sources = lambda: pull_clips.wsl_windows_download_sources(str(self.users))
        self.addCleanup(setattr, pull_clips, "clip_sources", original)
        count, moved = pull_clips.pull_clips(str(live))
        self.assertEqual(count, 1)
        self.assertEqual(moved, ["inbox/captures/page.md"])


class IntakeStatusTests(unittest.TestCase):
    def test_intake_status_lists_pending(self):
        import intake_status

        tmp = Path(tempfile.mkdtemp(prefix="pmwb-intake-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        live = tmp / "live"
        (live / "inbox" / "documents").mkdir(parents=True)
        (live / "state").mkdir()
        (live / "inbox" / "documents" / "new.pdf").write_bytes(b"%PDF")
        (live / "state" / "processed-files.txt").write_text("old.pdf\n", encoding="utf-8")
        pending = intake_status._pending_inbox(live)
        self.assertEqual(pending, ["inbox/documents/new.pdf"])


if __name__ == "__main__":
    unittest.main()

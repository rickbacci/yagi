"""mpv is launched with --flatten-editions only when the installed mpv knows the option."""

import os
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

NEW_MPV = " --edition                    Choices: auto (or an integer) (default: auto)\n --flatten-editions           Flag (default: no)\n"
OLD_MPV = " --edition                    Choices: auto (or an integer) (default: auto)\n --alang                      String list (default: )\n"


def _popen_argv(mock_popen, argv0):
    for call in mock_popen.call_args_list:
        args = call.args[0] if call.args else None
        if args and argv0 in args:
            return list(args)
    raise AssertionError(f"no {argv0} process")


class TestFlattenEditions(unittest.TestCase):
    def setUp(self):
        from player import controller
        self.controller_mod = controller
        self._saved = controller._flatten_editions
        controller._flatten_editions = None

    def tearDown(self):
        self.controller_mod._flatten_editions = self._saved

    def _launch(self):
        from player.controller import MpvController
        with tempfile.TemporaryDirectory() as d:
            rec = os.path.join(d, "show.ts")
            with open(rec, "wb") as f:
                f.write(b"x" * (256 * 1024))
            player = MpvController(socket_path=os.path.join(d, "sock"))
            with patch("subprocess.Popen") as mock_popen, \
                    patch("player.controller.update_player_state"):
                mock_popen.return_value = MagicMock(pid=1, poll=MagicMock(return_value=None))
                self.assertTrue(player.launch_file(rec))
                return _popen_argv(mock_popen, "mpv")

    def test_supported_mpv_gets_the_flag(self):
        probe = MagicMock(returncode=0, stdout=NEW_MPV)
        with patch("player.controller.capture", return_value=probe) as cap:
            cmd = self._launch()
            self._launch()
        self.assertIn("--flatten-editions", cmd)
        probes = [c for c in cap.call_args_list if c.args and c.args[0] == ["mpv", "--list-options"]]
        self.assertEqual(len(probes), 1, "the probe should run once and be cached")

    def test_older_mpv_does_not_get_the_flag(self):
        probe = MagicMock(returncode=0, stdout=OLD_MPV)
        with patch("player.controller.capture", return_value=probe):
            cmd = self._launch()
        self.assertNotIn("--flatten-editions", cmd)

    def test_failed_probe_does_not_add_the_flag(self):
        with patch("player.controller.capture", side_effect=FileNotFoundError("mpv")):
            cmd = self._launch()
        self.assertNotIn("--flatten-editions", cmd)
        self.assertIn("--hwdec=auto-safe", cmd)

    def test_real_probe_matches_this_mpv(self):
        from player.controller import flatten_editions_args
        import shutil
        if not shutil.which("mpv"):
            self.skipTest("no mpv")
        listed = "--flatten-editions" in subprocess.run(
            ["mpv", "--list-options"], capture_output=True, text=True).stdout
        self.assertEqual(flatten_editions_args(), ["--flatten-editions"] if listed else [])


if __name__ == "__main__":
    unittest.main()

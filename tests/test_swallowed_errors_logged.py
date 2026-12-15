"""Errors that used to be swallowed with `except Exception: pass` are logged."""

import ast
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _silent_handlers(path):
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
            name = node.type.id if isinstance(node.type, ast.Name) else None
            if name in ("Exception", "BaseException") or node.type is None:
                found.append(node.lineno)
    return found


class TestSwallowedErrorsLogged(unittest.TestCase):
    def test_no_silent_except_exception_pass_outside_tests(self):
        left = []
        for base in ("engine", "player", "bin"):
            for dirpath, _, files in os.walk(os.path.join(ROOT, base)):
                for name in files:
                    if name.endswith(".py") or name == "yagi":
                        path = os.path.join(dirpath, name)
                        try:
                            lines = _silent_handlers(path)
                        except SyntaxError:
                            continue
                        left += [f"{os.path.relpath(path, ROOT)}:{n}" for n in lines]
        self.assertEqual(left, [], f"silent except Exception: pass left at {left}")

    def test_unreadable_surf_prefs_are_logged_and_still_fall_back(self):
        from player import controller

        with tempfile.TemporaryDirectory() as d:
            prefs = os.path.join(d, "ui_prefs.json")
            with open(prefs, "w", encoding="utf-8") as f:
                f.write("{not json")
            old = controller.UI_PREFS_PATH
            controller.UI_PREFS_PATH = prefs
            try:
                with self.assertLogs("player.controller", level="WARNING") as cm:
                    result = controller.load_surf_prefs()
            finally:
                controller.UI_PREFS_PATH = old
        self.assertEqual(result, {})
        self.assertEqual(len(cm.records), 1)
        rec = cm.records[0]
        self.assertEqual(rec.levelname, "WARNING")
        self.assertIn("load_surf_prefs failed", rec.getMessage())
        self.assertIsNotNone(rec.exc_info)
        self.assertIs(rec.exc_info[0], __import__("json").JSONDecodeError)

    def test_unreadable_timeshift_state_is_logged_at_debug(self):
        from engine.timeshift import Timeshift

        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "timeshift_active.json")
            with open(state, "w", encoding="utf-8") as f:
                f.write("{not json")
            from unittest import mock
            with mock.patch("engine.timeshift.TIMESHIFT_ACTIVE_PATH", state):
                with self.assertLogs("engine.timeshift", level="DEBUG") as cm:
                    result = Timeshift.load_state()
        self.assertEqual(result, {})
        self.assertEqual([r.levelname for r in cm.records], ["DEBUG"])
        self.assertIsNotNone(cm.records[0].exc_info)


if __name__ == "__main__":
    unittest.main()

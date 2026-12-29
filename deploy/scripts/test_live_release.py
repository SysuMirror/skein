"""Offline release lifecycle checks on a real filesystem, with a fake supervisor."""

import tempfile
import threading
import unittest
from pathlib import Path

from live_release import activate, request_gate, stage


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "checkout"
        self.index = self.source / "services/console/dist/index.html"
        entry = self.source / "services/control/src/skein/__main__.py"
        for path in (entry, self.index):
            path.parent.mkdir(parents=True)
            path.write_text("old")
        self.current = self.root / "current"
        self.current.symlink_to(stage(self.source, self.root, "old"))
        self.index.write_text("new")
        self.new = stage(self.source, self.root, "new")
        self.calls = []

    def restart(self):
        self.calls.append(self.current.resolve().name)

    def test_build_failure_and_busy_worker_leave_live_version_intact(self):
        self.index.write_text("")
        with self.assertRaises(ValueError):
            stage(self.source, self.root, "broken")
        self.assertFalse((self.root / "broken").exists())
        with self.assertRaises(BlockingIOError):
            activate(self.root, self.new, restart=self.restart, ready=lambda: True, idle=lambda: False)
        self.assertEqual((self.current / self.index.relative_to(self.source)).read_text(), "old")
        self.assertEqual(self.calls, [])

    def test_restore_before_unblocking_and_no_duplicate_restart(self):
        with self.assertRaises(TimeoutError):
            activate(self.root, self.new, restart=self.restart, idle=lambda: True,
                     ready=lambda: self.current.resolve().name == "old", timeout=0)
        self.assertEqual(self.calls, ["new", "old"])
        self.assertFalse(activate(self.root, self.root / "old", restart=self.restart,
                                  ready=lambda: True, idle=lambda: True))
        self.assertEqual(self.calls, ["new", "old"])

    def test_write_waits_for_ready_and_runs_once(self):
        started = threading.Event()
        writes = []

        def request():
            started.set()
            with request_gate(self.root, timeout=2):
                writes.append(self.current.resolve().name)

        worker = threading.Thread(target=request)

        def restart():
            worker.start()
            self.assertTrue(started.wait(1))
            with self.assertRaises(TimeoutError), request_gate(self.root, timeout=0):
                self.fail("traffic entered during cutover")
            self.assertFalse(writes)

        with (
            request_gate(self.root), self.assertRaises(TimeoutError),
            request_gate(self.root, exclusive=True, timeout=0),
        ):
            self.fail("an in-flight request must drain")
        self.assertTrue(activate(self.root, self.new, restart=restart,
                                 ready=lambda: True, idle=lambda: True))
        worker.join(2)
        self.assertEqual(writes, ["new"])


if __name__ == "__main__":
    unittest.main()

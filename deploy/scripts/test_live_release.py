"""Offline release lifecycle checks on a real filesystem, with a fake supervisor."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from live_release import activate, request_gate, stage

LEGACY = "skein_events_pending 0\nskein_works_queued 0\n"
QUIET = LEGACY + "skein_events_processing 0\nskein_operations_active 0\n"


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
        self.old = self.current.resolve()
        self.loaded = self.old
        self.last_good = self.root / "last-good"

    def restart(self):
        self.loaded = self.current.resolve()
        self.calls.append(self.loaded.name)

    def activate(self, target=None, **kwargs):
        options = {"restart": self.restart, "running": lambda: self.loaded, "ready": lambda: True,
                   "metrics": lambda: QUIET, "timeout": 0}
        return activate(self.root, target or self.new, **{**options, **kwargs})

    def test_real_process_handover_warms_before_gate_and_preserves_single_owner(self):
        import os
        import signal
        import subprocess
        import sys
        import time

        runner = """
import os, socket, sys, time
from pathlib import Path
channel = socket.socket(fileno=int(sys.argv[1]))
if Path.cwd().name == 'bad':
    sys.exit(2)
Path('warm').touch()
channel.sendall(b'R')
if channel.recv(1) != b'G':
    sys.exit(3)
channel.close()
import fcntl
owner = open('../owner', 'a')
fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
Path('live').write_text(str(os.getpid()))
while True:
    time.sleep(.1)
"""
        launcher = """
import subprocess, sys
from pathlib import Path
from live_release import serve_control
def launch(target, fd):
    return subprocess.Popen([sys.executable, '-c', sys.argv[2], str(fd)],
                            cwd=target, pass_fds=(fd,))
serve_control(Path(sys.argv[1]), launch)
"""
        proc = subprocess.Popen([sys.executable, "-c", launcher, str(self.root), runner],
                                cwd=Path(__file__).resolve().parent, start_new_session=True)

        def wait_until(test):
            deadline = time.monotonic() + 6
            while not test():
                self.assertIsNone(proc.poll())
                if time.monotonic() >= deadline:
                    self.fail("server did not reach the expected state")
                time.sleep(.01)

        def running():
            pid = (self.root / ".server.pid").read_text()
            return Path("/proc", pid, "cwd").resolve(strict=True)

        try:
            wait_until(lambda: (self.old / "live").exists() and (self.root / ".prepare.sock").exists())
            from live_release import prepared_restart
            broken = self.root / "bad"
            broken.mkdir()
            with self.assertRaises(ConnectionError), prepared_restart(self.root, broken, self.restart):
                self.fail("bad release prepared")
            with prepared_restart(self.root, self.new, self.restart):
                self.assertEqual(running(), self.old)
            self.assertFalse((self.new / "live").exists())
            (self.new / "warm").unlink()
            errors = []
            def publish():
                try:
                    self.assertTrue(self.activate(running=running, timeout=4,
                                                  ready=lambda: (running() / "live").exists()))
                except BaseException as exc:
                    errors.append(exc)
            with request_gate(self.root):
                thread = threading.Thread(target=publish)
                thread.start()
                wait_until(lambda: (self.new / "warm").exists())
                self.assertFalse((self.new / "live").exists())
                self.assertEqual(running(), self.old)
            thread.join(7)
            self.assertFalse(thread.is_alive())
            if errors:
                raise errors[0]
            self.assertEqual(running(), self.new)
            self.assertTrue((self.new / "live").exists())
            self.assertFalse(self.calls)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=4)

    def test_build_failure_and_busy_worker_leave_live_version_intact(self):
        self.index.write_text("")
        with self.assertRaises(ValueError):
            stage(self.source, self.root, "broken")
        self.assertFalse((self.root / "broken").exists())
        with self.assertRaises(BlockingIOError):
            self.activate(metrics=lambda: QUIET + 'skein_sessions{status="active"} 1\n')
        self.assertEqual((self.current / self.index.relative_to(self.source)).read_text(), "old")
        self.assertEqual(self.calls, [])

    def test_restore_before_unblocking_and_no_duplicate_restart(self):
        with self.assertRaises(TimeoutError):
            self.activate(ready=lambda: self.loaded == self.old)
        self.assertEqual(self.calls, ["new", "old"])
        self.assertFalse(self.activate(self.old))
        self.assertEqual(self.calls, ["new", "old"])

    def test_inflight_work_is_rechecked_under_the_gate(self):
        for gauge in ("skein_events_pending", "skein_events_processing",
                      "skein_works_queued", "skein_operations_active"):
            busy = QUIET.replace(f"{gauge} 0", f"{gauge} 1")
            with self.subTest(gauge=gauge), self.assertRaises(BlockingIOError):
                self.activate(metrics=Mock(side_effect=[QUIET, busy]))
        self.assertFalse(self.calls)

    def test_unavailable_or_incomplete_metrics_are_not_an_idle_or_busy_result(self):
        for result in (LEGACY, "", QUIET.replace("processing 0", "processing ?"), OSError()):
            with self.subTest(result=result), self.assertRaises(ConnectionError):
                self.activate(metrics=Mock(side_effect=[result]))
        self.assertFalse(self.calls)

    def test_legacy_handoff_only_for_named_previous_release(self):
        with self.assertRaises(ConnectionError):
            self.activate(metrics=lambda: LEGACY, legacy=self.new)
        with patch("live_release.time.sleep") as pause:
            counts = Mock(side_effect=[LEGACY, LEGACY.replace("pending 0", "pending 1")])
            with self.assertRaises(BlockingIOError):
                self.activate(metrics=counts, legacy=self.old)
            pause.assert_called_once()
            self.assertEqual(counts.call_count, 2)
            self.assertTrue(self.activate(metrics=lambda: LEGACY, legacy=self.old))

    def interrupt(self):
        # Simulate a publisher killed after swapping the pointer and before restart.
        self.last_good.symlink_to(self.old)
        self.current.unlink()
        self.current.symlink_to(self.new)

    def test_interrupted_publisher_cannot_mistake_healthy_old_pid_for_new(self):
        self.interrupt()
        self.assertTrue(self.activate())
        self.assertEqual(self.loaded, self.new)
        self.assertEqual(self.calls, ["new"])
        self.assertEqual(self.last_good.resolve(), self.new)

    def test_restart_returning_without_changing_pid_rolls_back(self):
        def no_restart():
            self.calls.append(self.current.resolve().name)

        with self.assertRaises(TimeoutError):
            self.activate(restart=no_restart)
        self.assertEqual(self.calls, ["new", "old"])
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.last_good.resolve(), self.old)

    def test_interruption_with_dead_backend_restores_last_good_first(self):
        self.interrupt()
        self.loaded = None
        self.assertTrue(self.activate(ready=lambda: self.loaded is not None))
        self.assertEqual(self.calls, ["old", "new"])

    def test_unready_interrupted_candidate_is_reverted_before_reporting_failure(self):
        self.interrupt()
        self.loaded = self.new
        with self.assertRaises(ConnectionError):
            self.activate(ready=lambda: self.loaded == self.old)
        self.assertEqual(self.calls, ["old"])
        self.assertEqual(self.current.resolve(), self.old)
        self.assertEqual(self.last_good.resolve(), self.old)

    def test_unreachable_running_incumbent_is_not_restarted_blindly(self):
        with self.assertRaises(ConnectionError):
            self.activate(ready=lambda: False)
        self.assertFalse(self.calls)

    def test_cannot_switch_from_unconfirmed_dead_backend(self):
        self.loaded = None
        with self.assertRaises(ConnectionError):
            self.activate()
        self.assertFalse(self.calls)

    def test_interruption_after_success_does_not_restart_a_healthy_candidate(self):
        self.interrupt()
        self.loaded = self.new
        self.assertFalse(self.activate())
        self.assertEqual(self.last_good.resolve(), self.new)
        self.assertFalse(self.calls)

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
            self.restart()

        with (
            request_gate(self.root), self.assertRaises(TimeoutError),
            request_gate(self.root, exclusive=True, timeout=0),
        ):
            self.fail("an in-flight request must drain")

        self.assertTrue(self.activate(restart=restart))
        worker.join(2)
        self.assertEqual(writes, ["new"])


if __name__ == "__main__":
    unittest.main()

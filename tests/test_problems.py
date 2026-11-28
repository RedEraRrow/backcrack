"""What has gone wrong, gathered for the watcher: the failures ripd and encd
left in their logs, the warnings they left in the shared diagnostics log, and
the ones this process logged itself. The daemons run apart, so their files are
the only place their trouble meets."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backbone import log as logmod
from backcrack import common
from backcrack import config as cfg
from backcrack import watch

RIP = """\
2026-11-28 02:10:02  START Alien -> Films/Alien  (video/full)
2026-11-28 02:11:40  SKIP  Alien 3  already ripped
2026-11-28 02:18:11  FAIL  Alien -> Films/Alien  8m  (attempt 1/3)
2026-11-28 02:26:50  WARN  'Aliens' would overwrite existing output at Films/Aliens
2026-11-28 02:31:04  GIVEUP Alien after 3 attempts - ejecting, moving on
2026-11-28 02:32:00  OK    Aliens -> Films/Aliens  41m  7.1GB  [12 done]
"""

ENC = """\
2026-11-28 02:20:00    skip t4 (92s - no matching duration class)
2026-11-28 02:29:31  FAIL  Alien.mkv (handbrake rc=3) - see logs/Alien.hb.log
"""


class ProblemLinesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._logs = (cfg.RIPLOG, cfg.ENCLOG)
        cfg.RIPLOG, cfg.ENCLOG = self.tmp / "rip.log", self.tmp / "encode.log"
        logmod.forget_problems()
        self.addCleanup(logmod.forget_problems)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(self._put_back)

    def _put_back(self):
        cfg.RIPLOG, cfg.ENCLOG = self._logs

    def _write(self, rip=RIP, enc=ENC):
        cfg.RIPLOG.write_text(rip)
        cfg.ENCLOG.write_text(enc)

    def test_nothing_has_gone_wrong_so_there_is_nothing_to_show(self):
        self.assertEqual(common.problem_lines(), [])

    def test_a_rip_that_failed_is_there(self):
        self._write()
        self.assertTrue(any("FAIL  Alien -> Films/Alien" in l for l in common.problem_lines()))

    def test_what_went_right_is_not(self):
        self._write()
        shown = "\n".join(common.problem_lines())
        for quiet in ("START", "OK    ", "SKIP", "skip t4"):
            self.assertNotIn(quiet, shown, quiet)

    def test_both_daemons_logs_are_read_and_named(self):
        self._write()
        sources = {l.split()[1] for l in common.problem_lines()}
        self.assertEqual(sources, {"rip", "encode"})

    def test_this_process_own_warnings_join_them(self):
        self._write()
        logmod.log.warning("diskutil info /dev/disk4 timed out")
        shown = common.problem_lines()
        self.assertIn("watch", shown[0])                    # newest, so first
        self.assertIn("diskutil info", shown[0])

    def test_the_newest_is_first_whichever_log_it_came_from(self):
        self._write()
        times = [l.split()[0] for l in common.problem_lines()]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual(times[0], "02:31:04")              # the GIVEUP, latest of them

    def test_the_same_warning_over_and_over_is_one_line_counted(self):
        for _ in range(12):
            logmod.log.warning("diskutil timed out")
        shown = common.problem_lines()
        self.assertEqual(len(shown), 1)
        self.assertTrue(shown[0].endswith("×12"), shown[0])

    def test_a_log_that_is_not_there_is_not_a_failure(self):
        logmod.log.warning("only this one")
        self.assertEqual(len(common.problem_lines()), 1)    # no logs on disk at all

    def test_a_hand_edited_line_is_passed_over(self):
        self._write(rip="not a log line at all\n2026-11-28 02:18:11  FAIL  Alien\n")
        self.assertEqual(len(common.problem_lines()), 2)    # the FAIL here and the one in ENC

    def test_only_the_most_recent_are_kept(self):
        for i in range(70):
            logmod.log.warning("problem %d", i)
        self.assertEqual(len(common.problem_lines()), 50)
        self.assertEqual(len(common.problem_lines(limit=5)), 5)


class WatchHintTest(unittest.TestCase):
    def setUp(self):
        self._was = watch._problems_seen[0]
        self.addCleanup(watch._problems_seen.__setitem__, 0, self._was)

    def test_the_hint_appears_only_when_something_has_gone_wrong(self):
        watch._problems_seen[0] = 0
        self.assertNotIn("problem", str(watch._hints()))
        watch._problems_seen[0] = 3
        self.assertIn(("p", "3 problems"), watch._hints())
        watch._problems_seen[0] = 1
        self.assertIn(("p", "1 problem"), watch._hints())


class DaemonDiagnosticsTest(unittest.TestCase):
    """The daemons' own warnings only ever reach their diagnostics logs, so
    the watcher reads them — one file per process, its own left out because it
    holds those in memory already."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._logs = (cfg.RIPLOG, cfg.ENCLOG)
        cfg.RIPLOG, cfg.ENCLOG = self.tmp / "rip.log", self.tmp / "encode.log"
        self.mine = self.tmp / f"backcrack-{os.getpid()}.log"
        self._patch = patch.object(logmod, "log_path", lambda: self.mine)
        self._patch.start()
        logmod.forget_problems()
        self.addCleanup(self._patch.stop)
        self.addCleanup(logmod.forget_problems)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(self._put_back)

    def _put_back(self):
        cfg.RIPLOG, cfg.ENCLOG = self._logs

    def _daemon(self, pid, *lines):
        (self.tmp / f"backcrack-{pid}.log").write_text("".join(l + "\n" for l in lines))

    def test_a_daemons_warning_is_shown_and_named_as_one(self):
        self._daemon(9001, "2026-11-28 02:20:02.108 [9001] WARNING cd-paranoia -Q on rdisk4 failed")
        shown, = common.problem_lines()
        self.assertIn("daemon", shown)
        self.assertIn("cd-paranoia -Q on rdisk4 failed", shown)

    def test_an_error_comes_through_too(self):
        self._daemon(9002, "2026-11-28 02:30:44.900 [9002] ERROR   encode job Alien.job crashed")
        self.assertIn("encode job Alien.job crashed", common.problem_lines()[0])

    def test_every_daemons_log_is_read(self):
        self._daemon(9001, "2026-11-28 02:20:02.108 [9001] WARNING ripd is unhappy")
        self._daemon(9002, "2026-11-28 02:30:44.900 [9002] WARNING encd is unhappy")
        self._daemon(9003, "2026-11-28 02:31:00.000 [9003] WARNING sortd is unhappy")
        self.assertEqual(len(common.problem_lines()), 3)

    def test_the_chatter_and_a_traceback_are_left_out(self):
        self._daemon(9002,
                     "2026-11-28 02:19:40.221 [9002] INFO    diagnostics log started",
                     "2026-11-28 02:19:41.000 [9002] DEBUG   redrew in 3 ms",
                     "2026-11-28 02:30:44.900 [9002] ERROR   encode job crashed",
                     "Traceback (most recent call last):",
                     '  File "encd.py", line 51, in main')
        self.assertEqual(len(common.problem_lines()), 1)

    def test_our_own_log_is_not_read_back(self):
        logmod.log.warning("diskutil timed out")
        self.mine.write_text(f"2026-11-28 02:34:00.000 [{os.getpid()}] WARNING diskutil timed out\n")
        shown = common.problem_lines()
        self.assertEqual(len(shown), 1)                 # the one held in memory, not both
        self.assertIn("watch", shown[0])

    def test_a_daemon_repeating_itself_counts_up(self):
        self._daemon(9001, *[f"2026-11-28 02:33:{s:02d}.000 [9001] WARNING no drive"
                             for s in range(10, 14)])
        shown, = common.problem_lines()
        self.assertTrue(shown.endswith("\u00d74"), shown)

    def test_no_diagnostics_log_at_all_is_not_a_failure(self):
        cfg.RIPLOG.write_text("2026-11-28 02:18:11  FAIL  Alien\n")
        self.assertEqual(len(common.problem_lines()), 1)

    def test_they_are_ordered_among_the_rest(self):
        cfg.RIPLOG.write_text("2026-11-28 02:18:11  FAIL  Alien\n"
                              "2026-11-28 02:40:00  GIVEUP Alien after 3 attempts\n")
        self._daemon(9002, "2026-11-28 02:30:44.900 [9002] ERROR   encode job crashed")
        self.assertEqual([l.split()[1] for l in common.problem_lines()],
                         ["rip", "daemon", "rip"])

    def test_a_log_grown_huge_is_read_from_its_end(self):
        filler = [f"2026-11-28 02:00:00.000 [9001] WARNING old problem {i}" for i in range(4000)]
        self._daemon(9001, *filler, "2026-11-28 03:00:00.000 [9001] WARNING the newest problem")
        read = common._tail(self.tmp / "backcrack-9001.log")
        self.assertLess(len(read), len(filler))             # not the whole thing
        self.assertEqual(read[-1].split("WARNING ")[-1], "the newest problem")
        self.assertIn("the newest problem", common.problem_lines()[0])


if __name__ == "__main__":
    unittest.main()

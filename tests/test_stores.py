"""SQLite stores of the query server and the theorem library, and the
trace writer."""

import json
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aiprover_orchestration.findings import findings
from aiprover_orchestration.library import verifier
from aiprover_orchestration.server import jobs, slurm
from aiprover_orchestration.orchestrator.trace import Trace
from aiprover_orchestration.server.jobs import JobStore
from aiprover_orchestration.utils import share_results
from tests.support import TemporaryDirectoryTest, job


class JobStoreTest(TemporaryDirectoryTest):

    def setUp(self) -> None:
        super().setUp()
        self.store = JobStore(self.directory / "jobs.db")

    def test_transition_succeeds_once(self):
        self.store.add(job("r1", "queued"))
        outcomes = []
        threads = [
            threading.Thread(
                target=lambda: outcomes.append(
                    self.store.transition("r1", "queued", state="running")
                )
            )
            for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), [False] * 7 + [True])
        self.assertEqual(self.store.get("r1")["state"], "running")

class ShareTest(unittest.TestCase):

    def test_redaction_reaches_keys(self):
        with mock.patch.object(share_results, "redactions", [("private", "x")]):
            self.assertEqual(
                share_results.clean({"private_lemma": ["private"]}),
                {"x_lemma": ["x"]},
            )


class TraceTest(TemporaryDirectoryTest):

    def test_flush_finish_and_resume(self):
        path = self.directory / "trace.json"
        trace = Trace(path, {"run_id": "r"})
        trace.add("decision", event="a")
        trace.flush()
        self.assertEqual(len(json.loads(path.read_text())["steps"]), 1)
        trace.add("decision", event="b")
        trace.finish({"status": "x"})
        trace.add("decision", event="after")  # kept in memory only
        trace.flush()
        written = Trace.load(path)
        self.assertEqual(
            [step["event"] for step in written["steps"]], ["a", "b"]
        )
        self.assertEqual(written["outcome"], {"status": "x"})
        resumed = Trace(path, {"run_id": "r"}, previous=written)
        self.addCleanup(resumed.finish, {})
        self.assertEqual(len(resumed.document["resumptions"]), 1)
        self.assertIsNone(resumed.document["outcome"])
        self.assertEqual(resumed.add("decision", event="c"), 2)

class TornFileTest(TemporaryDirectoryTest):
    """A file torn by an interrupted write leaves its readers working."""

    def test_the_findings_ledger_skips_a_torn_line(self):
        findings.post(self.directory, "a", "note", "t", "first", "body")
        with open(self.directory / findings.LEDGER, "a") as ledger:
            ledger.write('{"id": 2, "agent"')
        entry = findings.post(self.directory, "b", "note", "t", "second", "body")
        self.assertEqual(entry["id"], 2)
        self.assertEqual(
            [e["title"] for e in findings.entries(self.directory)],
            ["first", "second"],
        )

    def test_a_torn_summary_reads_as_absent(self):
        run = self.directory / "r"
        run.mkdir()
        (run / "summary.json").write_text('{"status": ')
        with mock.patch.object(jobs, "RESULTS_DIR", self.directory):
            self.assertEqual(jobs.read_summary("r"), {})


class SlurmStateTest(unittest.TestCase):

    def test_a_submission_drops_the_cached_queue(self):
        slurm._queue[:] = [time.time(), [("1", "other", "RUNNING")]]
        with mock.patch.object(slurm, "run_command", return_value=(0, "42\n")), \
                mock.patch.object(slurm, "write_private"):
            self.assertEqual(slurm.submit_run("r", [], {}, Path("out")), "42")
        self.assertIsNone(slurm._queue[1])

    def test_a_warning_is_no_job_state(self):
        reply = (0, "sacct: warning: something\nTIMEOUT\n")
        with mock.patch.object(slurm, "run_command", return_value=reply):
            self.assertEqual(slurm.end_state("42"), "TIMEOUT")


class LibraryVerifyTest(TemporaryDirectoryTest):

    def test_code_behind_an_interpolated_string_is_rejected_unbuilt(self):
        library = verifier.Library(verifier.Store(self.directory / "library.db"))
        library.store.add_item(
            kind="theorem", name="t", module="Library.t", lean="", status="Open"
        )
        exploit = (
            'def tag := s!"{"/-"}"\n'
            "#eval show CommandElabM Unit from pure ()\n"
            'def tag2 := "-/"\n'
            "theorem solution : True := trivial\n"
        )
        with mock.patch.object(verifier, "build") as build:
            submission = library.verify("t", exploit)
        build.assert_not_called()
        self.assertEqual(submission["status"], "REJECTED")
        self.assertIn("#eval", submission["error"])


if __name__ == "__main__":
    unittest.main()



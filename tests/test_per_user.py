"""Per-user servers (scripts/user/aiprover-server): runtime state under
AIPROVER_ORCHESTRATION_HOME, the persistent group of the user's own proxy, run
processes of the own account only, run names, and imports."""

import json
import os
import unittest
import zipfile
from unittest import mock

from aiprover_orchestration.server import jobs
from aiprover_orchestration.server.jobs import JobStore
from tests.support import ServerProcessTest, job

# Lists the runs and tries one read and one action on
# the user's run given as argument.
USER_RUN = """
import json, sys
from fastapi.testclient import TestClient
from aiprover_orchestration.server.app import app
client = TestClient(app)
run = sys.argv[1]
print(json.dumps({
    "runs": [r["run_id"] for r in client.get("/api/runs").json()],
    "trace": client.get(f"/api/runs/{run}/files/trace.html").text,
    "cancel": client.delete(f"/api/runs/{run}").status_code,
}))
"""


# Imports the zip given as argument and reports the listed run.
IMPORT = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.server.app import app
client = TestClient(app)
reply = client.post("/api/runs/import", content=Path(sys.argv[1]).read_bytes())
if reply.status_code != 201:
    print(json.dumps({"status": reply.status_code}))
    sys.exit()
run = reply.json()["run_id"]
trace = client.get(f"/api/runs/{run}/files/trace.html")
print(json.dumps({
    "status": reply.status_code,
    "runs": client.get("/api/runs").json(),
    "sandbox": trace.headers.get("content-security-policy"),
}))
"""


class ImportTest(ServerProcessTest):

    def archive(self, files: dict[str, str | bytes]) -> str:
        path = self.directory / "run.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, text in files.items():
                archive.writestr(name, text)
        return str(path)

    def trace(self) -> str:
        return json.dumps(
            {"run_id": "r1", "problem": {"uuid": "u1", "informal_statement": "A claim"}}
        )

    def test_paths_outside_the_folder_are_refused(self):
        path = self.archive({"../escape": "x", "trace.html": "page"})
        self.assertEqual(self.run_python(IMPORT, path)["status"], 400)
        self.assertFalse((self.directory / "escape").exists())

class UserRunsTest(ServerProcessTest):

    def setUp(self) -> None:
        super().setUp()
        self.home = self.directory / "users" / "alice"
        JobStore(self.home / "state" / "jobs.db").add(job("r1", "running"))
        self.trace = self.home / "results" / "r1" / "trace.html"
        self.trace.parent.mkdir(parents=True)

    def test_links_out_of_a_user_state_are_not_served(self):
        (self.directory / "secret").write_text("the owner's secret")
        self.trace.symlink_to(self.directory / "secret")
        listed = self.run_python(USER_RUN, "alice:r1")
        self.assertNotIn("secret", listed["trace"])


class RunProcessTest(unittest.TestCase):

    def test_processes_of_other_accounts_are_ignored(self):
        other = mock.Mock(pid=1, info={"uids": mock.Mock(real=os.getuid() + 1)})
        with mock.patch.object(
            jobs.psutil, "process_iter", return_value=[other]
        ), mock.patch.object(jobs, "process_alive", return_value=True):
            self.assertFalse(jobs.run_process_alive("r1"))
            other.info["uids"].real = os.getuid()
            self.assertTrue(jobs.run_process_alive("r1"))


if __name__ == "__main__":
    unittest.main()

"""Export and import of projects: a round trip through the server, and
archives whose names would lead out of the server's folders."""

import json
import zipfile

from tests.support import ServerProcessTest

# Imports each zip given as argument, then exports the first project
# imported, and reports the statuses and the exported names.
ROUND_TRIP = """
import io, json, sys, zipfile
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.server.app import app
client = TestClient(app, base_url="http://localhost")
statuses, names = [], []
for path in sys.argv[1:]:
    reply = client.post("/api/projects/import?page=dev", content=Path(path).read_bytes())
    statuses.append(reply.status_code)
    if reply.status_code == 201 and not names:
        name = reply.json()["name"]
        exported = client.get(f"/api/projects/{name}/export?page=dev")
        names = sorted(zipfile.ZipFile(io.BytesIO(exported.content)).namelist())
        from aiprover_orchestration.orchestrator import project
        imported = project.load(name)
print(json.dumps({"statuses": statuses, "exported": names, "settings": imported["settings"],
                  "autopilot": imported.get("autopilot")}))
"""


class ProjectArchiveTest(ServerProcessTest):

    def archive(self, name: str, project: dict, extra: dict | None = None) -> str:
        path = self.directory / f"{name}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("demo/project.json", json.dumps(project))
            archive.writestr("demo/library/demo.lean", "theorem t : True := trivial\n")
            for entry, text in (extra or {}).items():
                archive.writestr(entry, text)
        return str(path)

    def test_round_trip_and_refused_names(self):
        # An archive whose gate is off, with budgets and run limits.
        project = {"name": "demo", "title": "Demo", "library": "demo.lean", "members": [], "tasks": [],
                   "phase": "exploring", "mode": "prove", "autopilot": {"usd": 50, "round_usd": 20, "since": 0},
                   "settings": {"approval_gate": False, "task_usd": 90, "explore": {"agents": 3, "referee": True},
                                "run": {"max_hosted_usd": 500, "max_hosted_calls": 9, "approaches": 2}}}
        archives = [
            self.archive("good", project),
            self.archive("escape", project, {"demo/../../outside.txt": "x"}),
            self.archive("library", project | {"library": "../demo.lean"}),
            self.archive("member", project | {"members": [{"uuid": "../r"}]}),
        ]
        reply = self.run_python(ROUND_TRIP, *archives)
        self.assertEqual(reply["statuses"], [201, 400, 400, 400])
        self.assertIn("demo/project.json", reply["exported"])
        self.assertIn("demo/library/demo.lean", reply["exported"])
        self.assertFalse((self.directory.parent / "outside.txt").exists())
        # An imported project spends nothing on its own: its gate is on, and
        # it keeps no budget, run limit, or autopilot.
        self.assertTrue(reply["settings"]["approval_gate"])
        self.assertNotIn("task_usd", reply["settings"])
        self.assertEqual(reply["settings"]["run"], {"approaches": 2})
        self.assertIsNone(reply["autopilot"])

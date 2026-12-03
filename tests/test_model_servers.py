"""Model servers added on the page (server/model_servers.py)."""

from tests.support import ServerProcessTest

# A server that reports one model, `m`.
STUB = """
import json, threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "m"}]}).encode())

    def log_message(self, *_):
        pass


stub = HTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=stub.serve_forever, daemon=True).start()
"""
FLOW = STUB + """
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.server import models
from aiprover_orchestration.server.app import CONFIG, app, in_data
url = f"http://127.0.0.1:{stub.server_port}/v1"
client = TestClient(app, client=("127.0.0.1", 5))
add = {"name": "mine", "url": url, "api_key": "secret"}
replies = [
    client.post("/api/model-servers", json=add).json(),
    client.post("/api/model-servers", json=add | {"model": "x"}).status_code,
    TestClient(app, client=("8.8.8.8", 5)).post(
        "/api/model-servers", json=add
    ).status_code,
]
listed = client.get("/api/models?page=dev").text
choice = {"provider": "custom", "model": "mine"}
selection = models.validate({"orchestrator": choice, "subagent": choice})
config = models.build_config(CONFIG, selection)
print(json.dumps([replies, "secret" in listed, config["agents"]["prover"],
                  "secret" in json.dumps(config)]))
"""
# Detection: a hosted provider by its key or a signed-in client, a local
# server by its answer, and a port that refuses connections skipped.
DETECT = STUB + """
import socket
from aiprover_orchestration.server import models
from aiprover_orchestration.server.model_servers import custom_servers
with socket.socket() as closed:
    closed.bind(("127.0.0.1", 0))
    refused = closed.getsockname()[1]
models.LOCAL_PORTS = {"dead": refused, "stub": stub.server_port}
models.accounts.account = lambda service: "user" if service == "codex" else None
print(json.dumps([models.detect(), sorted(custom_servers())]))
"""
# A deployment that ./setup connected to no model server: endpoint mode none.
HOSTED_ONLY = """
import json, sys
from pathlib import Path
from aiprover_orchestration import paths

Path(sys.argv[1]).write_text('[endpoint]\\nmode = "none"\\n[proxy]\\nlisten = 18575\\n')
paths.ENDPOINT_FILE = Path(sys.argv[1])
from aiprover_orchestration.server import model_servers
from aiprover_orchestration.server import models
group = model_servers.GPU_GROUPS[model_servers.DEFAULT_GROUP]
prover = json.loads(paths.default_run_config().read_text())["agents"]["prover"]
print(json.dumps([model_servers.DEFAULT_GROUP, group.serverless, paths.default_run_config().name,
                  models.DEFAULT_SELECTION["subagent"]["provider"] == prover["backend"] != "aiprover"]))
"""


class ModelServerTest(ServerProcessTest):
    def test_a_server_is_checked_and_its_key_stays_private(self):
        replies, listed, prover, in_config = self.run_python(FLOW)
        self.assertEqual(replies[0], {"name": "mine", "model": "m"})
        self.assertEqual(replies[1:], [400, 403])
        self.assertFalse(listed or in_config)
        self.assertEqual(prover["backend"], "openai_compatible")
        self.assertTrue(prover["api_key_file"].endswith("mine.key"))

    def test_available_choices_are_detected(self):
        detected, added = self.run_python(DETECT, ANTHROPIC_API_KEY="key", OPENAI_API_KEY="")
        self.assertEqual([choice.split("/")[0] for choice in detected], ["claude", "codex", "custom"])
        # A detected server is named by its port's label, model, and a hash.
        self.assertRegex(detected[2], r"^custom/stub-m-[0-9a-f]{6}$")
        self.assertEqual(added, [detected[2].removeprefix("custom/")])

    def test_a_deployment_without_a_model_server_defaults_to_the_serverless_group(self):
        group, serverless, config, hosted = self.run_python(
            HOSTED_ONLY, str(self.directory / "endpoint.toml"), AIPROVER_SITE=str(self.directory / "no_site.json")
        )
        # Its default prover is the hosted prover of that run configuration.
        self.assertEqual((group, serverless, config, hosted), ("cpu", True, "claude.json", True))

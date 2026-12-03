"""Access to the web server: tokens, sign-ins from the server's machine only,
and requests from other sites or rebound host names."""

import json

from tests.support import ServerProcessTest

# Answers each request of the JSON list given as argument, as
# [method, path, token, headers], with its status code.
REQUESTS = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.server import app as server
server.TOKENS = Path(sys.argv[1])
client = TestClient(server.app, base_url="http://localhost")
codes = []
for method, path, token, headers in json.loads(sys.argv[2]):
    if token:
        headers["Authorization"] = f"Bearer {token}"
    codes.append(client.request(method, path, headers=headers).status_code)
print(json.dumps(codes))
"""


class AccessTest(ServerProcessTest):

    def codes(self, requests: list, **environment) -> list[int]:
        tokens = self.directory / "tokens.json"
        tokens.write_text(json.dumps({"user-token": "user"}))
        return self.run_python(
            REQUESTS, str(tokens), json.dumps(requests), **environment
        )

    def test_tokens(self):
        codes = self.codes(
            [
                ["GET", "/api/runs", "", {}],
                ["GET", "/api/runs", "wrong", {}],
                ["GET", "/api/runs", "user-token", {}],
                ["GET", "/api/projects", "user-token", {}],
            ],
            QUERY_SERVER_AUTH="on",
        )
        self.assertEqual(codes, [401, 401, 200, 200])

    def test_sign_ins_and_model_servers_only_from_the_servers_machine(self):
        # The test client's address is not this machine's.
        codes = self.codes(
            [
                ["POST", "/api/accounts/claude/sign-in", "", {}],
                ["POST", "/api/model-servers", "", {}],
                ["GET", "/api/me", "", {}],
            ],
        )
        self.assertEqual(codes, [403, 403, 200])

    def test_other_sites_and_rebound_names(self):
        codes = self.codes(
            [
                ["GET", "/api/me", "", {}],
                ["GET", "/api/me", "", {"Host": "127.0.0.1:8443"}],
                ["GET", "/api/me", "", {"Host": "attacker.example"}],
                ["GET", "/api/me", "", {"Host": "lab.example.org"}],
                ["POST", "/api/runs/r/resume", "", {"Origin": "http://attacker.example"}],
                ["POST", "/api/runs/r/resume", "", {"Origin": "http://localhost"}],
            ],
            QUERY_SERVER_HOSTS="lab.example.org",
        )
        self.assertEqual(codes, [200, 200, 400, 200, 403, 404])

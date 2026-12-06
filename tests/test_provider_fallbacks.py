"""A project on a self-hosted model never falls back to a hosted provider or
asks for a sign-in it does not need: role fallbacks to the orchestrator
(server/models.py, orchestrator/project.py), stored choices and deleted
servers, sign-in with an API key, and the budget of a model without a price."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from aiprover_orchestration.agents.base import TOKENS_PER_USD, BudgetExhausted
from aiprover_orchestration.agents.claude import cost_usd
from aiprover_orchestration.agents.pool import AgentPool
from tests.support import ServerProcessTest

SETUP = """
import json, tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.orchestrator import project
from aiprover_orchestration.server import app as server, model_servers, models
from tests.support import job
from aiprover_orchestration.paths import RESULTS_DIR
model_servers.add_custom_server("own-server", {"url": "http://localhost:1", "model": "m", "kind": "chat"}, "k")
model_servers.add_custom_server("rented", {"url": "http://localhost:2", "model": "r", "kind": "hosted"}, "k")
local = {"provider": "custom", "model": "own-server"}
out = {}
"""

FALLBACKS = SETUP + """
# Roles without a choice follow the orchestrator; the subagent keeps its default.
chosen = models.validate({"orchestrator": local})
out["roles"] = {role: choice["model"] for role, choice in chosen.items()}
# A choice stored without a reasoning level, and the output limit of the spec.
chat = models.chat_spec("writer", {"provider": "custom", "model": "own-server"}, {"max_output_tokens": 128000})
service = models.chat_spec("writer", {"provider": "claude", "model": "claude-sonnet-5-5"}, {})
out["spec"] = [chat["max_output_tokens"], chat["model"], "effort" in service,
               models.chat_spec("writer", local, {})["max_output_tokens"] == models.CHAT_REPLY_TOKENS]
# The paper's roles take the orchestrator's choice before the hosted defaults.
agents = project.paper_agents({"selection": {"orchestrator": local, "reviewer": {"provider": "codex", "model": "gpt-6.1-sol"}}})
out["paper"] = [[agents[role]["backend"], agents[role]["tools"]] for role in ("writer", "reviewer")]
out["default"] = project.paper_agents({})["writer"]["backend"]
# A deleted server is named, by the function and by the endpoint that needs it.
gone = {"provider": "custom", "model": "gone"}
try:
    models.chat_spec("writer", gone, {})
except ValueError as error:
    out["deleted"] = str(error)
client = TestClient(server.app, base_url="http://localhost")
page = "?page=dev"
client.post("/api/projects" + page, json={"title": "P", "goal": {"kind": "statement", "statement": "S."}, "start": False})
project.update("p", lambda p: p["selection"].update(orchestrator=gone))
reply = client.post("/api/projects/p/tasks" + page, json={"kind": "write"})
out["endpoint"] = [reply.status_code, reply.json()["detail"]]
# Every chat prover has the longer timeout, and no prover sets the call cap;
# a service's prover has tools, a chat server's not.
config = Path(tempfile.mkdtemp()) / "config.json"
config.write_text(json.dumps({"agents": {"orchestrator": {"backend": "claude"}, "prover": {"backend": "aiprover"}}}))
for choice in ({"provider": "custom", "model": "rented"}, local, {"provider": "claude", "model": "m"}):
    prover = models.build_config(config, {"subagent": choice | {"effort": ""}})
    out.setdefault("cap", []).append([prover.get("max_hosted_calls"), prover["agents"]["prover"]["timeout"],
                                      prover["agents"]["prover"]["tools"]])
print(json.dumps(out))
"""

SIGN_IN = SETUP + """
import os
os.environ.pop("OPENAI_API_KEY", None)
server.PER_USER = True
server.accounts.account = lambda service, **_: None
codex = {"orchestrator": {"provider": "codex"}}
def asked():
    try:
        server.require_sign_in(codex)
    except server.HTTPException as error:
        return error.detail["sign_in"]
    return None
before = asked()
os.environ["OPENAI_API_KEY"] = "key"
out["sign_in"] = [before, asked(), models.available("codex"), models.available("claude")]
# The report of a settled run asks for the sign-in of its roles only.
os.environ.pop("OPENAI_API_KEY")
server.store.add(job("done", "finished") | {"status": "proved", "agents": json.dumps(codex)})
(RESULTS_DIR / "done").mkdir(parents=True)
(RESULTS_DIR / "done" / "trace.json").write_text("{}")
client = TestClient(server.app, base_url="http://localhost")
reply = client.post("/api/runs/done/report?page=dev")
out["report"] = [reply.status_code, reply.json()["detail"]["sign_in"] if reply.status_code == 409 else None]
os.environ["OPENAI_API_KEY"] = "key"
out["report"].append(client.post("/api/runs/done/report?page=dev").status_code)
print(json.dumps(out))
"""


class FallbackTest(ServerProcessTest):
    def test_a_self_hosted_selection_stays_self_hosted(self):
        out = self.run_python(FALLBACKS)
        followers = ("orchestrator", "checker", "reviewer", "writer", "escalation")
        with self.subTest("roles without a choice follow the orchestrator"):
            self.assertEqual({role: out["roles"][role] for role in followers}, dict.fromkeys(followers, "own-server"))
            self.assertNotEqual(out["roles"]["subagent"], "own-server")
            self.assertEqual(out["paper"], [["openai_compatible", False], ["codex", False]])
            self.assertEqual(out["default"], "claude")
        with self.subTest("a stored choice is kept and a self-hosted server gets the reply limit, not the spec's"):
            self.assertEqual(out["spec"], [24576, "m", False, True])
        with self.subTest("a deleted server is named"):
            self.assertIn("'gone'", out["deleted"])
            self.assertEqual(out["endpoint"], [409, out["deleted"]])
        with self.subTest("every chat prover has the longer timeout and no call cap; a service's has tools"):
            self.assertEqual(out["cap"], [[None, 5400, False], [None, 5400, False], [None, 5400, True]])

    def test_a_key_replaces_the_sign_in(self):
        out = self.run_python(SIGN_IN, QUERY_SERVER_PER_USER="on")
        self.assertEqual(out["sign_in"], ["codex", None, True, False])
        self.assertEqual(out["report"], [409, "codex", 200])


class UnpricedModelTest(unittest.TestCase):
    def test_tokens_of_a_model_without_a_price_count_toward_the_limit(self):
        self.assertEqual(cost_usd("unlisted-model", 10**6, 10**6), 0.0)
        with TemporaryDirectory() as directory:
            pool = AgentPool({}, Path(directory) / "calls.jsonl", max_hosted_usd=1)
        usage = {"unlisted-model": {"inputTokens": TOKENS_PER_USD, "outputTokens": 0, "costUSD": 0.0}}
        pool._accumulate("writer", True, usage)
        with self.assertRaises(BudgetExhausted):
            pool.check_spend_limit()


if __name__ == "__main__":
    unittest.main()

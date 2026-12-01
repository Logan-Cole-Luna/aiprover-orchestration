"""Credentials: which processes receive them, how keys are read, and that
none reaches a trace or a request the web server should refuse."""

import os
from unittest import mock

from aiprover_orchestration.agents.aiprover import AIProverAgent
from aiprover_orchestration.agents.openai_compatible import OpenAICompatibleAgent
from aiprover_orchestration.utils.environment import load_dotenv, without_secrets
from tests.support import ServerProcessTest, TemporaryDirectoryTest

SECRETS = {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o", "HF_TOKEN": "h",
           "LEANDEX_API_KEY": "l", "PATH": "/bin", "CLAUDE_AUTH": "subscription"}


class EnvironmentTest(TemporaryDirectoryTest):

    def test_each_process_keeps_only_its_own_credentials(self):
        self.assertEqual(without_secrets(env=SECRETS), {"PATH": "/bin", "CLAUDE_AUTH": "subscription"})
        claude = without_secrets(keep=("ANTHROPIC_", "CLAUDE_"), env=SECRETS)
        self.assertIn("ANTHROPIC_API_KEY", claude)
        self.assertNotIn("OPENAI_API_KEY", claude)

    def test_the_prover_harness_receives_no_provider_key(self):
        config = self.directory / "harness.toml"
        config.write_text('[endpoint]\napi_base = "http://127.0.0.1:9/v1"\n'
                          f'[runtime]\nwork_root = "{self.directory}"\n')
        with mock.patch.dict(os.environ, SECRETS):
            agent = AIProverAgent("aiprover", str(config))
        self.assertNotIn("ANTHROPIC_API_KEY", agent.env)
        self.assertNotIn("OPENAI_API_KEY", agent.env)
        self.assertEqual(agent.env["LEANDEX_API_KEY"], "l")

    def test_keys_are_read_stripped_and_never_recorded(self):
        key = self.directory / "key"
        key.write_text("secret-value\n")
        agent = OpenAICompatibleAgent("m", api_key_file=str(key), api_key="stray")
        self.assertEqual(agent.api_key, "secret-value")
        self.assertNotIn("secret-value", str(agent.describe()))
        self.assertEqual(agent.describe()["api_key"], "<redacted>")
        with mock.patch.dict(os.environ, {"PROVIDER_KEY": " from-env "}):
            self.assertEqual(OpenAICompatibleAgent("m", api_key_env="PROVIDER_KEY").api_key, "from-env")
        with self.assertRaises(ValueError):
            OpenAICompatibleAgent("m", api_key_env="UNSET_PROVIDER_KEY")

    def test_dotenv_fills_only_unset_variables(self):
        dotenv = self.directory / ".env"
        dotenv.write_text('# comment\nexport FIRST_VALUE="one"\nSECOND_VALUE=two\n')
        with mock.patch.dict(os.environ, {"SECOND_VALUE": "kept"}):
            load_dotenv(dotenv)
            self.assertEqual((os.environ["FIRST_VALUE"], os.environ["SECOND_VALUE"]), ("one", "kept"))
        os.environ.pop("FIRST_VALUE", None)


# Adds an unreachable model server from this machine, once directly and once
# as a reverse proxy forwards it, and prints both statuses.
ADD_SERVER = """
import json
from fastapi.testclient import TestClient
from aiprover_orchestration.server.app import app
client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5))
body = {"name": "probe", "url": "http://127.0.0.1:9/v1", "api_key": "k"}
print(json.dumps([
    client.post("/api/model-servers", json=body).status_code,
    client.post("/api/model-servers", json=body, headers={"X-Forwarded-For": "203.0.113.5"}).status_code,
]))
"""


class ForwardedRequestTest(ServerProcessTest):

    def test_a_forwarded_request_is_no_local_administrator(self):
        direct, forwarded = self.run_python(ADD_SERVER)
        self.assertEqual(direct, 400)  # local: checked, and the server does not answer
        self.assertEqual(forwarded, 403)

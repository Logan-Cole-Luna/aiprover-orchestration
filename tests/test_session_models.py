"""Sessions of Explore and Review run on the models the project selected."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from aiprover_orchestration.agents.base import Completion
from aiprover_orchestration.agents.openai_compatible import OpenAICompatibleAgent
from aiprover_orchestration.orchestrator import project_tasks
from aiprover_orchestration.server import app, models

CUSTOM = {"provider": "custom", "model": "mine", "effort": ""}
CLAUDE = {"provider": "claude", "model": "claude-sonnet-5-5", "effort": "medium"}
CODEX = {"provider": "codex", "model": "gpt-x", "effort": ""}
LIST_CALL = {"role": "assistant", "tool_calls": [{"id": "1", "function": {
    "name": "list_files", "arguments": json.dumps({"pattern": "*"})}}]}
SERVER = {"url": "http://localhost:1", "model": "local-model", "kind": "general"}


def fake_server(folder):
    """The server `mine`, whose key file is empty."""
    key = Path(folder) / "mine.key"
    key.write_text("")
    return mock.patch.multiple(models, custom_servers=lambda: {"mine": SERVER}, key_file=lambda name: key)


def project_on(choice, **settings):
    return {"selection": {"orchestrator": choice}, "settings": settings}


class SessionRoutingTest(unittest.TestCase):
    def run_session(self, project, folder):
        """The command that `session` runs, with the client faked."""
        commands = []

        def run_group(command, **options):
            commands.append(command)
            (Path(folder) / "report.md").write_text("report")
            return mock.Mock(stdout=json.dumps({"type": "result", "result": ""}))

        with mock.patch.object(project_tasks, "run_group", run_group), \
                mock.patch.object(project_tasks, "make_lean_project"):
            project_tasks.session(project, Path(folder), "prompt", 1.0, [])
        return commands[0]

    def test_a_claude_session_takes_the_model_and_effort_of_the_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            command = self.run_session(project_on(CLAUDE), folder)
            plain = self.run_session(project_on(CLAUDE | {"effort": ""}), folder)
        self.assertEqual(command[command.index("--model") + 1], "claude-sonnet-5-5")
        self.assertEqual(command[command.index("--effort") + 1], "medium")
        self.assertNotIn("--effort", plain)

    def test_a_codex_session_takes_its_model_and_effort(self):
        with tempfile.TemporaryDirectory() as folder:
            high = self.run_session(project_on(CODEX | {"effort": "low"}), folder)
            none = self.run_session(project_on(CODEX), folder)
        self.assertEqual(high[high.index("-m") + 1], "gpt-x")
        self.assertIn('model_reasoning_effort="low"', high)
        self.assertFalse(any("model_reasoning_effort" in word for word in none))

    def test_a_session_role_overrides_the_orchestrator(self):
        project = project_on(CUSTOM, sessions={"referee": CLAUDE})
        self.assertEqual(project_tasks.session_choice(project | {"role": "referee"}), CLAUDE)
        self.assertEqual(project_tasks.session_choice(project | {"role": "explorer"}), CUSTOM)

    def test_a_project_that_selected_nothing_takes_its_service_default(self):
        self.assertEqual(project_tasks.session_choice({})["provider"], "claude")
        self.assertEqual(project_tasks.session_choice({"service": "codex"})["provider"], "codex")


class SignInTest(unittest.TestCase):
    def needed(self, project, **options):
        with mock.patch.object(app, "PER_USER", True), \
                mock.patch.object(models, "available", lambda service: False):
            try:
                app.require_sign_in(project_tasks.session_selection(project, **options))
            except HTTPException as error:
                return error.detail["sign_in"]
        return None

    def test_a_custom_only_project_needs_no_sign_in(self):
        self.assertIsNone(self.needed(project_on(CUSTOM)))

    def test_hosted_sessions_name_their_provider(self):
        self.assertEqual(self.needed(project_on(CLAUDE)), "claude")
        self.assertEqual(self.needed(project_on(CUSTOM, sessions={"explorer": CODEX})), "codex")

    def test_a_task_without_a_referee_asks_only_for_the_explorer(self):
        project = project_on(CUSTOM, sessions={"referee": CLAUDE})
        self.assertEqual(self.needed(project), "claude")
        self.assertIsNone(self.needed(project, referee=False))


class ChatSessionTest(unittest.TestCase):
    def test_a_custom_model_writes_the_report_with_the_session_tools(self):
        replies = iter([
            {"role": "assistant", "tool_calls": [{"id": "1", "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": "report.md", "content": "Found it."})}}]},
            {"role": "assistant", "content": "done"},
        ])
        sent = []

        def post(self, messages, tools, deadline):
            sent.append([tool["function"]["name"] for tool in tools])
            return {"choices": [{"message": next(replies)}], "usage": {"prompt_tokens": 10}}

        spent = []
        with tempfile.TemporaryDirectory() as folder, \
                fake_server(folder), \
                mock.patch.object(OpenAICompatibleAgent, "_post", post), \
                mock.patch.object(project_tasks, "make_lean_project"):
            report = project_tasks.session(project_on(CUSTOM), Path(folder), "prompt", 1.0, spent)
        self.assertEqual(report, "Found it.")
        self.assertIn("lean_check", sent[0])
        self.assertIn("write_file", sent[0])
        # A self-hosted model costs nothing.
        self.assertEqual(spent, [0.0])

    def test_a_session_that_reaches_its_turn_limit_without_a_report_says_so(self):
        post = lambda self, messages, tools, deadline: {"choices": [{"message": LIST_CALL}]}
        with tempfile.TemporaryDirectory() as folder, \
                fake_server(folder), \
                mock.patch.object(OpenAICompatibleAgent, "_post", post), \
                mock.patch.object(project_tasks, "make_lean_project"):
            with self.assertRaisesRegex(RuntimeError, "turn limit"):
                project_tasks.session(project_on(CUSTOM), Path(folder), "prompt", 0.1, [])


class ChatSessionLimitTest(unittest.TestCase):
    def test_a_chat_session_at_its_time_limit_leaves_no_reply_for_the_curator(self):
        timeout = lambda self, messages, tools, deadline: Completion(error="connection error: timed out", retryable=True)
        for written in (True, False):
            with self.subTest(written=written), tempfile.TemporaryDirectory() as folder, \
                    fake_server(folder), mock.patch.object(OpenAICompatibleAgent, "_post", timeout), \
                    mock.patch.object(project_tasks.time, "sleep"), \
                    mock.patch.object(project_tasks, "make_lean_project"):
                if written:
                    (Path(folder) / "report.md").write_text("partial")
                run = lambda: project_tasks.session(project_on(CUSTOM), Path(folder), "p", 1.0, [])
                if written:
                    self.assertEqual(run(), "partial")
                else:
                    self.assertRaises(RuntimeError, run)
                self.assertFalse((Path(folder) / "reply.md").exists())

    def test_a_token_stop_is_reported_as_one(self):
        post = lambda self, messages, tools, deadline: {
            "choices": [{"message": LIST_CALL}], "usage": {"prompt_tokens": 10**6}}
        server = SERVER | {"kind": "hosted"}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.multiple(models, custom_servers=lambda: {"mine": server},
                                    key_file=lambda name: Path(folder) / "none.key"), \
                mock.patch.object(OpenAICompatibleAgent, "_post", post), \
                mock.patch.object(project_tasks, "make_lean_project"):
            (Path(folder) / "none.key").write_text("")
            with self.assertRaisesRegex(RuntimeError, "spending limit"):
                project_tasks.session(project_on(CUSTOM), Path(folder), "p", 1.0, [])

    def test_only_a_hosted_server_keeps_the_larger_output_limit(self):
        big = {"max_output_tokens": 128000}
        with tempfile.TemporaryDirectory() as folder:
            for kind, expected in (("general", models.CHAT_REPLY_TOKENS), ("hosted", 128000)):
                with mock.patch.multiple(models, custom_servers=lambda: {"mine": SERVER | {"kind": kind}},
                                         key_file=lambda name: Path(folder) / "k"):
                    agent = models.chat_spec("writer", CUSTOM, big)
                self.assertEqual(agent["max_output_tokens"], expected)

    def test_the_autopilot_checks_the_paper_roles_too(self):
        project = project_on(CUSTOM) | {"selection": {"orchestrator": CUSTOM, "writer": CLAUDE}}
        with mock.patch.object(app, "PER_USER", True), \
                mock.patch.object(models, "available", lambda service: False), \
                mock.patch.object(models, "custom_servers", lambda: {"mine": SERVER}):
            with self.assertRaises(HTTPException) as caught:
                app.require_sign_in(app.autopilot_selection(project))
        self.assertEqual(caught.exception.detail["sign_in"], "claude")

    def test_inherited_choices_drop_the_orchestrators_tools(self):
        selection = {"orchestrator": CLAUDE | {"tools": True, "judge_tools": True}}
        checked = models.validate(selection)
        self.assertFalse(checked["checker"]["tools"])
        self.assertFalse(checked["writer"]["tools"])
        self.assertTrue(checked["orchestrator"]["tools"])


if __name__ == "__main__":
    unittest.main()

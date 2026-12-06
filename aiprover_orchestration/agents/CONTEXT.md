# agents

This package provides the model backends and the pool that routes each role's calls to them. A role (orchestrator, checker, prover, reviewer, writer) is served by an agent built from a specification in the run configuration, as described in the docstring of `pool.py`.

| Module | Responsibility |
| --- | --- |
| `base.py` | The interface every backend implements, and the shared errors |
| `pool.py` | Construction of agents from specifications, and routing of role calls |
| `claude.py`, `claude_cli.py` | Claude through the Anthropic API or the `claude` CLI |
| `codex_cli.py` | Codex through the `codex` CLI |
| `openai_compatible.py` | Any OpenAI-compatible chat endpoint, including self-hosted models |
| `aiprover.py` | The AIProver harness as a prover backend |
| `common.py`, `session_tools.py` | Lean tools and the tools of sessions on models without their own |

The package depends on `lean`, `utils`, `paths.py`, and `limits.py`. It must not depend on `orchestrator`; the imports of `orchestrator/trace.py` in `common.py` and `pool.py` are known violations, and those definitions should move into this package or into `utils`.

A change must preserve the following invariants. First, a new backend implements `base.py` and is registered in `pool.py`, and no logic elsewhere may test for a particular model name. Second, calls that fail on an account's usage limit or on a provider refusal raise `AgentLimitReached` or `AgentRefusal` of `base.py`, so that the run does not record them as its own failures. Third, hosted calls acquire their slots from `limits.py`. Finally, a hosted provider's key reaches a backend through the environment of the process (`paths.py` loads `.env` into it) or through the client's own sign-in, whereas the key of a model server added on the page lies in a private file under the state directory (`server/model_servers.py`), which `openai_compatible.py` reads through `api_key_file`; no key is ever written to a tracked file.

The relevant tests are `test_provider_fallbacks`, `test_session_models`, `test_session_reasoning`, `test_session_tools`, `test_context_elision`, `test_offline`, `test_source`, `test_limits`, and `test_budget`.

# Configuration

## Run configs

A run config (`configs/orchestrator/*.json`) gives each role a backend and a
model, and the settings in which the run departs from the defaults of
`orchestrator/config.py`, where each setting is documented; the command line
accepts each setting as an option (`--max-replans 3`). The roles are as
follows.

| Role | Task |
| --- | --- |
| `orchestrator` | Formalizes the problem, plans the proof as lemmas, and takes the lemmas that the prover could not prove |
| `checker` | Audits each formal statement against the informal one and judges each sketch |
| `reviewer` | Referees the verified file against the source; a run is proved only if the reviewer finds it faithful |
| `writer` | Writes the report and the informal proof |
| `prover` | Proves each lemma; the backend `aiprover` runs the AIProver harness on the site's model server |

Each role is an object with the following fields.

| Field | Meaning |
| --- | --- |
| `backend` | `claude` or `codex` (the provider's client), `openai_compatible` (any server with that API), or `aiprover` (the harness) |
| `model` | The model name; the AIProver server is served as `aiprover` |
| `base_url` | Address of an `openai_compatible` role; `http://127.0.0.1:18575/v1` is the model server of the default GPU group |
| `group` | GPU group of `configs/site.json` whose server hosts an `openai_compatible` model |
| `api_key_env`, `api_key_file` | The variable, or the absolute path of a file, that holds the key of an external API |
| `tools` | Whether the role may use the Lean tools |
| `effort` | Reasoning effort of a hosted role |
| `timeout` | Seconds allowed for one call; for the prover, for one job |
| `max_output_tokens` | Tokens allowed in one reply |
| `config`, `max_turns` | Prover only: the harness configuration and the turns of one session |
| `phases` | Overrides for the phases of a role whose names start with the key, such as `judge` or `escalation` |

| Backend | Serves |
| --- | --- |
| `claude` | Claude Code with its subscription, or the API when `ANTHROPIC_API_KEY` is set (`CLAUDE_AUTH=subscription\|api` overrides) |
| `codex` | Codex with its login |
| `openai_compatible` | Any server with that API, with Lean tools if `tools` is set |
| `aiprover` | The AIProver harness on a model server (prover only) |

Any backend serves any chat role, including the orchestrator and its
escalations, and the prover, which then proves each lemma in chat sessions
with Lean tools instead of AIProver jobs. A prover of a service, as the
orchestrator, works with Lean tools, a shell, and the project's files (its
reports and scripts), so that it may compute and check what a proof needs;
a prover on a chat server receives them when its `tools` is set. Every model passes through the same
orchestration, and only the backend layer (`aiprover_orchestration/agents/`)
depends on the model: it sends each call, reads each reply, and runs the
sessions of projects in a provider's command-line client where one exists.
Consequently, the settings of the proving phase apply to every prover:
`attempts_per_lemma` bounds the failed attempts on a lemma statement,
`escalation_after` sets the failed attempts after which a lemma goes to the
orchestrator, `max_lemma_retries` bounds the retries that the orchestrator
grants, `early_revision` escalates a lemma once its attempts are spent, and
`prover_guidance` selects the informal proof that each attempt receives. The
earlier names of these settings, prefixed `aiprover_`, are still accepted.
A chat prover's call has a time limit of 5400 seconds, whichever server
answers it, and the run's limit on hosted-model calls, `max_hosted_calls`,
is the same for every choice of models (0, the default, for none).

The default model of each role on a hosted service is the model of that role
in the service's run config (`configs/orchestrator/claude.json`,
`configs/orchestrator/codex.json`); a service without one defaults to the
first model it offers. Costs are reported in tokens, and
in USD where a price is known; a USD limit counts tokens without a price at
100,000 per USD.

## Deployment settings

A deployment's own settings lie in `configs/site.json`, which is untracked;
`AIPROVER_SITE` names another file. Without it, the web server offers the
model server that `./setup` connects (GPU group `local`) and group `cpu`
(no model server), with `configs/orchestrator/default.json`.
`configs/site.example.json` lists every key:

| Key | Meaning |
| --- | --- |
| `served_config` | Run config of the web page, before the chosen models |
| `default_group` | GPU group the page selects first |
| `persistent` | The always-on model server: its group `name`, harness `config` and `proxy_port`, `label`, the `upstream`, `model`, `api_key_file` (the file of the server's key, if it requires one), and `sessions` that per-user servers share, per-run `timeout` and `session_slots`, and its `hardware` key |
| `cluster` | A Slurm cluster reached over an SSH ControlMaster: `host`, `control_socket`, the `submit` command, `partition`, `nodes`, `wall_time`, the `tunnel_config`, and the `checkpoints` a run may select |
| `groups` | GPU groups whose server jobs run on the cluster: `job_name`, `handoff`, `tunnel_config`, `prover_config`, `proxy_port`, `borrows`, `hardware` |
| `hardware` | GPUs and hourly price of each server from a date, for the reported GPU cost |
| `host_address`, `python` | The host and interpreter of per-user servers |

The cluster's `submit` command receives the checkpoint, partition, nodes, and
wall time, with `HANDOFF` and `SBATCH_JOB_NAME` exported; it prints
`Submitted batch job N`, and the job writes `node=<n> port=<p> job=<id>` to
the handoff file. The web server submits a group's job when a run of the
group needs the model, and cancels it after `QUERY_SERVER_IDLE_SECONDS`
without work.

## Limits and access

Concurrency per machine (hosted calls, Lean processes, AIProver sessions)
follows from its memory and processors; `AIPROVER_MAX_HOSTED`,
`AIPROVER_MAX_TOOL_CALLS`, `AIPROVER_MAX_LEAN`, `AIPROVER_MAX_SESSIONS`, and
`AIPROVER_LEAN_MB` override it. `QUERY_SERVER_MAX_RUNS` (default 2) bounds
the runs in progress per GPU group.

The web server shows a landing page at `/`, the page of projects at
`/projects`, which offers every GPU group, model, and dataset, and the Guide
at `/guide`. Without authentication
the server answers only requests from its own machine under an IP address or a
single-label host name such as `localhost`; further names that it answers are
listed in `QUERY_SERVER_HOSTS`, and requests that another site's page sends
are refused. With `QUERY_SERVER_AUTH=on`, every request carries a token of
`configs/server/tokens.json` (`configs/server/tokens.example.json`), and
each user sees and changes only their own runs and projects. Sign-ins to
hosted services and model servers are changed only from the server's own
machine, since every run of the server uses them. The runs that a project's
autopilot or its lifecycle starts are submitted by the server on the
project's behalf, in its owner's name.

## Credentials

Credentials come from the environment or from files outside version
control, readable by their owner only (`chmod 600`), and none is written to a
trace, a log, an export, or a page. The variables may be set in `.env` at the
root of the checkout, a copy of `.env.example` that git ignores; a variable
already set in the environment takes precedence.

| Credential | Where it belongs |
| --- | --- |
| Hosted clients (`claude`, `codex`) | The client's own login (`claude` with `/login`, `codex login`), or `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` |
| Key of an `openai_compatible` role | The variable that the role's `api_key_env` names, or the file of its `api_key_file` |
| Key of the AIProver model server | A file given to `./setup --api-key-file PATH`; the reasoning proxy reads it, and neither the command line nor the harness configuration holds the key |
| Key of a model server added on the page | Entered once on the page and stored in `state/model_servers/` for the server's account only |
| Web server tokens | `configs/server/tokens.json` (`configs/server/tokens.example.json`) |

The page detects the models that the server can use: a hosted provider whose
key is set or whose client is signed in, and the models reported by an
OpenAI-compatible server on the local ports 8000 (vLLM) and 11434 (Ollama),
which are added as model servers. The first of these is the default model of
a new project, and the page remembers the last choice of each role in the
browser and selects it again.

Each client receives only its own provider's credentials, and the AIProver
harness, whose agent shell runs outside the Lean sandbox, receives none.
That shell can nonetheless read the files of the account that runs the
orchestration, among them the logins of the hosted clients, so a shared or
public deployment runs the orchestration under an account of its own that
holds no other credentials. Behind a reverse proxy that terminates TLS, the web server runs
with `--proxy-headers`, so that its login cookie is marked secure.

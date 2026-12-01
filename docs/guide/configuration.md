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
| `api_key_file` | Absolute path of a file with the key of an external API |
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
escalations. Costs are reported in tokens, and in USD where a price is known;
a USD limit counts tokens without a price at 100,000 per USD.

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

The web server has two pages: `/user`, where `/` leads, offers the persistent
group and the runs submitted from it; `/dev` offers every GPU group, model,
and dataset. Without authentication the server answers only requests from
its own machine under an IP address or a single-label host name such as
`localhost`; further names that it answers are listed in
`QUERY_SERVER_HOSTS`, and requests that another site's page sends are
refused. With `QUERY_SERVER_AUTH=on`, every request carries a token of
`configs/server/tokens.json` (`configs/server/tokens.example.json`), runs
await approval, and only the users listed in `QUERY_SERVER_ADMINS` open
`/dev`, approve runs, sign in, and add model servers.

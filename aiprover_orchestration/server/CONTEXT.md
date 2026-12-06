# server

This package serves the web page on which problems are submitted and runs and projects are followed. It also queues runs, starts them locally or as Slurm jobs, and keeps the model servers of each GPU group in step with demand.

| Module | Responsibility |
| --- | --- |
| `app.py` | FastAPI routes: authentication, problems and runs, projects, libraries, settings |
| `jobs.py` | SQLite job store and the queue worker that starts, adopts, and resumes runs |
| `slurm.py` | Runs as Slurm jobs, including node preparation inside the job |
| `model_servers.py` | Model servers of AIProver runs, by GPU group |
| `models.py`, `settings.py` | Models a run may select for each role, and the run settings a submission may set |
| `accounts.py` | Sign-in to Claude and Codex from the page |
| `reasoning_proxy.py`, `egress_proxy.py` | The proxy that records the AIProver model's reasoning, and the TLS relay for compute nodes |
| `static/` | Page assets and vendored libraries |

The package is the top layer and may depend on every other package. No other package should import from it; the imports in `orchestrator/` and `utils/share_results.py` are known violations to remove.

A change must preserve the following invariants. First, runs start in their own session, so that a server restart does not end them, and the worker adopts a live run or resumes a dead one on start. Second, a per-user server (`AIPROVER_ORCHESTRATION_HOME`) keeps its state and credentials in its own home, and no account may read another account's keys or runs. Third, an unauthenticated server refuses host names with a dot that `QUERY_SERVER_HOSTS` does not list, as a defense against DNS rebinding. Finally, `app.py` and `jobs.py` are oversized: new routes belong in new modules, and the intended refactoring splits `app.py` into routers by resource.

The relevant tests are `test_auth`, `test_per_user`, `test_secrets`, `test_accounts`, `test_project_api`, `test_project_requests`, `test_project_archive`, `test_resumption`, `test_model_servers`, `test_reasoning_proxy`, `test_slurm`, `test_settings`, and `test_stores`.

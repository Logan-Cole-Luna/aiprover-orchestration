# lean

This package checks Lean text and builds Lean modules in the Lake workspace (`orchestration_workspace/`), runs those processes in a sandbox, and manages the Lean releases a run can use.

| Module | Responsibility |
| --- | --- |
| `checker.py` | Elaboration of standalone files and builds of library modules |
| `sandbox.py`, `offline.py` | The Landlock or Seatbelt sandbox, and execution without internet access |
| `text.py` | Reading and editing Lean source without elaborating it |
| `layout.py` | Module layout of the workspace |
| `releases.py` | Lean releases other than the repository's pin |
| `tool_check.py` | The `lean-check` command of agents with Lean tools |

The package depends only on `utils`, `paths.py`, and `limits.py`, and it must not import from any higher layer.

A change must preserve the following invariants. First, every check passes two layers: text containing a construct that runs code (`EXECUTION_PATTERNS`) is rejected unelaborated, and Lean always runs under `sandbox.py`. Second, the sandbox fails closed, so that without kernel support it refuses to run the command. Third, module files are written and built under one file lock, whereas standalone checks run concurrently without the Lake build lock. Finally, the number and memory of concurrent Lean processes are bounded by `limits.py`.

The relevant tests are `test_lean_gate`, `test_sandbox`, `test_text`, `test_releases`, `test_termination`, and `test_offline`.

"""The environment of the processes the orchestration starts: the variables
of `.env` loaded once, and secrets withheld from each process that does not
need them."""

import os
import re
from pathlib import Path

# Names of variables that hold credentials: provider keys and tokens.
SECRET = re.compile(r"(API_KEY|_TOKEN|SECRET|PASSWORD)$|^(ANTHROPIC|OPENAI)_")


def without_secrets(keep: tuple[str, ...] = (), env: dict | None = None) -> dict:
    """`env` (by default this process's) without credentials, except those
    whose names start with a prefix of `keep`: a provider's client keeps its
    own key, and a prover's shell keeps none."""
    env = os.environ if env is None else env
    return {
        name: value
        for name, value in env.items()
        if (keep and name.startswith(keep)) or not SECRET.search(name)
    }


def load_dotenv(path: Path) -> None:
    """Set the variables of a `.env` file (`NAME=value` lines; `#` comments;
    optional quotes) that the environment does not already set."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.removeprefix("export ").split("=", 1)
        name, value = name.strip(), value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value

"""Interface shared by all model backends."""

import re
import threading
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

# HTTP statuses of transient failures, retried by every backend.
RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
# Cache fields of a call's usage and the totals they add to.
CACHE_USAGE_KEYS = {
    "cacheReadInputTokens": "cache_read_tokens",
    "cacheCreationInputTokens": "cache_creation_tokens",
}
# Tokens are the unit that every backend reports. A USD limit converts them
# where a backend reports no price: 78 retained runs ($968 at list prices) used
# 104,000 billed tokens per USD. A cached token is billed at about a tenth of
# an input token by the providers in use.
# Options whose values are credentials, never written to a trace.
SENSITIVE_OPTION = re.compile(r"(^|_)(api_key|key|token|secret|password)$")
TOKENS_PER_USD = 100_000
# The time limit (s) of a call to a model that answers a whole document.
CHAT_TIMEOUT = 2400
CACHED_TOKEN_WEIGHT = 0.1
# Turns a USD limit allows a call that reports its tokens only at the end: the
# rate of the escalation phase's limits (configs/orchestrator/orchestrator_phases.json).
TURNS_PER_USD = 20


def billed_tokens(usage: dict) -> int:
    """The tokens of a call's usage, weighted as they are billed."""
    return round(
        int(usage.get("inputTokens") or 0)
        + int(usage.get("outputTokens") or 0)
        + int(usage.get("cacheCreationInputTokens") or 0)
        + CACHED_TOKEN_WEIGHT * int(usage.get("cacheReadInputTokens") or 0)
    )


def retry_after_seconds(value: str | None) -> float | None:
    """The wait a `Retry-After` header asks for: seconds or an HTTP date."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def add_usage(totals: dict[str, dict], model_usage: dict[str, dict]) -> None:
    """Add a call's `Completion.usage` to per-model totals of input and
    output tokens, cache tokens (where reported) and cost."""
    for model_id, usage in model_usage.items():
        total = totals.setdefault(
            model_id,
            {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0},
        )
        total["input_tokens"] += int(usage.get("inputTokens") or 0)
        total["output_tokens"] += int(usage.get("outputTokens") or 0)
        for key, total_key in CACHE_USAGE_KEYS.items():
            if usage.get(key):
                total[total_key] = total.get(total_key, 0) + int(usage[key])
        total["cost_usd"] += float(usage.get("costUSD") or 0.0)


@dataclass
class Completion:
    """Result of one model call.

    `usage` maps each model id that served the call to a dict with the keys
    `inputTokens`, `outputTokens` and `costUSD` (one naming for all
    backends, so that traces are uniform). Backends with prompt caching add
    `cacheReadInputTokens` and `cacheCreationInputTokens`.
    """

    text: str = ""
    usage: dict[str, dict] = field(default_factory=dict)
    error: str | None = None
    retryable: bool = False
    retry_after_s: float | None = None
    # Declined by the provider's safety classifier. A refused call is billed
    # and the same prompt is refused again, so it is never retried.
    refused: bool = False
    # Stopped at the call's spend, turn or reply-length limit. It is billed
    # and the same prompt reaches the limit again, so it is never retried.
    limited: bool = False


@dataclass
class SessionEnd:
    """How a session in a model's command-line client ended: its last
    message, its cost, its failure, the limit that stopped it ("turns" or
    "budget"), and its tool calls, by name where the client reports them,
    else by number (`turns`)."""

    text: str = ""
    cost_usd: float = 0.0
    error: str | None = None
    limit: str = ""
    tool_calls: list[str] = field(default_factory=list)
    turns: int = 0


class AgentCallError(RuntimeError):
    """A model call that failed after all retries (an infrastructure failure)."""


class AgentRefusal(AgentCallError):
    """A model call declined by the provider's safety classifier."""


class AgentLimitReached(AgentCallError):
    """A model call stopped at its spend, turn or reply-length limit."""


class BudgetExhausted(RuntimeError):
    """The run's budget of billed hosted-model calls is spent."""


class Terminated(BaseException):
    """The run was terminated (`stop_run`) while work was pending."""


# Set when the run is terminated: model calls, Lean checks and AIProver jobs
# in flight end or are cancelled, and none starts. Worker threads would
# otherwise finish their work and hold the process open.
STOPPING = threading.Event()


def stop_run() -> None:
    STOPPING.set()


def raise_if_stopping() -> None:
    if STOPPING.is_set():
        raise Terminated


class Agent:
    """A model endpoint that answers one prompt under one system prompt.

    Subclasses implement `complete_once`; retrying and recording are handled
    by `AgentPool`. Backend-specific options arrive as keyword arguments from
    the role's specification.
    """

    backend = "abstract"
    # Calls billed by a provider (Claude, OpenAI, a hosted model server),
    # which the pool meters against the run's limits.
    billed = False
    # Prompts carry no other model's reasoning: the provider's safeguards
    # refuse such prompts, and refused calls are billed.
    refuses_reasoning = False
    # Lean tools, with which a call also elaborates Lean on this machine.
    tools = False
    # A session in the backend's client has file and shell tools of its own,
    # in place of those of agents/session_tools.py.
    builtin_tools = False
    # Prometheus metrics of the model server, where the backend has one.
    metrics_url: str | None = None

    def __init__(self, model: str, max_retries: int = 5, **options):
        self.model = model
        self.max_retries = max_retries
        self.options = options
        # A specification may set either property; `hosted`, a model served
        # by a provider, sets both.
        hosted = options.get("hosted")
        for name in ("billed", "refuses_reasoning"):
            default = getattr(self, name) if hosted is None else hosted
            setattr(self, name, options.get(name, default))
        # Variant agents by phase-label prefix (the spec's `phases`).
        self.phase_agents: dict[str, "Agent"] = {}

    def complete_once(self, prompt: str, system_prompt: str) -> Completion:
        raise NotImplementedError

    def for_phase(self, phase: str) -> "Agent":
        """The variant whose prefix is the longest match of `phase`, or this
        agent."""
        matches = [
            prefix for prefix in self.phase_agents if phase.startswith(prefix)
        ]
        return self.phase_agents[max(matches, key=len)] if matches else self

    def describe(self) -> dict:
        """The agent as the trace records it; an option named like a
        credential is recorded without its value."""
        description = {
            "backend": self.backend,
            "model": self.model,
            **{
                name: "<redacted>" if SENSITIVE_OPTION.search(name) else value
                for name, value in self.options.items()
            },
        }
        if self.phase_agents:
            description["phases"] = {
                prefix: agent.describe()
                for prefix, agent in self.phase_agents.items()
            }
        return description

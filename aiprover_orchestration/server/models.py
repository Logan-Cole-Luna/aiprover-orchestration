"""Models a run may use for each of its roles.

A selection is `{"provider": ..., "model": ..., "effort": ...}` with provider
"claude", "codex", "aiprover", or "custom" (a server added on the page, which
`model` names). `tools` is whether a role other than the subagent has Lean
tools; the orchestrator's `judge_tools` covers its formalization and sketch
judges. They default to on for the orchestrator of a service and to off
otherwise, since a chat server may not support tool calls.
For Claude and Codex, `model` is a model id and `effort` a reasoning level the
model accepts (empty = the model default). For AIProver, `model` is a version, whose
checkpoint a server job must serve (or the persistent server's version), and `effort` is empty: the
reasoning of the model is not configurable.

Roles (pipeline name in parentheses): the orchestrator (orchestrator) formalizes,
sketches and repairs; the checker judges the formalization against the
informal statement; the reviewer, an independent model, judges the finished
proof; the writer writes the LaTeX report; the subagent (prover) proves the
lemmas; the escalation follows the orchestrator unless chosen. A role absent from
a stored selection keeps the served config's model.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import accounts
from ..agents.base import CHAT_TIMEOUT
from ..paths import default_run_config, hosted_only
from ..utils.vocabulary import modernize
from .model_servers import (
    CHECKPOINTS,
    DEFAULT_GROUP,
    GPU_GROUPS,
    PERSISTENT,
    PERSISTENT_GROUP,
    custom_harness_config,
    add_custom_server,
    custom_servers,
    key_file,
    server_endpoint,
    PROBE_ERRORS,
    served_models,
)

EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = {
    "claude-opus-5-5": {"label": "Opus 5.5", "efforts": EFFORTS},
    "claude-sonnet-5-5": {"label": "Sonnet 5.5", "efforts": EFFORTS},
    "claude-haiku-4-5-20251001": {"label": "Haiku 4.5", "efforts": ()},
}
CODEX_MODELS = {
    "gpt-6.1-sol": {"label": "GPT-6.1 Sol", "efforts": EFFORTS},
    "gpt-6-astra": {"label": "GPT-6 Astra", "efforts": EFFORTS},
    "gpt-6.1-terra": {"label": "GPT-6.1 Terra", "efforts": EFFORTS},
}
# Services with a sign-in, each with its models.
SERVICE_MODELS = {"claude": CLAUDE_MODELS, "codex": CODEX_MODELS}
# The checkpoints that the cluster's server jobs serve, and the persistent
# server's version, named after its group.
AIPROVER_VERSIONS = {name: f"AIProver {name} (server job)" for name in CHECKPOINTS} | {
    PERSISTENT_GROUP: PERSISTENT.get("label", "AIProver (persistent server)")
}

def default_prover() -> dict:
    """The prover of a run that names none: on a deployment without a model
    server, the hosted prover of its run configuration; else AIProver."""
    if not hosted_only():
        return {"provider": "aiprover", "model": next(iter(CHECKPOINTS), PERSISTENT_GROUP), "effort": ""}
    prover = json.loads(default_run_config().read_text())["agents"]["prover"]
    return {"provider": prover["backend"], "model": prover["model"], "effort": prover.get("effort", "")}


DEFAULT_SELECTION = {
    "orchestrator": {
        "provider": "claude",
        "model": "claude-opus-5-5",
        "effort": "high",
        "tools": True,
        "judge_tools": False,
    },
    "checker": {
        "provider": "claude",
        "model": "claude-sonnet-5-5",
        "effort": "",
    },
    "reviewer": {
        "provider": "claude",
        "model": "claude-opus-5-5",
        "effort": "high",
    },
    "writer": {
        "provider": "claude",
        "model": "claude-opus-5-5",
        "effort": "high",
    },
    "subagent": default_prover(),
}
ROLES = {
    "orchestrator": "orchestrator",
    "checker": "checker",
    "reviewer": "reviewer",
    "writer": "writer",
    "subagent": "prover",
}
# Roles served by a phase of the orchestrator, by the phase-label prefix they set
# the model of.
PHASE_ROLES = {"escalation": "escalation"}
SELECTABLE_ROLES = (*ROLES, *PHASE_ROLES)
# Roles without a choice that follow the orchestrator's: the pipeline gives its
# reviewer and writer the orchestrator's specification, and the checker and
# the phases are its own calls. The subagent keeps the served config's prover.
ORCHESTRATOR_ROLES = ("checker", "reviewer", "writer", *PHASE_ROLES)
ROLE_LABELS = {"escalation": "Escalation"}
ROLE_DESCRIPTIONS = {
    "orchestrator": "Formalizes, sketches the proof and repairs",
    "checker": "Judges the formalization against the statement",
    "reviewer": "Independently judges the finished proof",
    "writer": "Writes the LaTeX report",
    "subagent": "Proves the lemmas",
    "escalation": "Answers escalations: proves, splits, restates or retries stuck lemmas",
}

# Chat roles reach AIProver through the reasoning proxy of the default
# group, as the prover's harness does.
AIPROVER_ENDPOINT = GPU_GROUPS[DEFAULT_GROUP].endpoint
AIPROVER_SERVED_MODEL = "aiprover"
CHAT_REPLY_TOKENS = 24576
# Hosted-model calls per run: the served config limits them for a hosted
# orchestrator and checker; a hosted subagent makes one call per lemma attempt
# as well.
HOSTED_SUBAGENT_CALL_LIMIT = 40
SUBAGENT_TIMEOUT = 5400


# The key that makes a hosted provider available, and the ports of local
# OpenAI-compatible servers (vLLM, Ollama) that are probed for their models.
HOSTED_KEYS = {"claude": "ANTHROPIC_API_KEY", "codex": "OPENAI_API_KEY"}
LOCAL_PORTS = {"vllm": 8000, "ollama": 11434}
PROBE_SECONDS = 0.5
DETECT_CACHE_SECONDS = 30
detected_at, detected = float("-inf"), []


def available(provider: str) -> bool:
    """Whether a hosted provider needs no further sign-in: its key is in the
    environment (`.env` included) or its client is signed in."""
    return bool(os.environ.get(HOSTED_KEYS[provider]) or accounts.account(provider))


def detect() -> list[str]:
    """The choices (`provider/model`) usable now, by preference: hosted
    providers with a key in the environment (`.env` included) or a signed-in
    client, then the models of local servers, each added as a model server
    unless one with its address and model exists. The
    result is kept briefly so that the probes do not slow the page."""
    global detected_at, detected
    if time.monotonic() - detected_at > DETECT_CACHE_SECONDS:
        detected = [
            f"{provider}/{next(iter(SERVICE_MODELS[provider]))}"
            for provider in HOSTED_KEYS
            if available(provider)
        ]
        for label, port in LOCAL_PORTS.items():
            url = f"http://127.0.0.1:{port}/v1"
            try:
                served = served_models(url, timeout=PROBE_SECONDS)
            except PROBE_ERRORS:
                continue
            known = {(s["url"], s["model"]): name for name, s in custom_servers().items()}
            for model in served:
                name = known.get((url, model))
                if not name:
                    # A short hash keeps models whose names agree once cut
                    # apart, and away from a server added by hand.
                    digest = hashlib.sha1(f"{url} {model}".encode()).hexdigest()[:6]
                    name = f"{label}-{re.sub(r'[^A-Za-z0-9_-]', '_', model)[:30]}-{digest}"
                    add_custom_server(name, {"url": url, "model": model, "kind": "general"}, "")
                detected.append(f"custom/{name}")
        detected_at = time.monotonic()
    return detected


def catalog() -> dict:
    """What the page offers, for `GET /api/models`."""
    return {
        "detected": detect(),  # first: it adds the local servers listed below
        **{
            service: [
                {
                    "model": model,
                    "label": info["label"],
                    "efforts": list(info["efforts"]),
                }
                for model, info in service_models.items()
            ]
            for service, service_models in SERVICE_MODELS.items()
        },
        "aiprover": [
            {"model": version, "label": label}
            for version, label in AIPROVER_VERSIONS.items()
        ],
        "servers": [
            {"name": name, "kind": server["kind"], "model": server["model"]}
            for name, server in custom_servers().items()
        ],
        "roles": [
            {
                "role": role,
                "label": ROLE_LABELS.get(role, role.capitalize()),
                "description": ROLE_DESCRIPTIONS[role],
            }
            for role in SELECTABLE_ROLES
        ],
        "phase_roles": list(PHASE_ROLES),
        "default": DEFAULT_SELECTION,
    }


def validate(selection: dict) -> dict:
    """The normalized selection of both roles; ValueError names the problem."""
    normalized = {}
    for role in SELECTABLE_ROLES:
        choice = (
            selection.get(role)
            or (role in ORCHESTRATOR_ROLES and selection.get("orchestrator"))
            or DEFAULT_SELECTION.get(role)
            or DEFAULT_SELECTION["orchestrator"]
        )
        if role in ("checker", "reviewer", "writer") and not selection.get(role):
            # An inherited choice has the orchestrator's models, not its tools.
            choice = {k: v for k, v in choice.items() if k not in ("tools", "judge_tools")}
        provider, model, effort = (
            choice.get(key) or "" for key in ("provider", "model", "effort")
        )
        if provider in SERVICE_MODELS:
            service_models = SERVICE_MODELS[provider]
            if model not in service_models:
                raise ValueError(f"{role}: unknown {provider} model {model!r}")
            if effort and effort not in service_models[model]["efforts"]:
                raise ValueError(
                    f"{role}: {service_models[model]['label']} has no "
                    f"reasoning level {effort!r}"
                )
        elif provider == "aiprover":
            if model not in AIPROVER_VERSIONS:
                raise ValueError(f"{role}: unknown AIProver version {model!r}")
            effort = ""
        elif provider == "custom":
            if model not in custom_servers():
                raise ValueError(f"{role}: unknown model server {model!r}")
            effort = ""
        else:
            raise ValueError(f"{role}: unknown provider {provider!r}")
        normalized[role] = {
            "provider": provider,
            "model": model,
            "effort": effort,
        }
        if role != "subagent":
            normalized[role] |= tool_choice(role, choice)
    versions = checkpoint_names(normalized)
    if len(versions) > 1:
        raise ValueError(
            "roles that use AIProver must use the same version: "
            "the model server serves one checkpoint"
        )
    return normalized


def tool_choice(role: str, choice: dict) -> dict:
    """The Lean tools of a role; an absent choice takes the default (on for a
    service's orchestrator or escalation, except the judges; off otherwise)."""
    default = role in ("orchestrator", *PHASE_ROLES) and (
        choice.get("provider") in SERVICE_MODELS
    )
    tools = {"tools": bool(choice.get("tools", default))}
    if role == "orchestrator":
        tools["judge_tools"] = bool(choice.get("judge_tools", False))
    return tools


def checkpoint_names(selection: dict) -> set[str]:
    """AIProver versions the selection uses."""
    return {
        choice["model"]
        for choice in selection.values()
        if choice["provider"] == "aiprover"
    }


# The AIProver version of the persistent server, behind its own reasoning
# proxy and harness configuration; runs that use only it need no server job.
PERSISTENT_VERSIONS = {PERSISTENT_GROUP}
VERSION_ENDPOINTS = {PERSISTENT_GROUP: GPU_GROUPS[PERSISTENT_GROUP].endpoint}
HARNESS_CONFIGS = {PERSISTENT_GROUP: GPU_GROUPS[PERSISTENT_GROUP].prover_config}
# The persistent server's session time limit (s) and sessions per run, where
# the site sets them for a server slower or faster than the served config
# assumes; a per-user server's AIPROVER_MAX_PARALLEL bounds the sessions.
PROVER_TIMEOUTS = {PERSISTENT_GROUP: PERSISTENT.get("timeout", 0)}
SESSION_SLOTS = int(os.environ.get("AIPROVER_MAX_PARALLEL") or PERSISTENT.get("session_slots", 0))
VERSION_SETTINGS = {PERSISTENT_GROUP: {"aiprover_session_slots": SESSION_SLOTS} if SESSION_SLOTS else {}}


def checkpoint_of(selection: dict) -> str | None:
    """Path of the checkpoint the run needs a server job to serve, if any."""
    names = checkpoint_names(selection) - PERSISTENT_VERSIONS
    return CHECKPOINTS[next(iter(names))] if names else None


def custom_server(name: str) -> dict:
    """The model server `name`; ValueError names it if it was deleted."""
    try:
        return custom_servers()[name]
    except KeyError:
        raise ValueError(f"model server {name!r} no longer exists") from None


def is_hosted(choice: dict) -> bool:
    """Whether a choice is answered by a hosted service: a provider with a
    sign-in, or a model server of kind hosted."""
    return choice["provider"] in SERVICE_MODELS or (
        choice["provider"] == "custom" and custom_server(choice["model"])["kind"] == "hosted"
    )


def chat_spec(role: str, choice: dict, spec: dict) -> dict:
    """The agent of a role that a service or a chat server answers, keeping
    the options that `spec` gives it; a choice without a reasoning level
    takes the model's default."""
    if choice["provider"] in SERVICE_MODELS:
        agent = {
            key: value
            for key, value in spec.items()
            if key in ("timeout", "max_output_tokens")
        }
        agent |= {"backend": choice["provider"], "model": choice["model"]}
        if choice.get("effort"):
            agent["effort"] = choice["effort"]
    else:
        agent = {
            "backend": "openai_compatible",
            "timeout": spec.get("timeout", CHAT_TIMEOUT),
            "max_output_tokens": CHAT_REPLY_TOKENS,
        }
        if choice["provider"] == "custom":
            name, server = choice["model"], custom_server(choice["model"])
            agent |= {
                "model": server["model"],
                "base_url": server_endpoint(name, server),
                "api_key_file": str(key_file(name)),
                "hosted": server["kind"] == "hosted",
            }
            # A role that writes a whole document asks for more than a reply
            # needs; only a hosted service is known to accept it, whereas a
            # self-hosted server with a smaller context refuses the request.
            if agent["hosted"] and spec.get("max_output_tokens"):
                agent["max_output_tokens"] = spec["max_output_tokens"]
        else:
            agent |= {
                "model": AIPROVER_SERVED_MODEL,
                "base_url": VERSION_ENDPOINTS.get(choice["model"], AIPROVER_ENDPOINT),
            }
    if role == "subagent":
        return agent
    tools = tool_choice(role, choice)
    agent["tools"] = tools["tools"]
    if "judge_tools" in tools:
        agent["phases"] = {"judge": {"tools": tools["judge_tools"]}}
    return agent


def build_config(base_config: Path, selection: dict) -> dict:
    """The served config with the agents of `selection` (already validated)."""
    config = modernize(json.loads(base_config.read_text()))
    agents = config["agents"]
    for role, choice in selection.items():
        if role in PHASE_ROLES:
            continue
        # The pipeline gives a reviewer or writer absent from the config the
        # orchestrator's specification.
        spec = agents.get(ROLES[role]) or agents["orchestrator"]
        if (
            role == "subagent"
            and choice["provider"] == "custom"
            and custom_server(choice["model"])["kind"] == "aiprover"
        ):
            name = choice["model"]
            agents["prover"] = {
                **agents["prover"],
                "config": custom_harness_config(name, custom_server(name)),
                "timeout": PROVER_TIMEOUTS[PERSISTENT_GROUP] or agents["prover"].get("timeout"),
            }
            continue
        if role == "subagent" and choice["provider"] == "aiprover":
            # The served config's prover is the AIProver harness; a persistent
            # version has its own harness configuration.
            if choice["model"] in HARNESS_CONFIGS:
                agents["prover"] = {
                    **agents["prover"],
                    "config": HARNESS_CONFIGS[choice["model"]],
                    "timeout": PROVER_TIMEOUTS.get(choice["model"])
                    or agents["prover"].get("timeout"),
                }
            continue
        spec = chat_spec(role, choice, spec)
        if role == "subagent" and is_hosted(choice):
            spec["timeout"] = SUBAGENT_TIMEOUT
        agents[ROLES[role]] = spec
    orchestrator = agents["orchestrator"]
    for role, prefix in PHASE_ROLES.items():
        choice = selection.get(role)
        if choice:
            # The phase keeps its other options (limits) from the run's
            # orchestrator phases; an empty effort keeps the orchestrator's. A phase on
            # another backend replaces the orchestrator's backend for its calls.
            override = chat_spec(role, choice, {})
            phases = orchestrator.setdefault("phases", {})
            phases[prefix] = {**phases.get(prefix, {}), **override}
    for version in checkpoint_names(selection):
        config |= VERSION_SETTINGS.get(version, {})
    if "subagent" in selection and is_hosted(selection["subagent"]):
        config["max_hosted_calls"] = HOSTED_SUBAGENT_CALL_LIMIT
    return config

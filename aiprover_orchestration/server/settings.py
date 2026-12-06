"""Orchestrator settings a submission may set: a subset of the run
configuration (orchestrator/config.py `Config`), with bounds, and the
values a run takes when it sets none (the served config over the defaults
of `Config`). The worker passes a run's settings to run.py as options, so a
resumed run keeps them.

Not offered: resources of the machine (`lean_parallel`, session slots),
conflict-driven learning (pending evaluation), the safety checks
(`vacuity_check`, `sketch_judge`, `fidelity_probes`), which stay on, and the
library, which the form sets on its own.
"""

from dataclasses import dataclass, fields

from ..orchestrator.config import Config, current_names


@dataclass(frozen=True)
class Setting:
    group: str
    label: str
    minimum: int = 0
    maximum: int = 0
    choices: tuple[str, ...] = ()  # the values of a text setting


SETTINGS = {
    "mode": Setting(
        "Mode",
        "Formalize the given proof, or prove the theorem",
        choices=("autoformalize", "prove"),
    ),
    "workers": Setting("Proof search", "Prover chains per lemma", 1, 8),
    "max_repairs": Setting(
        "Proof search", "Repair rounds per attempt", 0, 10
    ),
    "max_replans": Setting(
        "Proof search", "Plan revisions", 0, 10
    ),
    "max_audit_rounds": Setting(
        "Proof search", "Statement revisions", 0, 5
    ),
    "lean_timeout": Setting(
        "Proof search", "Time limit of a Lean check (s)", 30, 1800
    ),
    "attempts_per_lemma": Setting(
        "Proof search", "Attempts per lemma", 1, 20
    ),
    "escalation_after": Setting(
        "Proof search", "Attempts before an escalation", 0, 20
    ),
    "max_escalations": Setting(
        "Proof search", "Escalations per run", 0, 100
    ),
    "max_lemma_retries": Setting(
        "Proof search", "Retries per lemma", 0, 20
    ),
    "early_revision": Setting(
        "Proof search", "Escalate a lemma once its attempts are spent"
    ),
    "aiprover_job_sessions": Setting(
        "AIProver", "Sessions per job (0: no limit)", 0, 32
    ),
    "aiprover_timeout": Setting(
        "AIProver", "Time limit of a session (s; 0: none)", 0, 86400
    ),
    "aiprover_first_job_seconds": Setting(
        "AIProver", "Time limit of a lemma's first job (s; 0: as later jobs)",
        0, 86400,
    ),
    "aiprover_probe_seconds": Setting(
        "AIProver",
        "Seconds between checks of running sessions (0: at their end)",
        0,
        7200,
    ),
    "prover_guidance": Setting(
        "Proof search",
        "Guidance for each attempt",
        choices=("orchestrator", "sketch", ""),
    ),
    "paper_search": Setting(
        "Proof search", "Orchestrator searches arXiv abstracts and reads papers"
    ),
    "bv_decide": Setting(
        "Proof search", "Proofs may use bv_decide, which trusts the compiler"
    ),
    "sat_search": Setting(
        "Proof search", "Orchestrator explores finite spaces with a SAT solver"
    ),
    "investigation_usd": Setting(
        "Proof search",
        "Investigation budget (USD)",
        0,
        500,
    ),
    "aiprover_offline": Setting(
        "AIProver", "Keep AIProver sessions off the internet"
    ),
    "aiprover_cite_lemmas": Setting(
        "AIProver", "Mark earlier lemmas as facts to cite"
    ),
    "aiprover_condensed_prompt": Setting(
        "AIProver", "Condense the prompt of a job with guidance"
    ),
    "aiprover_relevant_context": Setting(
        "AIProver", "Give a job only the lemmas relevant to it"
    ),
    "max_hosted_calls": Setting(
        "Budget", "Billed calls per run", 0, 1000
    ),
    "max_hosted_usd": Setting(
        "Budget",
        "USD per run; a model without a price counts 100,000 tokens per USD "
        "(0: unlimited)",
        0,
        100000,
    ),
    "write_reports": Setting(
        "Budget", "Generate the report, informal proof, and blueprint"
    ),
    "sketch_approval": Setting(
        "Proof search", "Require review of the proof plan before proving"
    ),
    "final_hosted_calls": Setting(
        "Budget", "Calls added for the review", 0, 50
    ),
    "informal_hosted_calls": Setting(
        "Budget", "Calls added for the informal proof", 0, 50
    ),
}
# The settings the form shows first; the others sit under Advanced.
BASIC = (
    "workers",
    "attempts_per_lemma",
    "max_repairs",
    "escalation_after",
    "max_escalations",
    "max_hosted_usd",
)
# A sentence on what each setting does, for the form.
HELP = {
    "workers": "Independent provers that attempt each lemma at once; the first proof that compiles is kept.",
    "max_repairs": "Times a prover may fix its proof after Lean reports errors, within one attempt.",
    "max_replans": "Times the orchestrator may revise the proof plan after lemmas fail.",
    "max_audit_rounds": "Times the formal statement may be revised after the checker finds it unfaithful.",
    "lean_timeout": "Seconds one Lean check may take before it counts as failed.",
    "attempts_per_lemma": "Failed attempts a lemma statement may have before it goes back to the plan.",
    "escalation_after": "Failed attempts after which the orchestrator steps in to prove, split, or restate a lemma; at 0 it steps in only when a prover hands the lemma back, as it always does then.",
    "max_escalations": "Times per run the orchestrator may step in on a lemma; 0 is no limit.",
    "max_lemma_retries": "Times the orchestrator may send a lemma back to the provers unchanged; 0 is no limit.",
    "early_revision": "Bring the orchestrator in as soon as a lemma's attempts are spent, rather than at the next plan revision.",
    "prover_guidance": "What each attempt receives besides the lemma: the orchestrator's informal proof of it, the plan's comments, or nothing.",
    "investigation_usd": "In prove mode, a study of the problem before the first proof plan, up to this amount; 0 skips it.",
    "sketch_approval": "The run stops for a person to approve its proof plan before proving.",
    "max_hosted_calls": "Calls to billed models per run; 0 is no limit.",
    "max_hosted_usd": "Spending of one run on billed models; the run stops when it is reached.",
    "final_hosted_calls": "Calls added after the limit for the review and the report.",
    "informal_hosted_calls": "Calls added after the limit for the informal proof.",
    "aiprover_job_sessions": "Sessions one AIProver job may run at once.",
    "aiprover_timeout": "Seconds one AIProver session may run.",
    "aiprover_first_job_seconds": "Seconds the first AIProver job on a lemma may run.",
    "aiprover_probe_seconds": "Seconds between checks of running AIProver sessions for a finished proof.",
    "aiprover_offline": "AIProver sessions have no internet access.",
    "aiprover_cite_lemmas": "AIProver jobs see earlier lemmas as facts to cite.",
    "aiprover_condensed_prompt": "AIProver jobs with guidance receive a shorter prompt.",
    "aiprover_relevant_context": "AIProver jobs see only the lemmas relevant to theirs.",
}
CONFIG_DEFAULTS = {option.name: option.default for option in fields(Config)}


def kind(name: str) -> type:
    """The type of a setting; `aiprover_timeout`, which the worker applies
    to the prover's specification, is not a field of `Config`."""
    return type(CONFIG_DEFAULTS.get(name, 0))


def catalog(served_config: dict) -> list[dict]:
    """The settings as the form offers them, each with the value of a run
    that does not set it (None: the prover's own time limit)."""
    return [
        {
            "name": name,
            "group": setting.group,
            "label": setting.label,
            "type": kind(name).__name__,
            "minimum": setting.minimum,
            "maximum": setting.maximum,
            "choices": list(setting.choices),
            "help": HELP.get(name, ""),
            "basic": name in BASIC,
            "default": served_config.get(name, CONFIG_DEFAULTS.get(name)),
        }
        for name, setting in SETTINGS.items()
    ]


def validate(values: dict) -> dict:
    """The submitted settings, checked; ValueError names the problem."""
    values = current_names(values)
    for name, value in values.items():
        setting = SETTINGS.get(name)
        if setting is None:
            raise ValueError(f"unknown setting {name!r}")
        expected = kind(name)
        # bool is a subclass of int; a number is no switch, nor the reverse.
        if type(value) is not expected:
            raise ValueError(f"{name}: expected {expected.__name__}")
        if expected is int and not (
            setting.minimum <= value <= setting.maximum
        ):
            raise ValueError(
                f"{name}: {value} is outside "
                f"{setting.minimum}..{setting.maximum}"
            )
        if expected is str and value not in setting.choices:
            raise ValueError(f"{name}: {value!r} is not one of {setting.choices}")
    return dict(values)

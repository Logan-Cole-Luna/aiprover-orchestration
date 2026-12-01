"""Role guides of the orchestrator and the faithfulness checker."""

from pathlib import Path


def load(role: str) -> str:
    return (Path(__file__).parent / f"{role}.md").read_text()

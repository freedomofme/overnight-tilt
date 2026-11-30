#!/usr/bin/env python3
"""Build the prompts that are deployed to the cloud templates.

Each deployed prompt = agents/<role>.md + the full text of risk_limits.yaml as an appendix, so a cloud
agent needs no mounted file. Run after any change to agents/*.md or risk_limits.yaml:

    python3 tools/build_prompts.py

Writes agents/deployed/<role>.md and prints the SHA-256 of each.
"""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROLES = ["coordinator", "researcher", "risk_auditor", "executor"]


def main() -> None:
    limits = (ROOT / "risk_limits.yaml").read_text()
    out = ROOT / "agents" / "deployed"
    out.mkdir(exist_ok=True)
    for role in ROLES:
        body = (ROOT / "agents" / f"{role}.md").read_text().rstrip("\n")
        text = (f"{body}\n\n---\n\n# Appendix: risk_limits.yaml\n\n"
                "This is the complete limits file. It is the only source of numbers.\n\n"
                f"```yaml\n{limits.rstrip()}\n```\n")
        (out / f"{role}.md").write_text(text)
        print(f"{role}: {len(text.encode())} bytes sha256={hashlib.sha256(text.encode()).hexdigest()}")


if __name__ == "__main__":
    main()

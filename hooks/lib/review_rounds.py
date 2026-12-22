"""Count review rounds per PR when a reviewer is launched (issue #117).

A round is one distinct head SHA sent to review. The first review plus two fix
rounds are free, and agent-framework PRs get four more (docs/efficient-workflow.md).
A further head needs a line in the brief: Extra round: <reason>.

Only a review brief that names exactly one PR (URL or "owner/repo PR #7") and
its full head SHA counts.
Anything else passes. This is a stop signal for agents, not a security boundary.
"""

import hashlib
import json
import os
import re
import tempfile

FIX_ROUNDS = 2
FRAMEWORK_FIX_ROUNDS = 6
FRAMEWORK = "alvaro-freire/agent-framework"
PR = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
HEAD = re.compile(r"\bhead\b[^\n]{0,60}?\b([0-9a-f]{40})\b", re.I)
REF = re.compile(r"\b([\w.-]+/[\w.-]+) PR #(\d+)")
REVIEW = re.compile(r"\s*(?:act as (?:the )?[`'\"]?(?:adversarial )?review|you are (?:the )?(?:adversarial )?reviewer\b"
                    r"|read-only [\w -]{0,30}\breview\b)", re.I)
OLD = re.compile(r"\b(?:previous|prior|earlier|last|old|reviewed)[\w -]*$", re.I)
EXTRA = re.compile(r"^Extra round: (.{15,})", re.M)
DENY = (
    "This would be review round %d of %s#%s: the first review and %d fix rounds are used. "
    "Stop fixing on this PR. Split it (land the part that passed, move the rest to new PRs) or "
    "close it and restart with a fresh implementer and a brief that lists what failed. Do not ask "
    "the person. Only if the new head has no new fix round in it (such as a base update), or the "
    "person approved another round, add a line 'Extra round: <reason>' to the brief. "
    "See docs/efficient-workflow.md, Fix rounds."
)


def target(tool_input, brief):
    """(repo, number, head) of a review launch, or None."""
    if tool_input.get("subagent_type") != "reviewer" and not REVIEW.match(brief):
        return None
    prs = {(repo.lower(), number) for repo, number in PR.findall(brief) or REF.findall(brief)}
    # "previous head <sha>" names the last round, not the one to review.
    head = next((m for m in HEAD.finditer(brief)
                 if not OLD.search(brief[max(0, m.start() - 30):m.start()])), None)
    if len(prs) != 1 or not head:
        return None
    return (*prs.pop(), head.group(1).lower())


def check(tool_input, brief, state_dir):
    """(deny message or None, extra-round reason or None). Records an allowed new head."""
    found = target(tool_input, brief)
    if not found:
        return None, None
    repo, number, head = found
    path = os.path.join(state_dir, hashlib.sha256(f"{repo}#{number}".encode()).hexdigest()[:32] + ".json")
    try:
        with open(path) as f:
            heads = json.load(f)
        if not isinstance(heads, list):
            heads = []
    except (OSError, ValueError):
        heads = []
    if head in heads:
        return None, None
    fixes = FRAMEWORK_FIX_ROUNDS if repo == FRAMEWORK else FIX_ROUNDS
    extra = EXTRA.search(brief)
    if len(heads) > fixes and not extra:
        return DENY % (len(heads) + 1, repo, number, fixes), None
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=state_dir)
    with os.fdopen(fd, "w") as f:
        json.dump(heads + [head], f)
    os.replace(tmp, path)
    return None, extra.group(1).strip() if len(heads) > fixes else None

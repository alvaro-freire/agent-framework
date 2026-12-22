"""Count review rounds per PR when a reviewer is launched (issue #117).

A round is one distinct head SHA sent to review. The first review plus two fix
rounds are free, and agent-framework PRs get four more (docs/efficient-workflow.md).
After that the brief needs a line "Extra round: <reason>". A head launched with that
line never counts, so a base update marked with it uses no fix round.

Only a review brief that names one PR and its full head SHA counts. Anything else
passes. This is a stop signal for agents, not a security boundary.
"""

import hashlib
import json
import os
import re
import tempfile

FIX_ROUNDS = 2
FRAMEWORK_FIX_ROUNDS = 6
FRAMEWORK = "alvaro-freire/agent-framework"
PRS = [re.compile(p) for p in (
    r"https://github\.com/([\w.-]{1,60}/[\w.-]{1,100})/pull/(\d+)",
    r"(?<![\w./-])([\w.-]{1,60}/[\w.-]{1,100}) PR #(\d+)",
    r"(?<![\w./-])([\w.-]{1,60}/[\w.-]{1,100})#(\d+)")]
KIND = (r"(?:(?:an?|the|fresh|fresh-context|read-only|primary|adversarial|correctness|independent|single"
        r"|final|first|second|pr|code)[\s,]+)")
REVIEW = re.compile(r"\s*(?:(?:act as|you are)\s+%s{0,8}|%s{1,8})[`'\"]?review(?:er)?\b" % (KIND, KIND), re.I)
SHA = re.compile(r"(?<![0-9a-zA-Z])[0-9a-f]{40}(?![0-9a-zA-Z])", re.I)
# The words around the last "head" before a SHA. The base or an older head is not the one to review.
IS_HEAD = re.compile(r"(?s)(.*)(?<![a-z])head(?![a-z])(.*)", re.I)
OLD_BEFORE = re.compile(r"(?:\b(?:previous|prior|earlier|last|old|reviewed)\W+|\bbase\s*/\s*)$", re.I)
OLD_AFTER = re.compile(r"\b(?:base|previous|previously|prior|earlier|last|old|was|from)\b", re.I)
EXTRA = re.compile(r"^[ \t>*-]{0,8}Extra round:[ \t*]*(\S.{9,})", re.M)
USED = "This would be review round %d of %s#%s: the first review and %d fix rounds are used. "
EXTRA_HELP = (
    " Continue only if fewer fix rounds were really used, because this head or an earlier one was a base "
    "update with no fix in it, or if the person approved another round. Then add a line of its own to the "
    "brief: 'Extra round: <reason, at least 10 characters>'. See docs/efficient-workflow.md, Fix rounds."
)
DENY = USED + (
    "Stop fixing on this PR. Split it (land the part that passed, move the rest to new PRs), or close it "
    "and restart once with a fresh implementer and a brief that lists what failed. Do not ask the person. "
    "If this PR is already a restart, send the blockers to the inbox."
) + EXTRA_HELP
DENY_FRAMEWORK = USED + "Stop, and send the open blockers to the inbox." + EXTRA_HELP


def head_shas(brief):
    """SHAs that the text right before them calls the head, in order."""
    found, end = [], 0
    for m in SHA.finditer(brief):
        before = brief[max(end, m.start() - 60):m.start()]
        # Only the words after the last sentence end describe this SHA.
        before = re.split(r"[.;]\s", before)[-1]
        end = m.end()
        sha = m.group(0).lower()
        near = IS_HEAD.fullmatch(before)
        if near and not OLD_BEFORE.search(near[1]) and not OLD_AFTER.search(near[2]) and sha not in found:
            found.append(sha)
    return found


def target(tool_input, brief):
    """(repo, number, head SHAs) of a review launch, or None."""
    if tool_input.get("subagent_type") != "reviewer" and not REVIEW.match(brief):
        return None
    prs = next((found for found in (set(p.findall(brief)) for p in PRS) if found), set())
    prs = {(repo.lower(), number) for repo, number in prs}
    heads = head_shas(brief)
    return (*prs.pop(), heads) if len(prs) == 1 and heads else None


def load(path):
    """(counted heads, uncounted heads) for one PR. Unreadable state starts again."""
    try:
        with open(path) as f:
            state = json.load(f)
        return list(state["counted"]), list(state["extra"])
    except (OSError, ValueError, KeyError, TypeError):
        return [], []


def check(tool_input, brief, state_dir):
    """(deny message or None, facts to log or None). Records an allowed new head."""
    found = target(tool_input, brief)
    if not found:
        return None, None
    repo, number, heads = found
    path = os.path.join(state_dir, hashlib.sha256(f"{repo}#{number}".encode()).hexdigest()[:32] + ".json")
    counted, extra = load(path)
    # A brief can also name a head from an earlier round. The new one is the one not seen yet.
    head = next((h for h in heads if h not in counted and h not in extra), None)
    if head is None:
        return None, None
    fixes = FRAMEWORK_FIX_ROUNDS if repo == FRAMEWORK else FIX_ROUNDS
    reason = EXTRA.search(brief)
    facts = {"pr": f"{repo}#{number}", "head": head, "round": len(counted) + 1}
    if reason:
        extra.append(head)
        facts["reason"] = reason.group(1).strip()[:300]
    elif len(counted) > fixes:
        message = DENY_FRAMEWORK if repo == FRAMEWORK else DENY
        return message % (len(counted) + 1, repo, number, fixes), facts
    else:
        counted.append(head)
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=state_dir)
    with os.fdopen(fd, "w") as f:
        json.dump({"counted": counted, "extra": extra}, f)
    os.replace(tmp, path)
    return None, facts if reason else None

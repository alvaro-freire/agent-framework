#!/usr/bin/env python3
"""PostToolUse: append every outward or write action an agent takes to
~/.claude/agent-actions.jsonl, one JSON line each. The director's daily digest
reads it, so the person reviews afterwards instead of approving beforehand.
Read-only calls are skipped. Never blocks: any error is swallowed."""
import json, os, re, sys, time

LOG = os.path.expanduser("~/.claude/agent-actions.jsonl")
BASH = re.compile(
    r"\b(git\s+push|gh\s+(pr\s+(create|merge|close|comment|review|edit|ready)|issue\s+(create|close|comment|edit|reopen)"
    r"|release\s+create|workflow\s+run|run\s+rerun|api\s+.*-X\s*(POST|PUT|PATCH|DELETE))"
    r"|kubectl\s+(apply|delete|patch|scale|rollout|edit|create|exec|annotate|label)"
    r"|terraform\s+apply|helm\s+(install|upgrade|uninstall|rollback)"
    r"|gcloud\s+\S+.*\s(create|delete|update|deploy|set|add-iam|remove-iam|patch)\b"
    r"|curl\s.*(-X\s*(POST|PUT|PATCH|DELETE)|--data|-d\s))"
)
MCP_WRITE = re.compile(r"(send|create|update|delete|merge|post|schedule|reply|forward|trash|manage|publish|upload|share|set_|write|label)", re.I)

def main():
    try:
        d = json.load(sys.stdin)
        tool = d.get("tool_name", "")
        inp = d.get("tool_input") or {}
        what = None
        if tool == "Bash":
            cmd = inp.get("command", "")
            if BASH.search(cmd):
                what = cmd[:400]
        elif tool.startswith("mcp__") and MCP_WRITE.search(tool.split("__")[-1]):
            what = json.dumps(inp, ensure_ascii=False)[:400]
        elif tool == "Artifact" and inp.get("action", "publish") in ("publish", "delete"):
            what = inp.get("file_path") or inp.get("url")
        if not what:
            return
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "session": d.get("session_id"),
               "cwd": d.get("cwd"), "tool": tool, "what": what}
        with open(LOG, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass

if __name__ == "__main__":
    main()

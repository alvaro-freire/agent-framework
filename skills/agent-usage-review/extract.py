"""Summarise the last 14 days of local Claude Code transcripts.

Usage: python3 extract.py <out_dir>
Writes prompts.txt (filtered human prompts only), dropped.txt (the rest, with the rule)
and sessions.json to <out_dir> and prints metrics ending in a
KEY METRICS block. Reads ~/.claude/projects/**/*.jsonl; prints no raw transcript.
The prompt regexes match English and Spanish phrasings; adapt them to yours.
"""
import json, os, sys, time, glob, collections, re
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import filters

ROOT = os.path.expanduser('~/.claude/projects')
OUT = sys.argv[1]
end = time.time()
cut = end - 14*86400

sessions = []
prompts_out = open(os.path.join(OUT, 'prompts.txt'), 'w')
cand = []  # every prompt the old filter would have kept: (proj, ts, file, entry, txt, child)
tool_tot = collections.Counter()
skill_tot = collections.Counter()
model_tok = collections.defaultdict(lambda: collections.Counter())
agent_types = collections.Counter()
agent_models = collections.Counter()
bash_first = collections.Counter()
hook_blocks = collections.Counter()
mcp_tot = collections.Counter()

def text_of(content):
    if isinstance(content, str):
        return content
    out = []
    for c in content or []:
        if isinstance(c, dict) and c.get('type') == 'text':
            out.append(c.get('text', ''))
    return '\n'.join(out)

def session_metadata(session, entry):
    # These are transcript-level records. A cumulative cost snapshot is never
    # added to period usage, which comes exclusively from timed assistant events.
    kind = entry.get("type")
    if kind in ("ai-title", "custom-title"):
        title = entry.get("customTitle" if kind == "custom-title" else "aiTitle") or entry.get("title")
        if isinstance(title, str) and title:
            session["custom_title" if kind == "custom-title" else "title"] = title
    elif kind == "permission-mode":
        mode = entry.get("permissionMode")
        if isinstance(mode, str) and mode:
            session["mode"][mode] += 1
    elif kind == "cost-state":
        session["cost"] = entry


seen_files = set()
for f in glob.iglob(ROOT + '/**/*.jsonl', recursive=True):
    try:
        stat = os.stat(f)
    except OSError:
        continue
    identity = (stat.st_dev, stat.st_ino)
    if identity in seen_files:
        continue
    seen_files.add(identity)
    is_sub = '/subagents/' in f
    proj = re.sub(r'^-(Users|home)-[^-]+-', '', f[len(ROOT)+1:].split('/')[0])
    s = dict(file=f, proj=proj, sub=is_sub, prompts=0, interrupts=0, rejects=0, compacts=0,
             skills=collections.Counter(), tools=collections.Counter(), tok=collections.Counter(), models=collections.Counter(),
             first=None, last=None, errors=0, title=None, mode=collections.Counter(), cost=None,
             entrypoint=None, prompt_chars=0)
    seen_msg = set()
    file_prompts = []
    child = None
    try:
        for line in open(f):
            try:
                d = json.loads(line)
            except Exception:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get('type')
            ts = d.get('timestamp')
            if ts is None:
                # The enclosing session still needs an in-window timestamp.
                session_metadata(s, d)
                continue
            try:
                instant = datetime.fromisoformat(ts.replace('Z', '+00:00'))
                if instant.tzinfo is None or instant.timestamp() >= end:
                    continue
            except (TypeError, ValueError, AttributeError, OverflowError, OSError):
                continue
            # A delegated session may start before the reporting window.
            if t == 'user' and child is None and not d.get('isMeta') and not d.get('isCompactSummary'):
                content = (d.get('message') or {}).get('content')
                if isinstance(content, (str, list)):
                    text = text_of(content)
                    if text.strip() and not text.startswith(('<', '[Request interrupted')):
                        child = filters.child_session(d, text)
            if instant.timestamp() < cut:
                continue
            s['first'] = s['first'] or ts
            s['last'] = ts
            if d.get('entrypoint'):
                s['entrypoint'] = d['entrypoint']
            session_metadata(s, d)
            if t == 'system' and d.get('subtype') == 'compact_boundary':
                s['compacts'] += 1
            if t == 'summary':
                s['compacts'] += 0
            if t == 'user':
                m = d.get('message', {})
                c = m.get('content')
                if isinstance(c, list) and any(isinstance(x, dict) and x.get('type') == 'tool_result' for x in c):
                    for x in c:
                        if isinstance(x, dict) and x.get('type') == 'tool_result':
                            txt = x.get('content')
                            txt = txt if isinstance(txt, str) else json.dumps(txt)[:2000]
                            if x.get('is_error'):
                                s['errors'] += 1
                                if 'rejected' in txt or "doesn't want to proceed" in txt or 'denied' in txt.lower():
                                    s['rejects'] += 1
                                if 'hook' in txt.lower() and ('block' in txt.lower()):
                                    hook_blocks[txt[:140]] += 1
                    continue
                txt = text_of(c)
                if d.get('isMeta') or d.get('isCompactSummary'):
                    if d.get('isCompactSummary'):
                        s['compacts'] += 1
                    continue
                if '[Request interrupted' in txt:
                    s['interrupts'] += 1
                    continue
                if txt.startswith('<command-name>') or txt.startswith('<local-command') or txt.startswith('<system-reminder>') and len(txt) > 3000:
                    cm = re.search(r'<command-name>(.*?)</command-name>', txt)
                    if cm and not is_sub:
                        prompts_out.write(f"### {proj} | {ts} | CMD {cm.group(1)} {re.search(r'<command-args>(.*?)</command-args>', txt, re.S).group(1)[:300] if '<command-args>' in txt else ''}\n")
                    continue
                if txt.strip() and not is_sub:
                    file_prompts.append((ts, d, txt))
            if t == 'assistant':
                m = d.get('message', {})
                mid = m.get('id')
                model = m.get('model', '?')
                u = m.get('usage') or {}
                if not mid or mid not in seen_msg:
                    seen_msg.add(mid)
                    s['models'][model] += 1
                    for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'):
                        v = u.get(k) or 0
                        s['tok'][k] += v
                        model_tok[model][k] += v
                for c in m.get('content') or []:
                    if isinstance(c, dict) and c.get('type') == 'tool_use':
                        n = c['name']
                        s['tools'][n] += 1
                        tool_tot[n] += 1
                        inp = c.get('input') or {}
                        if n.startswith('mcp__'):
                            mcp_tot['__'.join(n.split('__')[:2])] += 1
                        if n == 'Skill':
                            skill_tot[inp.get('skill')] += 1
                            s['skills'][inp.get('skill')] += 1
                        if n in ('Agent', 'Task'):
                            agent_types[inp.get('subagent_type', 'default')] += 1
                            agent_models[inp.get('model', 'inherit')] += 1
                        if n == 'Bash':
                            cmd = (inp.get('command') or '').strip()
                            w = cmd.split()
                            if w:
                                k = w[0] if w[0] not in ('cd',) else (w[3] if len(w) > 3 and w[2] == '&&' else 'cd')
                                if k in ('gh', 'git', 'kubectl', 'gcloud', 'npm', 'pnpm', 'uv'):
                                    k = k + ' ' + (w[1] if len(w) > 1 else '')
                                bash_first[k] += 1
    except Exception as e:
        print('ERR', f, e)
    if not s["first"]:
        continue
    s["title"] = s.pop("custom_title", s["title"])
    child = bool(child)
    s['child'] = child
    for ts, d, txt in file_prompts:
        rule = filters.drop_rule(d, txt, child)
        cand.append((proj, ts, os.path.basename(f)[:8], txt, rule))
        if rule is None:
            s['prompts'] += 1
            s['prompt_chars'] += len(txt)
    sessions.append(s)

dropped = collections.Counter()
dropped_out = open(os.path.join(OUT, 'dropped.txt'), 'w')
for proj_, ts_, sid_, txt_, rule_ in cand:
    if rule_ is None:
        prompts_out.write(f"### {proj_} | {ts_} | {sid_}\n{txt_[:1200]}\n")
    else:
        dropped[rule_] += 1
        dropped_out.write(f"### {rule_} | {proj_} | {ts_} | {sid_}\n{txt_[:300]}\n")
dropped_out.close()
prompts_out.close()

def fmt(n):
    return f"{n/1e6:.1f}M"

main = [s for s in sessions if not s['sub']]
sub = [s for s in sessions if s['sub']]
print('main sessions', len(main), 'subagent files', len(sub))
for label, grp in (('MAIN', main), ('SUB', sub)):
    T = collections.Counter()
    for s in grp:
        T.update(s['tok'])
    print(label, {k: fmt(v) for k, v in T.items()})
print('\nTokens by model:')
for m, c in sorted(model_tok.items(), key=lambda x: -sum(x[1].values())):
    print(f"  {m}: out={fmt(c['output_tokens'])} cache_read={fmt(c['cache_read_input_tokens'])} cache_create={fmt(c['cache_creation_input_tokens'])} in={fmt(c['input_tokens'])}")
print('\nTop tools:', tool_tot.most_common(35))
print('\nMCP servers:', mcp_tot.most_common(20))
print('\nSkills:', skill_tot.most_common(40))
print('\nAgent types:', agent_types.most_common(20))
print('Agent models:', agent_models.most_common())
print('\nBash heads:', bash_first.most_common(40))
print('\nHook blocks:', hook_blocks.most_common(15))
tp = sum(s['prompts'] for s in main)
print('\nTotals main: prompts', tp, 'interrupts', sum(s['interrupts'] for s in main), 'rejects', sum(s['rejects'] for s in main),
      'errors', sum(s['errors'] for s in main), 'compacts', sum(s['compacts'] for s in main))
print('entrypoints', collections.Counter(s['entrypoint'] for s in main))
print('modes', sum((s['mode'] for s in main), collections.Counter()))
# per-day
day = collections.Counter(); dayp = collections.Counter()
for s in main:
    if s['first']:
        day[s['first'][:10]] += 1; dayp[s['first'][:10]] += s['prompts']
print('\nsessions/day', sorted(day.items()))
print('prompts/day', sorted(dayp.items()))
# per-project
pp = collections.defaultdict(lambda: collections.Counter())
for s in sessions:
    k = s['proj'] if not s['proj'].startswith('-private-') else 'tmp'
    pp[k]['sessions' if not s['sub'] else 'subs'] += 1
    pp[k]['prompts'] += s['prompts']
    pp[k]['out'] += s['tok']['output_tokens']
    pp[k]['cread'] += s['tok']['cache_read_input_tokens']
    pp[k]['ccreate'] += s['tok']['cache_creation_input_tokens']
print('\nPer project:')
for k, c in sorted(pp.items(), key=lambda x: -x[1]['cread']):
    print(f"  {k[:60]:60} sess={c['sessions']} subs={c['subs']} prompts={c['prompts']} out={fmt(c['out'])} cread={fmt(c['cread'])} ccreate={fmt(c['ccreate'])}")
# biggest sessions
print('\nBiggest main sessions:')
for s in sorted(main, key=lambda s: -s['tok']['cache_read_input_tokens'])[:25]:
    dur = ''
    print(f"  {s['proj'][:30]:30} {os.path.basename(s['file'])[:8]} {s['first'][:16] if s['first'] else ''}→{s['last'][5:16] if s['last'] else ''} prompts={s['prompts']} turns={sum(s['models'].values())} cread={fmt(s['tok']['cache_read_input_tokens'])} out={fmt(s['tok']['output_tokens'])} compacts={s['compacts']} int={s['interrupts']} rej={s['rejects']} agents={s['tools']['Agent']+s['tools']['Task']} models={dict(s['models'])}")
json.dump([{k: (dict(v) if isinstance(v, collections.Counter) else v) for k, v in s.items()} for s in sessions], open(os.path.join(OUT, 'sessions.json'), 'w'), default=str)

# ---- KEY METRICS (compare with your baseline file; see SKILL.md) ----
# Each line prints `raw -> filtered`: raw = the old filter (every non-meta prompt of a main
# transcript, minus text starting with "<", 1200-char truncation, loose admin match); filtered = the new
# filter (filters.py). Prompts dropped per rule are printed below the block.
def _old_texts():
    return [t[:1200] for _, _, _, t, _ in cand if not t.lstrip().startswith('<')]
def _new_texts():
    return [t for _, _, _, t, r in cand if r is None]
_o, _n = filters.metrics(_old_texts()), filters.metrics(_new_texts())
_o['admin-bypass requests'] = sum(1 for t in _old_texts() if filters.old_admin(t))
_n['admin-bypass requests'] = sum(1 for t in _new_texts() if filters.is_admin_request(t))
_o['! commands'] = sum(t.count('<bash-input>') for _, _, _, t, _ in cand)
_n['! commands'] = sum(t.count('<bash-input>') for _, _, _, t, r in cand if r in (None, 'harness'))
_tot = sum(sum(s['tok'].values()) for s in sessions) or 1
_cr = sum(s['tok']['cache_read_input_tokens'] for s in sessions) or 1
_big = sum(s['tok']['cache_read_input_tokens'] for s in main
           if sum(s['models'].values()) > 20 and s['tok']['cache_read_input_tokens'] / sum(s['models'].values()) > 2e5)
print('\nKEY METRICS  (raw -> filtered)')
for _k in ('human prompts', 'bare approvals', "'what is left for me'", "'X replied' relays",
           "'session opened' notices", 'admin-bypass requests', '! commands'):
    print(f"  {_k:25}  {_o[_k]} -> {_n[_k]}")
print(f"  share of cache reads from sessions >200k ctx/turn  {_big/_cr:.0%} -> {_big/_cr:.0%} (not prompt-based)")
print(f"  subagent models          {dict(agent_models)} -> same (not prompt-based)")
_fs = collections.Counter()
for _s in main:
    if not _s['child']:
        _fs.update(_s['skills'])
print(f"  skills                   {dict(skill_tot)} -> {dict(_fs)} (excl. child sessions)")
print(f"  prompts dropped by rule  {dict(dropped.most_common())}")

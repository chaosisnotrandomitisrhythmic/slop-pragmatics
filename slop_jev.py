"""The second reader: ask Jev (TypeSafe's decision model, https://typesafe.ai) whether
each slopometer finding is a fault in its genre. Imported by slop.py when `--jev` is
passed. Not affiliated with TypeSafe; you need your own API key.

No SDK: one urllib POST per finding to https://api.typesafe.ai/v1/systemone, three
yes/no questions each, answered as probabilities. Results are cached by content hash
($SLOP_DATA/jev-cache.json), so re-scoring after an edit only pays for spans that
changed, and every answer is logged ($SLOP_DATA/jev-log.csv) under a `fid` that
`slop.py --verdict FILE '#fid' agree|disagree` joins the human verdict to. That join is
the calibration set: `slop.py --calibration` reads it.

Key: TYPESAFE_API_KEY in the environment, else $SLOP_DATA/typesafe.env (KEY=VALUE lines).
SLOP_JEV_FAKE=1 answers locally with deterministic pseudo-probabilities, for plumbing
tests that must not spend credit or send text anywhere.
"""
import csv, hashlib, json, os, random, re, sys, time, urllib.request, urllib.error
from datetime import datetime
from pathlib import Path

API = 'https://api.typesafe.ai/v1/systemone'
MODEL = os.environ.get('JEV_MODEL', 'jev-1.13.0')   # pinned: a silent upgrade would move every score
DATA = Path(os.environ.get('SLOP_DATA') or Path.home() / '.local/share/slop-pragmatics')
CACHE = DATA / 'jev-cache.json'
LOG = DATA / 'jev-log.csv'
RULE_DOCS = DATA / 'engine-rule-docs.json'
KEYFILE = DATA / 'typesafe.env'
LOG_HEADER = ['date', 'file', 'rule', 'fid', 'p_fault', 'p_device', 'p_graft', 'model', 'ms', 'span']
ASK_STATE = DATA / 'jev-ask-last.json'
CONTEXT_LINES = 10

# What each profile says about the document, in words Jev can use. The genre is the
# whole point: the same em dash is a graft in assistant prose and a device in the
# author's own draft.
GENRE = {
    'full':  'public prose or prose written by an AI assistant; no stylistic device is protected, '
             'every em dash, bold span and "X, not Y" is a candidate fault',
    'voice': "the author's own draft; their deliberate devices are protected: an intended em-dash aside, "
             'an "X, not Y" contrast, bold for scanning, sentence fragments. Only a span they would '
             'themselves want fixed is a fault',
    'spec':  'an agent-facing specification; the only question is whether a sentence parses in one '
             'pass, register and ornament are irrelevant',
    'card':  'Anki flashcard fronts and backs; a front is a question by design, keys sit in <kbd>, '
             'commands in <code>, bold marks the term to recall',
    'coach': 'instructional prose read at the keyboard with the hands busy; glyphs like ♯ → ♭ are '
             'notation; a warm-up clause or a softened instruction is a fault',
    'ref':   'a lookup page re-entered weeks later, not read: bold, glyphs and heading density are '
             'navigation, not ornament; an em dash grafting a second thought onto a clause is a fault',
    'log':   'a terse journal meant to be fragments; only an overlong sentence is a fault',
    'es-chat': 'an informal Spanish WhatsApp message; short, warm, colloquial; opening ¿ and ¡ are '
               'a fault (nobody types them in chat), fragments and emoji are fine',
}

QUESTIONS = {
    'fault': 'A mechanical rule flagged the span in `flagged_span`. In this genre, a careful human '
             'editor would agree it is a fault worth fixing, rather than a deliberate device, '
             'notation, navigation, or a false positive of the rule.',
    'device': 'The flagged span is a deliberate stylistic device or genre convention the author '
              'chose on purpose: an intended aside, an "X, not Y" contrast, bold used for scanning, '
              'a glyph used as notation, a question that is genuinely a question.',
    'graft': 'The flagged span joins two ideas that would read better as separate units (a second '
             'sentence, a list item, a colon), because the second idea arrived after the first '
             'clause was already committed to.',
}


def api_key():
    k = os.environ.get('TYPESAFE_API_KEY')
    if k: return k
    if KEYFILE.exists():
        for line in KEYFILE.read_text().splitlines():
            if line.startswith('TYPESAFE_API_KEY='):
                return line.split('=', 1)[1].strip().strip('"\'')
    return None


def _load(path, default):
    try: return json.loads(path.read_text())
    except (OSError, ValueError): return default


def rule_docs(tool_python, version):
    """Rule name -> the rule's own docstring, read from the installed slopometer. Jev is told
    what the rule claims to catch, not just its name. Cached per engine version."""
    cache = _load(RULE_DOCS, {})
    if version in cache: return cache[version]
    out = tool_python(
        "import json, inspect, slopometer.score; from slopometer.core import rules\n"
        "d = {}\n"
        "for n, r in rules.items():\n"
        "    fn = r.get('fn') if isinstance(r, dict) else (getattr(r, 'fn', None) or r)\n"
        "    d[n] = (inspect.getdoc(fn) or '').strip().split('\\n\\n')[0].replace('\\n', ' ')\n"
        "print(json.dumps(d))")
    docs = json.loads(out) if out else {}
    if docs:
        cache[version] = docs
        RULE_DOCS.parent.mkdir(parents=True, exist_ok=True)
        RULE_DOCS.write_text(json.dumps(cache, indent=1, ensure_ascii=False))
    return docs


def context_for(lines, span, cursor):
    """(line index, context) for the first line at/after `cursor` holding the span, else
    searching from the top. Finding offsets point into slopometer's scrubbed text, which the
    wrapper never sees, so the span is found by content."""
    first = span.strip().split('\n')[0]
    # slopometer hands back spans with inline code masked as XXXX; the longest unmasked
    # fragment is what the file still contains
    needle = max(re.split(r'X{3,}', first), key=len).strip()[:60]
    order = list(range(cursor, len(lines))) + list(range(0, cursor))
    for i in order:
        if needle and needle in lines[i]:
            lo, hi = max(0, i - CONTEXT_LINES), min(len(lines), i + CONTEXT_LINES + 1)
            return i, '\n'.join(lines[lo:hi])
    return cursor, ''


def fid_of(rule, span):
    "Stable id for one finding: same rule on the same span gives the same fid across runs"
    return hashlib.sha256(f'{rule}\x00{" ".join(span.split())}'.encode()).hexdigest()[:6]


def _fake(state):
    "Deterministic pseudo-answers for plumbing tests. Never leaves the machine."
    r = random.Random(json.dumps(state, sort_keys=True))
    return {q: round(r.random(), 4) for q in QUESTIONS}


def _post(key, state, questions=None):
    """One systemone call: `questions` maps name -> Noul instruction text (default: the
    slop trio). Returns name -> probability."""
    questions = questions or QUESTIONS
    body = json.dumps({'model': MODEL, 'state': state,
                       'questions': {q: {'type': 'noul', 'instructions': t} for q, t in questions.items()}}).encode()
    req = urllib.request.Request(API, data=body, method='POST', headers={
        'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                j = json.loads(resp.read())
                return {q: round(float(j['answers'][q]['noul']), 4) for q in questions}
        except urllib.error.HTTPError as e:
            if e.code in (429, 529) and attempt < 4:
                time.sleep(float(e.headers.get('retry-after') or 2 ** attempt)); continue
            raise RuntimeError(f'jev: HTTP {e.code} {e.read()[:200]!r}') from None


def annotate(findings, text, profile, src, tool_python, version):
    """Add p_fault, p_device, p_graft, fid and jev_ms to each finding, in place. Returns
    (n_asked, n_cached). Raises RuntimeError when no key and not in fake mode."""
    fake = os.environ.get('SLOP_JEV_FAKE') == '1'
    key = None if fake else api_key()
    if not fake and not key:
        raise RuntimeError(f'no TYPESAFE_API_KEY in the environment or {KEYFILE}')
    docs = rule_docs(tool_python, version or '?')
    cache = _load(CACHE, {})
    lines = text.split('\n'); cursor = 0
    asked = cached = 0
    src = norm(src)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists()
    if not new: _migrate_log()
    with LOG.open('a', newline='') as fh:
        w = csv.writer(fh)
        if new: w.writerow(LOG_HEADER)
        for f in findings:
            cursor, ctx = context_for(lines, f['text'], cursor)
            state = {'genre': GENRE.get(profile, GENRE['full']), 'rule': f['rule'],
                     'rule_meaning': docs.get(f['rule'], '(no description)'),
                     'flagged_span': f['text'], 'context': ctx}
            ck = hashlib.sha256((('fake:' if fake else MODEL) + json.dumps(state, sort_keys=True)).encode()).hexdigest()
            t0 = time.time()
            if ck in cache: probs = cache[ck]; cached += 1
            else:
                probs = _fake(state) if fake else _post(key, state)
                cache[ck] = probs; asked += 1
            ms = round((time.time() - t0) * 1000)
            f.update(p_fault=probs['fault'], p_device=probs['device'], p_graft=probs['graft'],
                     fid=fid_of(f['rule'], f['text']), jev_ms=ms)
            f['score'] = round(probs['fault'] - probs['device'], 4)
            w.writerow([datetime.now().isoformat(timespec='seconds'), src, f['rule'], f['fid'],
                        probs['fault'], probs['device'], probs['graft'],
                        'fake' if fake else MODEL, ms, ' '.join(f['text'].split())[:80]])
    CACHE.write_text(json.dumps(cache))
    return asked, cached


def norm(path):
    "One spelling per file: '-' stays '-', anything else becomes an absolute resolved path"
    return '-' if path == '-' else str(Path(path).expanduser().resolve())


def _migrate_log():
    "Pad rows written before `span` existed, so the file stays one table"
    rows = list(csv.reader(LOG.open()))
    if not rows or rows[0] == LOG_HEADER: return
    rows[0] = LOG_HEADER
    rows[1:] = [r + [''] * (len(LOG_HEADER) - len(r)) for r in rows[1:]]
    with LOG.open('w', newline='') as fh: csv.writer(fh).writerows(rows)


def ask_batch(findings, text, src, n=3):
    """The active-learning batch, formatted for one phone screen: the (n-1) findings Jev is
    least sure about plus the one it is most sure about, numbered, with the reply key. The
    batch is saved so `--verdict FILE "1a 2d 3a"` can map answers back to fids without a
    human retyping anything."""
    if not findings: return 'no findings to ask about'
    by_unc = sorted(findings, key=lambda f: abs(f['p_fault'] - 0.5))
    picks = by_unc[:max(n - 1, 1)]
    for f in sorted(findings, key=lambda f: -abs(f['p_fault'] - 0.5)):
        if f not in picks: picks.append(f); break
    picks = picks[:n]
    lines = text.split('\n'); cursor = 0
    out = [f'{Path(src).name}: {len(findings)} findings, asking {len(picks)}']
    for i, f in enumerate(picks, 1):
        cursor, ctx = context_for(lines, f['text'], cursor)
        span = ' '.join(f['text'].split())[:80]
        line = ''
        for l in ctx.split('\n'):
            if span[:30] in l: line = ' '.join(l.split())[:90]; break
        out.append(f"{i}. #{f['fid']} · {f['rule']} · fault {f['p_fault']:.2f} / device {f['p_device']:.2f}")
        out.append(f'   `{span}`')
        if line and line != span: out.append(f'   {line}')
    out.append('Reply like: ' + ' '.join(f'{i}a' for i in range(1, len(picks) + 1)) +
               '  (a = agree it is a fault, d = disagree / keep it)')
    state = _load(ASK_STATE, {})
    state[norm(src)] = {'date': datetime.now().isoformat(timespec='seconds'),
                        'fids': [f['fid'] for f in picks], 'rules': [f['rule'] for f in picks]}
    ASK_STATE.write_text(json.dumps(state, indent=1))
    return '\n'.join(out)


REPLY = re.compile(r'^\s*(\d+\s*[ad](?:\s+|$))+$', re.I)


def parse_reply(src, reply):
    """'1a 2d 3a' -> [(fid, rule, verdict)] against the last --ask batch for `src`."""
    state = _load(ASK_STATE, {}).get(norm(src))
    if not state: raise SystemExit(f'no --ask batch recorded for {src}; run slop.py {src} --jev --ask first')
    out = []
    for tok in re.findall(r'(\d+)\s*([ad])', reply, re.I):
        i = int(tok[0]) - 1
        if not 0 <= i < len(state['fids']): raise SystemExit(f'no item {i + 1} in the last batch for {src}')
        out.append((state['fids'][i], state['rules'][i], 'agree' if tok[1].lower() == 'a' else 'disagree'))
    return out


# Bands come from --calibration, not from taste. OBEY_AT moved 0.9 -> 0.7 on 2026-09-28:
# on the first 73 live verdicts every finding at p(fault) >= 0.7 was a real fault (8/8),
# and nothing ever reached 0.9. IGNORE_AT stays at 0.1 because the LOW band is not yet
# trustworthy ([0.1, 0.3) was 3/4 real faults): a low p is not evidence of a device.
OBEY_AT, IGNORE_AT = 0.7, 0.1


def triage(f):
    "Jev's suggested Phase-3 bucket. A suggestion: the bands are only as good as --calibration says."
    p = f['p_fault']
    return 'obey?' if p >= OBEY_AT else 'ignore?' if p <= IGNORE_AT else 'ask'


def lookup_fid(fid, file=None):
    "Latest jev-log row for a fid (optionally for one file), or None"
    if not LOG.exists(): return None
    file = norm(file) if file else None
    rows = [r for r in csv.DictReader(LOG.open()) if r['fid'] == fid and (not file or r['file'] == file)]
    return rows[-1] if rows else None


def calibration(verdicts_path):
    """Join jev-log × verdicts on fid and report AUROC, confidence bands and a per-rule
    table. `fake` rows are excluded: they were never opinions."""
    if not LOG.exists() or not verdicts_path.exists(): return 'no jev-log or no verdicts yet'
    latest = {}
    for r in csv.DictReader(LOG.open()):
        if r['model'] != 'fake': latest[r['fid']] = r
    pairs = []
    for v in csv.DictReader(verdicts_path.open()):
        fid = v.get('fid') or ''
        if fid in latest and v['verdict'] in ('agree', 'disagree'):
            r = latest[fid]
            pairs.append((float(r['p_fault']), v['verdict'] == 'agree', r['rule'], float(r['p_device'])))
    if not pairs: return 'no verdicts carry a fid that Jev answered (use --verdict FILE "#fid" ...)'
    pos = [p for p, y, _, _ in pairs if y]; neg = [p for p, y, _, _ in pairs if not y]
    def auroc(pos, neg):
        if not pos or not neg: return float('nan')
        return sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg))
    def au(key): return auroc([key(x) for x in pairs if x[1]], [key(x) for x in pairs if not x[1]])
    out = [f'{len(pairs)} joined verdicts  agree={len(pos)} disagree={len(neg)}',
           f'AUROC  p(fault) {au(lambda x: x[0]):.3f}   1-p(device) {au(lambda x: 1 - x[3]):.3f}   '
           f'p(fault)-p(device) {au(lambda x: x[0] - x[3]):.3f}   (which score to triage on is decided here)',
           '', 'band of p(fault)      n   agree-rate   (Jev says fault if p>=0.5; a band is trustworthy',
           '                                   only if its agree-rate matches its p)']
    for lo, hi in [(0.9, 1.01), (0.7, 0.9), (0.5, 0.7), (0.3, 0.5), (0.1, 0.3), (0.0, 0.1)]:
        xs = [y for p, y, _, _ in pairs if lo <= p < hi]
        if xs: out.append(f'  [{lo:.1f}, {min(hi, 1):.1f})        {len(xs):3}   {sum(xs) / len(xs):.2f}')
    # Is the signal about WHICH RULE fires or about THIS SPAN? Pool the agree/disagree
    # pairs within each rule: a within-rule AUROC near 0.5 means Jev only knows which
    # rules the author rejects, which the rule name already tells us.
    by = {}
    for p, y, r, _ in pairs: by.setdefault(r, []).append((p, y))
    wins = tot = 0
    for xs in by.values():
        a = [p for p, y in xs if y]; d = [p for p, y in xs if not y]
        wins += sum((pa > pd) + 0.5 * (pa == pd) for pa in a for pd in d); tot += len(a) * len(d)
    out.append(f'within-rule AUROC p(fault) {wins / tot if tot else float("nan"):.3f}  (pooled over {sum(1 for xs in by.values() if any(y for _, y in xs) and any(not y for _, y in xs))} rules with both verdicts)')
    # The band worth acting on: highest threshold at which every verdict so far agreed, n >= 5
    for thr in (0.9, 0.8, 0.7, 0.6, 0.5):
        xs = [y for p, y, _, _ in pairs if p >= thr]
        if len(xs) >= 5 and all(xs):
            out.append(f'trustworthy so far: p(fault) >= {thr:.1f} ({len(xs)}/{len(xs)} agreed); the obey? tag could move there'); break
    else:
        out.append('no p(fault) band with n >= 5 and 100% agreement yet')
    out += ['', 'rule              n  agree   mean p | agree   mean p | disagree']
    for r, xs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        a = [p for p, y in xs if y]; d = [p for p, y in xs if not y]
        fa = f'{sum(a) / len(a):.2f}' if a else '  - '; fd = f'{sum(d) / len(d):.2f}' if d else '  - '
        out.append(f'  {r:<16}{len(xs):3}  {len(a) / len(xs):.2f}   {fa:>14}   {fd:>17}')
    return '\n'.join(out)

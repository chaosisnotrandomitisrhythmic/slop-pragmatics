#!/usr/bin/env python3
"""Score prose with slopometer, through a profile that suits the document.

Raw slopometer applies every rule to everything. Most documents want a subset: an
agent-facing spec does not care about register, a flashcard front is a question by
design, and a personal draft should not have its author's habits scored as faults.
A profile is a keep-list or a drop-list over rule names.

    slop.py FILE [--profile NAME] [--jev [--ask [N]]] [--json] [--rules] [--keep-frontmatter]
    cat draft.md | slop.py - --profile voice
    slop.py --verdict FILE RULE|#fid agree|disagree|absent ["note"]
    slop.py --verdict FILE "1a 2d 3a"          # answers to the last --ask batch for FILE
    slop.py --calibration

--jev adds the second reader (slop_jev.py): Jev answers, per finding, how likely it is
a fault in this genre, and each finding gets a #fid. Jev is TypeSafe's model, reached
through their API (https://typesafe.ai); this project is not affiliated with TypeSafe.
--ask N prints the active-learning
batch for one phone screen (the findings Jev is least sure about plus one it is sure
about) and remembers it, so the reply "1a 2d 3a" logs straight to the right fids. A
verdict logged against a fid is a calibration point; --calibration reports how well the
probabilities track the verdicts so far. A verdict by #fid is refused when the fid was
not scored on that file: the join is only worth having when it is exact. Off by default: it sends the finding's span and ±10 lines to
api.typesafe.ai, so it never runs on confidential text unless asked to.

Profiles
  full    every rule. Public writing, where the register genuinely matters.
  voice   full minus the author's deliberate devices: em-dash asides, "X, not Y",
          bold, decoration — plus `conseq`, which is unfixable rather than merely
          unwanted. See the note under VOICE. Use on personal drafts.
  spec    comprehension only. Agent-facing instructions, where the question is
          whether it parses in one pass, not whether it reads well.
  card    atomicity only, with `rhetorical` suppressed: a flashcard front IS a
          question, so that rule is a 100% false positive there.
  coach   spec, plus the two rules about wasting the reader's attention. For
          instructional prose read in real time with the hands busy — a piano
          practice block, a recipe step. `decoration` stays out: the glyphs in
          this genre (♯, →, ♭) are notation, not ornament, and firing on them
          buries the one finding that matters. `hedges` and `throat_clearing`
          come IN, because a reader at the keyboard has no attention to spare
          on a warm-up clause or a softened instruction.
  ref     lookup pages: a book map, an index, a chapter note, a table-heavy
          reference. Drops the four rules that read a document's NAVIGATION as
          ornament. See the note under REF. Keeps `splice`, which is the rule
          that earns its keep on this genre.
  log     sentence length only. Terse journals that are meant to be fragments.
  es-chat informal Spanish (WhatsApp, quick messages). Structure rules only, since the
          lexicon is English, plus the wrapper rule `es_open_punct`: no opening ¿ or ¡.

Every run appends to $SLOP_DATA/slop-log.csv (default ~/.local/share/slop-pragmatics), so the scores accumulate into
something you can later check against real outcomes. The `engine` column records
the slopometer version, because the denominator changed in 0.0.3 and scores across
that line are not comparable.

Needs Answer.AI's `slopometer` on PATH (https://github.com/AnswerDotAI/slopometer):
    uv tool install git+https://github.com/AnswerDotAI/slopometer
Set SLOPOMETER_BIN to point at another build (e.g. a uvx checkout of upstream main).
"""
import csv, json, os, re, subprocess, sys
from datetime import datetime
from pathlib import Path

VOICE = ['splice', 'notxbuty', 'emphasis', 'decoration', 'conseq']
# `conseq` is dropped for a different reason than the other four. Those are devices the
# author uses on purpose. `conseq` is a rule that cannot be right: it is the bare regex
# `, so\b` (slopometer/lexicon.py), and it fires on the union of tell 6 (consequence glue,
# real slop) and tell 10 (justification rider, legitimate prose). slopometer's own
# `core.unscoreable` declares tell 10 undetectable — "a justification rider reads like a
# stated consequence, and only the domain says which it is" — so every justification rider
# is a false positive by the tool's own admission. Measured 2026-08-20: 22 hits, 6
# documents, 6 genres (submission post, decision brief, agent-facing instructions, public
# README, internal runbook, technical reference), 22 rejected, 0 true positives. Kept in
# `full`, which is the unfiltered baseline and should stay unfiltered.
REF = ['emphasis', 'decoration', 'noun_cluster', 'overstructure']
# A lookup page is not read, it is RE-ENTERED. Someone lands on a heading three weeks
# later and needs the answer without reading the section, so the bold, the glyphs and the
# heading density are the navigation. slopometer holds the opposite by design: upstream
# assumes "reference prose", where "position is the only emphasis mechanism", and it has no
# notion of document type at all — every rule runs on everything, always. That assumption
# is right for a design doc and wrong for an index.
#
# Measured 2026-08-26 across four lookup-shaped documents (PMPP book map, a chapter
# summary, an Anki card source, a method note): `emphasis` alone was 34/74, 99/173, 80/192
# and 49/103 of all findings — the majority of the score on every one, every hit rejected.
# `decoration` fires on ⭐/🚨/⚠️ used as scanning marks and on arrows used as notation
# (200s/10s → 20×), the same reading that already excuses ♯/♭ in `coach`. `noun_cluster`
# reads markdown as nouns (`**latency*`, `design**`, `**patterns`). `overstructure` wants
# ≥40 prose words per heading, which indicts every index ever written — it fired on the
# book map, whose headings ARE the product.
#
# `splice` deliberately STAYS. It is the rule that found the real defect on this genre:
# an em-dash grafting the second half of a thought onto a clause that never budgeted for
# it. Dropping it would blind the profile to the one thing worth catching. It does also
# fire on heading and label separators, which is a POSITIONAL problem no keep/drop list
# can express — findings carry offsets into slopometer's internal scrubbed text, which the
# wrapper never sees. That gap is a slopometer-side fix, not a wrapper one.
#
# 🚨 FALSE ALARM, RETRACTED 2026-09-06. On the 0.0.1 -> 0.0.2 upgrade (2026-09-02) this
# file recorded that four rules had been removed upstream (`wordy`, `hedges`,
# `throat_clearing`, `notxbuty`), struck them from the profiles, and declared `coach`
# purposeless. None of that was true. The detector was `engine_rules()`, which grepped the
# installed source for `@rule('name'` decorators; the lexicon rules are registered through
# `lex_rule('name', ...)` and never matched, so the check reported them missing on EVERY
# version, including the one it had passed on. The four rules fire on 0.0.2 and 0.0.3
# (hedges/noting/wordy verified by feeding them their own vocabulary), and the 0.0.2->0.0.3
# lexicon diff is empty. The profiles below are restored to their 2026-08-20 intent.
#
# The lesson is the one already in the feedback log: a scan that reports absence needs a
# positive control. `engine_rules()` now imports the package and reads the live registry,
# and the result is cached per version so the import cost is paid once per upgrade.
SPEC = ['sent_len', 'clauses', 'noun_cluster', 'passive', 'nominalization', 'wordy',
        'artifact_agent']
# `coinage` was struck on 2026-09-22, when both machines moved to 0.0.4. Upstream removed
# it after 0.0.3 ("vocabulary novelty is not scored ... requires audience and document
# context") and `check_profiles()` flagged it here, as the note it replaces predicted.
# Restore it only if a later release brings the rule back.
ES_CHAT = ['sent_len', 'splice', 'semi_splice']
# Informal Spanish: WhatsApp messages, quick notes to neighbours, friends, trades.
# slopometer's lexicon rules are English vocabulary, so on Spanish they are noise; only the
# language-neutral structure rules stay. On top of them the wrapper adds its own rule,
# `es_open_punct` (see es_findings): no opening ¿ or ¡. Nobody types them in a chat;
# they read as formal or machine-written in informal register.
# Keep ¿¡ in formal Spanish (a letter, an email to an administrador): use `full` there.
PROFILES = {
    'full':  {},
    'voice': {'drop': VOICE},
    'ref':   {'drop': REF},
    'spec':  {'keep': SPEC},
    'card':  {'keep': ['sent_len', 'clauses', 'noun_cluster', 'wordy']},
    'coach': {'keep': SPEC + ['hedges', 'throat_clearing']},
    'log':   {'keep': ['sent_len']},
    'es-chat': {'keep': ES_CHAT},
}

DATA = Path(os.environ.get('SLOP_DATA') or Path.home() / '.local/share/slop-pragmatics')
LOG = DATA / 'slop-log.csv'
VERDICTS = DATA / 'slop-verdicts.csv'
ENGINE_CACHE = DATA / 'engine-rules.json'
# Upstream main (unreleased as 0.0.4) refuses to meter inputs under this many scored words.
# The wrapper always meters (per-section scoring lives below it constantly) but says so.
UPSTREAM_FLOOR = 150


def exe():
    "The slopometer executable: $SLOPOMETER_BIN, then PATH, then uv's default location"
    from shutil import which
    return os.environ.get('SLOPOMETER_BIN') or which('slopometer') or str(Path.home() / '.local/bin/slopometer')


def _tool_python(code, timeout=90):
    "Run `code` in the interpreter that owns the installed slopometer; stdout or None"
    py = Path(exe()).resolve().parent / 'python'   # resolve: ~/.local/bin/slopometer is a symlink
    if not py.exists(): return None
    p = subprocess.run([str(py), '-c', code], capture_output=True, text=True, timeout=timeout)
    return p.stdout.strip() if not p.returncode else None


def engine_version():
    "Installed slopometer version, or None"
    return _tool_python('import slopometer; print(slopometer.__version__)', timeout=30)


def engine_rules(version=None):
    """Every rule name the installed slopometer actually registers, or None if unreadable.

    Reads the LIVE registry (`slopometer.core.rules` after importing `slopometer.score`,
    which pulls in every rule module), not the source text. The source-grep version of this
    function missed every `lex_rule(...)` registration and produced a false 'four rules
    removed' finding on 2026-09-02. Cached per version in ENGINE_CACHE because the import
    loads spaCy."""
    version = version or engine_version()
    if version is None: return None
    try: cache = json.loads(ENGINE_CACHE.read_text())
    except (OSError, ValueError): cache = {}
    if version in cache: return set(cache[version])
    out = _tool_python("import slopometer.score; from slopometer.core import rules; print(' '.join(sorted(rules)))")
    if not out: return None
    cache[version] = sorted(out.split())
    ENGINE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    ENGINE_CACHE.write_text(json.dumps(cache, indent=1))
    return set(cache[version])


def check_profiles(warn=True, version=None):
    """Names in a profile that the engine does not register.

    A keep-list naming a missing rule quietly narrows; a drop-list quietly no-ops. The only
    symptom is that scores move. Runs on every scoring call and prints to stderr."""
    have = engine_rules(version)
    if have is None: return {}
    bad = {}
    for name, spec in PROFILES.items():
        stale = sorted(set(spec.get('keep', []) + spec.get('drop', [])) - have)
        if stale: bad[name] = stale
    if bad and warn:
        print('⚠️  profiles name rules this slopometer does not have:', file=sys.stderr)
        for name, stale in bad.items():
            print(f'      {name}: {", ".join(stale)}', file=sys.stderr)
    return bad


_ES_OPEN = re.compile(r'[¿¡]')


def es_findings(text):
    "Wrapper-side rules for `es-chat`: one finding per line that opens a question or exclamation"
    out = []
    for line in text.split('\n'):
        n = len(_ES_OPEN.findall(line))
        if n: out.append({'rule': 'es_open_punct', 'weight': 2 * n, 'text': line.strip(),
                          'suggestion': 'drop the opening ¿ / ¡; keep the closing ? / !'})
    return out


VHEADER = ['date', 'file', 'rule', 'verdict', 'note', 'fid']


def log_verdict(file, rule, verdict, note=''):
    """Record whether a human agreed with one finding. This is the calibration data.

    `verdict` is free text by convention, not enum. The three that matter:
      agree     the finding was real and worth acting on
      disagree  the rule is wrong for this document
      absent    a rule that was PREDICTED to fire and did not

    `absent` exists because a rule that never fires is otherwise invisible here, which
    is the same blind spot as a watcher that reports nothing. For unpredicted absences
    the run log's `rules_fired` column makes it derivable instead."""
    fid = ''; span = ''
    if rule.startswith('#'):                     # a Jev finding id from a --jev run
        import slop_jev
        row = slop_jev.lookup_fid(rule[1:], file)
        if not row:
            other = slop_jev.lookup_fid(rule[1:])
            hint = f" (it was scored on {other['file']})" if other else ''
            raise SystemExit(f'no Jev finding {rule} scored on {file}{hint}; verdicts join only within one file')
        fid, rule, span = row['fid'], row['rule'], row.get('span', '')
        file = slop_jev.norm(file)
    VERDICTS.parent.mkdir(parents=True, exist_ok=True)
    new = not VERDICTS.exists()
    if not new:
        rows = list(csv.reader(VERDICTS.open()))
        if rows and rows[0] != VHEADER:          # pad rows written before `fid` existed
            rows[0] = VHEADER; rows[1:] = [r + [''] * (len(VHEADER) - len(r)) for r in rows[1:]]
            with VERDICTS.open('w', newline='') as fh: csv.writer(fh).writerows(rows)
    with VERDICTS.open('a', newline='') as fh:
        w = csv.writer(fh)
        if new: w.writerow(VHEADER)
        w.writerow([datetime.now().isoformat(timespec='seconds'), file, rule, verdict, note, fid])
    return rule, span


def run(text):
    """slopometer's JSON for `text`, or None if it is not installed.

    Passes `--min-words 0` where the engine accepts it (upstream main and later), because
    a too-short result comes back with `density: null` and an EMPTY findings list, which
    a profile would otherwise report as clean. Falls back to the bare call on 0.0.3."""
    e = exe()
    if not Path(e).exists(): return None
    for args in ([e, '--json', '--min-words', '0'], [e, '--json']):
        p = subprocess.run(args, input=text, capture_output=True, text=True, timeout=120)
        if not p.returncode: return json.loads(p.stdout)
        if 'unrecognized arguments' not in p.stderr: return None
    return None


def apply_profile(j, name):
    "`(density, findings)` after the profile's keep/drop, with density rebased on what survived"
    spec = PROFILES[name]
    fs = j['findings']
    if 'keep' in spec: fs = [f for f in fs if f['rule'] in spec['keep']]
    if 'drop' in spec: fs = [f for f in fs if f['rule'] not in spec['drop']]
    dens = round(100 * sum(f['weight'] for f in fs) / max(j['words'], 1), 1)
    return dens, fs


HEADER = ['date', 'file', 'profile', 'density', 'prose_words', 'findings', 'rules_fired', 'engine']
# `prose_words` is the engine's `words`. Up to 0.0.2 that counted prose blocks only; from
# 0.0.3 it counts headings and list items too (markers stripped). The column name is kept
# so the file stays one table; the `engine` column says which denominator a row used.


def _migrate_log():
    "Pad rows written before a column existed, so the file stays rectangular"
    rows = list(csv.reader(LOG.open()))
    if not rows or rows[0] == HEADER: return
    rows[0] = HEADER
    rows[1:] = [r + [''] * (len(HEADER) - len(r)) for r in rows[1:]]
    with LOG.open('w', newline='') as fh: csv.writer(fh).writerows(rows)


def log_run(path, profile, dens, words, n, fired=(), engine=''):
    """Append one run. `rules_fired` is what makes non-firing analysable: without the
    set of rules that DID fire, a rule that never fires is invisible in the log."""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists()
    if not new: _migrate_log()
    with LOG.open('a', newline='') as fh:
        w = csv.writer(fh)
        if new: w.writerow(HEADER)
        w.writerow([datetime.now().isoformat(timespec='seconds'), path, profile, dens, words, n,
                    ' '.join(sorted(set(fired))), engine])


_FM = re.compile(r'\A---\r?\n.*?\r?\n---\r?\n', re.S)


def strip_frontmatter(txt):
    """Drop a leading YAML frontmatter block.

    Frontmatter scores as prose, and badly: a `description:` line is one unbroken
    string, so `sent_len` reads it as a single enormous sentence. Measured on
    a skill file it was the file's WORST finding at weight 65 — burying
    the real worst finding underneath it. Hits every SKILL.md and agent definition.

    Scores taken before 2026-08-20 on any file with frontmatter are not comparable
    to scores taken after."""
    return _FM.sub('', txt, count=1)


def main(argv):
    args = [a for a in argv if not a.startswith('--')]
    if '--ask' in argv:
        i = argv.index('--ask')
        if i + 1 < len(argv) and argv[i + 1].isdigit(): args = [a for a in args if a != argv[i + 1]]
    profile = next((a.split('=', 1)[1] for a in argv if a.startswith('--profile=')), None)
    if not profile and '--profile' in argv:
        i = argv.index('--profile')
        if i + 1 < len(argv): profile = argv[i + 1]; args = [a for a in args if a != profile]
    profile = profile or 'full'
    if profile not in PROFILES:
        return print(f'unknown profile {profile!r}; pick one of {", ".join(PROFILES)}', file=sys.stderr) or 2
    if '--verdict' in argv:                      # slop.py --verdict FILE RULE|#fid agree|disagree ["note"]  |  FILE "1a 2d 3a"
        if len(args) >= 2 and len(args) <= 3 and __import__('slop_jev').REPLY.match(args[1]):
            import slop_jev
            note = args[2] if len(args) > 2 else ''
            for fid, _, verdict in slop_jev.parse_reply(args[0], args[1]):
                rule, span = log_verdict(args[0], '#' + fid, verdict, note)
                print(f'recorded: {rule:<16} {verdict:<9} #{fid}  `{span}`')
            return 0
        if len(args) < 3: return print('usage: --verdict FILE RULE|#fid agree|disagree|absent ["note"]  or  --verdict FILE "1a 2d 3a"', file=sys.stderr) or 2
        rule, span = log_verdict(args[0], args[1], args[2], args[3] if len(args) > 3 else '')
        tail = f'  `{span}`' if span else (f' ({args[1]})' if args[1] != rule else '')
        return print(f'recorded: {rule} {args[2]}{tail}') or 0
    if '--calibration' in argv:
        import slop_jev
        return print(slop_jev.calibration(VERDICTS)) or 0
    version = engine_version()
    if '--rules' in argv:
        have = engine_rules(version)
        if have is None: return print('cannot read the rule registry; is slopometer installed?', file=sys.stderr) or 1
        print(f'slopometer {version}: {len(have)} rules')
        return print('\n'.join(sorted(have))) or 0
    if not args: return print(__doc__) or 2

    src = args[0]
    text = sys.stdin.read() if src == '-' else Path(src).read_text(encoding='utf-8')
    if '--keep-frontmatter' not in argv: text = strip_frontmatter(text)
    check_profiles(version=version)
    j = run(text)
    if j is None:
        return print('slopometer not found or failed. install it: uv tool install slopometer', file=sys.stderr) or 1
    if j.get('too_short'):
        return print(f'engine refused to meter {j["words"]} words (min {j["min_words"]}) and the wrapper '
                     f'could not override it; findings would be empty, which is NOT clean', file=sys.stderr) or 1
    dens, fs = apply_profile(j, profile)
    extra = es_findings(text) if profile == 'es-chat' else []
    if extra:
        fs += extra
        dens = round(100 * sum(f['weight'] for f in fs) / max(j['words'], 1), 1)
    worst = max((f['weight'] for f in fs), default=0)
    log_run(src, profile, dens, j['words'], len(fs), [f['rule'] for f in fs], version or '')
    jev = ''
    if '--jev' in argv or os.environ.get('SLOP_JEV') == '1':
        import slop_jev
        try: asked, hit = slop_jev.annotate(fs, text, profile, src, _tool_python, version)
        except RuntimeError as e: return print(f'--jev: {e}', file=sys.stderr) or 1
        jev = f'; jev {slop_jev.MODEL}: {asked} asked, {hit} cached'

    if '--json' in argv:
        return print(json.dumps(dict(density=dens, worst=worst, words=j['words'], engine=version,
                                     profile=profile, findings=fs))) or 0
    dropped = len(j['findings']) - (len(fs) - len(extra))
    floor = f'  ⚠️ under upstream\'s {UPSTREAM_FLOOR}-word floor: read the findings, not the density' \
        if j['words'] < UPSTREAM_FLOOR else ''
    print(f'{src}  [{profile}]  density {dens}  worst {worst}  '
          f'({j["words"]} scored words, {len(fs)} findings, {dropped} suppressed by profile; '
          f'slopometer {version}{jev}){floor}\n')
    if jev:
        print('  p(fault) p(device) p(graft)  score  #fid    triage   [w] rule            span\n'
              '  score = fault - device; the triage is a suggestion; log what you decide: --verdict FILE "#fid" agree|disagree')
    key = (lambda f: (-f['p_fault'], -f['weight'])) if jev else (lambda f: -f['weight'])
    for f in sorted(fs, key=key):
        t = ' '.join(f['text'].split())
        sug = f"  -> {f['suggestion']}" if f.get('suggestion') else ''
        tell = f" (tell {f['tell']})" if f.get('tell') is not None else ''
        if jev:
            import slop_jev
            print(f'  {f["p_fault"]:>8.2f} {f["p_device"]:>9.2f} {f["p_graft"]:>8.2f} {f["score"]:>6.2f}  #{f["fid"]} {slop_jev.triage(f):<8} '
                  f'[{f["weight"]:>2}] {f["rule"]:<16}{t[:60]}{"..." if len(t) > 60 else ""}{sug}')
        else:
            print(f'[{f["weight"]:>2}] {f["rule"]:<16}{tell:<11} {t[:88]}{"..." if len(t) > 88 else ""}{sug}')
    if not fs: print('clean under this profile.')
    if jev and '--ask' in argv:
        import slop_jev
        i = argv.index('--ask')
        n = int(argv[i + 1]) if i + 1 < len(argv) and argv[i + 1].isdigit() else 3
        print('\n' + slop_jev.ask_batch(fs, text, src, n))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]) or 0)

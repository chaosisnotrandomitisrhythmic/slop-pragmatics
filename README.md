# slop-pragmatics

> 🚧 **Work in progress.** A personal working tool, published as it is used. Interfaces,
> profiles and thresholds will change. Expect rough edges.

A two-pass review for prose: a **mechanical** pass that scores the text against rules,
and a **pragmatic** pass in which an LLM reads it against Grice's conversational maxims.
A human approves every change.

## Credits — what is not mine

This project stands on two pieces of other people's work. Neither is copied here.

- **[slopometer](https://github.com/AnswerDotAI/slopometer)** by Jeremy Howard /
  [Answer.AI](https://www.answer.ai) (Apache-2.0). The entire mechanical pass: the rule
  engine, the rules (merging GOV.UK house style with ASD-STE100) and the scoring. This
  repo calls it as an installed command-line tool. I keep a
  [fork](https://github.com/chaosisnotrandomitisrhythmic/slopometer) only to propose
  upstream fixes.
- **Jev** by [TypeSafe](https://typesafe.ai). The optional second reader: a decision
  model that returns calibrated probabilities for each finding. Called over TypeSafe's
  API with your own key. Not affiliated with TypeSafe.

The pragmatics come from **H. P. Grice**'s cooperative principle, read through **Kent
Bach**'s point that the maxims are assumptions the reader makes.

## What is mine

- **`slop.py`**, a wrapper around slopometer that adds **genre profiles** (keep/drop lists
  over rule names, each argued with the measurement behind it), a run log, a verdict log,
  and a check that warns when an upstream release silently changes the rule set.
- **`slop_jev.py`**, the second-reader integration: per-finding questions to Jev, a stable
  `#fid` per finding, and an **active-learning calibration loop** that joins human verdicts
  to Jev's probabilities and reports whether its confidence bands can be trusted yet.
- **[`METHOD.md`](METHOD.md)**, the pragmatic pass and the improvement loop: a coverage
  map of what a rule engine can and cannot see per maxim, the four reading checks, and the
  rules for applying fixes with a human in the loop.

## Use

```bash
uv tool install git+https://github.com/AnswerDotAI/slopometer   # Phase 1 engine

./slop.py draft.md --profile voice        # mechanical pass through a genre profile
./slop.py draft.md --profile full --jev   # plus the second reader (needs TYPESAFE_API_KEY)
./slop.py --verdict draft.md '#a1b2c3' agree
./slop.py --calibration                   # how well Jev's bands track your verdicts
./slop.py --rules                         # the live slopometer rule registry
```

Logs and caches go to `$SLOP_DATA` (default `~/.local/share/slop-pragmatics`).
`SLOP_JEV_FAKE=1` runs the second reader locally with fake answers, for plumbing tests.

⚠️ `--jev` sends each flagged span and its surrounding lines to a third-party API. It is
off by default. Do not use it on confidential text.

The pragmatic pass has no command: it is a method for an LLM (or a person) to follow.
See [`METHOD.md`](METHOD.md).

## License

MIT for the code and text in this repository. slopometer and Jev are under their own
terms.

# Method — detect, then improve, with a human in the loop

> 🚧 **Work in progress.** This is a working method, written down as it is used. The
> numbers below come from one person's verdict log and will move.

Two detection passes, then an improvement loop where a human decides every change.

| Phase | Instrument | Whose |
|---|---|---|
| 1. Mechanical | [slopometer](https://github.com/AnswerDotAI/slopometer), a deterministic rule engine on spaCy | **Answer.AI** (Jeremy Howard). Used as an installed tool, not copied |
| 1b. Second reader *(optional)* | Jev, a decision model behind [TypeSafe's API](https://typesafe.ai) | **TypeSafe**. Called over HTTP with your own key |
| 2. Pragmatic | an LLM reading the text against Grice's maxims | this repo |
| 3. Improve | one finding, one edit, one approval | this repo |

---

## Why two passes

Grice's cooperative principle holds that people in a conversation assume each other to
be cooperating, and interpret what they read on that assumption. Kent Bach's reframing
is the one that matters here: **the maxims are assumptions the reader makes, not rules
the writer follows.** Text that violates them reads as untrustworthy rather than merely
ugly, which is the actual mechanism behind "this sounds like AI".

A rule engine can only see some of that. The coverage map:

| Maxim | What it asks | slopometer coverage |
|---|---|---|
| **Manner** | avoid obscurity, avoid ambiguity, be brief, be orderly | substantially mechanized |
| **Quantity** | give what is needed, no more | partly: `hedges`, `noting`, `throat_clearing`, `appraisal`, `transitions` catch the padding *vocabulary*, not padding itself. A paragraph that answers a question nobody asked scores clean |
| **Relation** | be relevant | barely (`heading_echo` only) |
| **Quality** | do not assert what you believe false or lack evidence for | **none, and no rule can exist** |

⇒ **A clean score is evidence about one maxim and the surface of a second.** The
pragmatic pass exists for the rest.

---

## Phase 1 — Mechanical (slopometer, through a profile)

slopometer has no notion of genre: every rule runs on every document. `slop.py` adds a
**profile** — a keep-list or drop-list over rule names — so a lookup page is not scored
like an essay and an author's deliberate devices are not scored as faults. Each profile
is argued in the comments of `slop.py`, with the measurement that justified it.

| Profile | Use for |
|---|---|
| `full` | public writing, and anything a model wrote |
| `voice` | your own drafts: em-dash asides, "X, not Y", bold and decoration are protected |
| `spec` | agent-facing instructions: does it parse in one pass |
| `card` | flashcards, where a front *is* a question |
| `coach` | instructions read with the hands busy (a practice block, a recipe step) |
| `ref` | lookup pages, where bold and headings are navigation |
| `log` | terse journals meant to be fragments |
| `es-chat` | informal Spanish chat; adds a wrapper rule against opening ¿ ¡ |

A model's own prose always gets `full`. An em dash a model wrote is a repair, not a
device.

## Phase 1b — The second reader (optional)

Most findings on personal prose turn out to be rejected: a rule cannot tell a deliberate
device from a fault. A profile is a blunt fix, because it drops a rule for a whole genre.
The second reader asks the question per span.

`slop.py FILE --jev` sends each finding (the span, ±10 lines, the rule's own docstring and
the profile's genre description) to Jev, which returns three calibrated probabilities:

| column | the statement Jev scores |
|---|---|
| `p(fault)` | a careful editor would call this a fault worth fixing *in this genre* |
| `p(device)` | it is a deliberate device or genre convention |
| `p(graft)` | it joins two ideas that would read better as separate units |

**The bands are not trusted until measured.** This is an active-learning loop: every
human decision is logged against the finding's `#fid`, and `slop.py --calibration`
reports how well `p(fault)` has tracked those decisions, per band and per rule. Until a
band holds on the log, its suggestion is a sort order and nothing more.

⚠️ `--jev` sends text to a third-party API. Never run it on confidential material.

---

## Phase 2 — Pragmatic analysis (an LLM, reading)

Run four checks by reading, in this order.

**Manner — the graft hunt.** For every `—`, `;`, `, and …` tail, `, which …` rider,
`, so …` and trailing appositive, ask one question: *planned, or grafted?* A dash
setting off an intended aside is planned. A dash carrying the second half of a thought
is a graft: the information arrived in the wrong order because the right order was not
known when the clause was committed to. That is a failure of **be orderly**, and it is
what autoregressive generation produces by construction. Rewrite grafts as structure: a
second sentence, a list item, a colon, a labelled pair.

**Quantity.** Does any passage give more than was asked for? Restating the question,
summarizing what was just done, explaining what nobody asked about. Under Bach's
reframing the cost is concrete: padding does not read as thorough, it reads as *not
having listened*.

**Relation.** Does each paragraph advance on its lead, or restate it? In dialogue: is a
clarifying question already answered by context?

**Quality.** A prose pass cannot see whether a claim is *true*. Check the claims against
what is actually known. The common failure is **staleness, not carelessness**: reporting
a state that was true earlier and was invalidated by later work. The mirror failure is
hedging what you do have evidence for. Mark uncertainty once, where it changes what the
reader should do.

For **dialogue**, Quantity and Relation carry most of the signal: answer first and
qualify second, match answer size to question size, never restate the question, infer
before asking.

---

## Phase 3 — Improve, with the human deciding

1. **Triage** findings from both passes into *Obey* (you would fix it without any score),
   *Judgment* (the human decides) and *Ignore* (the rule is wrong for this document, one
   line on why). A 200-finding page usually holds four real problems.
2. **Propose one rewrite per Obey item:** before, after, and one line on what the reader
   gains.
3. **Apply only what the human approves.** Never auto-apply, never rewrite a whole
   document.
4. **Re-score, then run the anti-chop test.** slopometer's own design notes record that a
   mechanically chopped draft can *outscore* a better one, because omissions have no span
   to flag. So delete each new sentence in turn: if one can go without losing
   information, you chopped instead of restructuring.
5. **Log every verdict**, agreements too (`slop.py --verdict`). Disagreement is the
   signal: it marks where an instrument is miscalibrated for a genre.

## Known false-positive families

- **`rhetorical`** cannot tell a genuine request from a flourish (a flashcard front is a
  question by design).
- **`conseq`** is the bare regex `, so\b`. It fires on real consequence glue and on
  justification riders, which slopometer itself declares undetectable.
- **`passive`** mis-tags predicate adjectives ("X is gone"). Check the active form before
  dismissing it, though.
- **`noun_cluster`** reads markdown and arrow glyphs as nouns.
- **`emphasis`** is a genre mismatch: upstream assumes reference prose, where position is
  the only emphasis mechanism. In a lookup page, bold is navigation.

When one of these fires, say the rule is wrong here instead of proposing a fix.

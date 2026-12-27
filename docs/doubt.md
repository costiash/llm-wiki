# How many small remarks are still normal

Every answer for the project is checked by an independent verifier session before it leaves the wiki. A close reader almost always spots something minor, so "zero remarks" is an unworkable bar. Instead, the tool asks whether the count of minor remarks is unusually high for the answer's length.

This page explains the doubt score implemented in `src/llm_wiki/ask/doubt.py`, how the gate decides when to retry, and the December 2026 measurements behind the defaults.

## TL;DR

1. **One critical remark sends the draft back.** Critical means a reader who only sees the answer would believe or do something the pages do not support.
2. **Minor remarks ship with the answer.** The caller sees them labeled as unchecked.
3. **Doubt >= 1.0 triggers a retry while tries remain.** Doubt measures how unlikely so many minor remarks are under a Poisson baseline.
4. **Minor remarks alone never block an answer permanently.** If a later author attempt breaks or times out, the earlier draft goes out with its remarks (unless a verifier later found a critical issue in a newer draft answering the question, since the same flaw could appear in the older one).

## Decision gate

```mermaid
flowchart TD
    draft["Author draft passes code checks"] --> verify["Independent verifier session"]
    verify --> crit{"Any critical finding?"}
    crit -->|"yes"| retry1["Send draft back to author"]
    crit -->|"no"| calc["Compute Poisson doubt from minor remark count and word count"]
    calc --> gate{"doubt >= 1.0 and tries left?"}
    gate -->|"yes"| retry2["Send draft back to author (minor remarks too high)"]
    gate -->|"no"| out["Accept answer, write receipt, ship minor remarks as unchecked"]
    retry1 -->|"tries left"| draft
    retry1 -->|"3 drafts failed"| refuse["Refuse with not_verified"]
    retry2 -->|"later try breaks or times out"| out
```

## Formula and calibration

The score borrows from the phi accrual failure detector (Hayashibara and others, 2004), which `llm-wiki` also uses to separate slow Claude sessions from dead ones:

| Failure detector | Answer verification |
|---|---|
| signs of life | sentences without a remark |
| a silence | minor remarks |
| normal arrival rate | typical minor remarks per word |
| `phi = -log10(P(silence >= observed))` | `doubt = -log10(P(minor remarks >= observed))` |

Using a Poisson distribution:

```text
expected = usual(seen) * max(words, 250)
chance   = sum over n >= remarks of e^(-expected) * expected^n / n!
doubt    = floor(100 * clamp(-log10(chance), 0, 99)) / 100
```

Doubt is rounded down to two decimal places so the displayed value and the threshold check always agree. A typical first draft gets **4 minor remarks per 1,000 words** (`USUAL = 4 / 1000`), and answers shorter than 250 words are floored at 250 words (`_SHORTEST = 250`). With that baseline, `doubt` reaches `1.0` at:

| Words | Minor remarks |
|---|---|
| 250 | 3 |
| 500 | 5 |
| 1,000 | 8 |
| 1,500 | 10 |

Each wiki adapts from the **first draft** of its own answers over the past **30 days** (repaired drafts get fewer remarks, so they are excluded). The measured prior carries the weight of **10,000 words** (`_WORTH = 10_000`). The learned rate is clamped between half and twice the prior (`_AT_MOST = 2.0`) so a degrading wiki cannot redefine poor answers as normal. Those three numbers (30 days, 10,000 words, 2x bound) were chosen as engineering defaults, not measured.

`ask wait` and `ask show` include `remarks` and `doubt` with every answer.

## December 2026 measurements

Measured in December 2026 on one large wiki, with Opus as the author and Sonnet as the verifier: 24 questions (8 answered by one or two pages, 8 combining a few pages, 8 wide questions), each drafted by the real author. Every check below ran in its own fresh session without seeing the others.

| Drafts | Checks | Without any remark | With a critical one | Minor remarks per check | Doubt 1 or more |
|---|---|---|---|---|---|
| 24 first drafts | 96 | 9 | 17 | 3.8 | 4 |
| the same 24, with a clearer text for the verifier | 48 | 5 | 7 | 3.9 | 4 |
| 22 repaired once | 44 | 7 | 2 | 2.6 | 0 |
| 24 with one planted serious mistake | 96 | 0 | 96 | 3.0 | 1 |
| 12 with 2 to 5 planted slips | 24 | 0 | 8 | 4.6 | 4 |
| 12 with 6 to 15 planted slips | 24 | 0 | 18 | 5.9 | 6 |

The second row was measured last: until then, two texts read by the verifier weighed an unnamed gap differently. Unless noted otherwise, the numbers below come from the first text.

Six separate sessions compared all 380 remarks from the first row against the pages without seeing the original severities.

### What held up

- **"No remark" is not a useful bar.** Only 9 of 96 checks had none. Repair helps, yet 37 of 44 checks of repaired drafts still carried a remark. A repair removes about a third of minor remarks and makes the answer 15 % longer, giving the next verifier more text to inspect.
- **The remarks are accurate.** 376 of 380 were valid, though only 39 pointed to something genuinely misleading.
- **Critical verdicts are reliable.** 17 of 19 critical remarks were genuinely misleading. All 24 planted mistakes were caught and marked critical by all four verifiers. (The converse is weaker; see below.)
- **Minor remarks scale with length.** Correlation is 0.8 across all drafts (largely because narrow questions produce short answers) and 0.3 to 0.4 within a single question category. First-draft counts are steadier than pure chance, which makes them measurable.
- **Doubt is not a detector for serious errors.** Drafts with a planted mistake received no more minor remarks than clean ones. First drafts with a real misleading claim received more (5.6 against 2.8 per check), largely because they were longer, yet only 1 of those 32 checks hit doubt 1. With the clearer verifier text it was 4 of 16, against 0 of 32 for the other drafts, and none of those 4 had a critical remark: doubt alone triggered the retry. Those 4 checks came from two drafts only, so treat them as suggestive rather than conclusive. Doubt never replaces severity; it only flags a sloppy draft.

### Why threshold 1.0

Across all 144 checks of first drafts (both verifier texts), 8 reached doubt 1.0 (1 in 18). Across the 140 checks of repaired drafts and planted-mistake drafts, 1 did. Across the 48 checks with planted slips, 10 did. At threshold 2.0 those counts would drop to 0 and 1, too late to matter. One extra retry for 1 in 18 first drafts is a fair trade.

## Known limits

- **Verifiers under-call severity.** Of the 39 remarks about something genuinely misleading, 22 were labeled minor. Of the 32 checks on first drafts containing a real misleading claim, only 17 raised a critical remark; doubt caught one more. Always read the remarks shipped with an answer.
- **Single-verifier recall is partial.** One verifier surfaces about 60 % of what four verifiers find together, and about 80 % of misleading issues. "Checked" does not mean error-free.
- **Doubt saturates.** Verifiers rarely list more than ten items no matter how messy a draft is. Most poor answers are rejected by a critical remark, not by doubt.
- **Single-wiki sample.** Planted mistakes were easier to catch than organic ones. Measurements come from one wiki, one model pair, and one day. Different verifiers have different baselines, which is why per-wiki learning exists.

## Measuring again

`scripts/measure_remarks.py` runs the measurement pipeline against the real author and verifier: `setup`, `draft`, `check`, `repair`, `plant`. Re-run it when changing the `ask-verifier` prompt or verifier model, then update `USUAL` in `src/llm_wiki/ask/doubt.py`. A full run takes a few hundred sessions on your Claude plan.

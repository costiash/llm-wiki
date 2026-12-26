# How many small remarks are still normal

Every answer for the project is checked by a second session before it gets out. A session that reads closely nearly always finds something small. So the question is not whether it found something, but whether that is still normal. This page says how the tool decides that, and what was measured to get there.

## The rule

1. **One critical remark sends the answer back.** Critical is what would make somebody who only has the answer believe or do something that the pages do not support.
2. **Minor remarks go out with the answer.** Whoever asked sees them, and is told that nobody has checked them.
3. **If there are unusually many minor ones, the author tries again.** "Unusually many" is a number, called doubt. From 1 on, the draft goes back.
4. **Small things alone never cost anybody the answer.** If the author breaks or the time runs out, the draft from before goes out with its remarks. Only if a verifier finds something critical in a later draft that answers the question it does not, because the same sentence can stand in the old one.

## Doubt

The idea is that of the phi accrual failure detector (Hayashibara and others, 2004), which this tool also uses to tell a slow session from a dead one. That detector does not ask "how long was it quiet", but "how unlikely is it that a living session is quiet for so long". Here it is the same with text:

| Failure detector | Answer |
|---|---|
| signs of life | sentences without a remark |
| a silence | minor remarks |
| how often signs usually come | how many remarks a usual answer gets for each word |
| phi = -log10 of the chance that a living session is quiet for so long | doubt = -log10 of the chance that a usual answer of this length gets so many minor remarks, or more |

The chance comes from a Poisson distribution. A usual first draft gets 4 minor remarks for every 1,000 words, and an answer below 250 words counts as one of 250. With that, doubt reaches 1 at:

| Words | Minor remarks |
|---|---|
| 250 | 3 |
| 500 | 5 |
| 1,000 | 8 |
| 1,500 | 10 |

A wiki also learns from its own answers of the last 30 days: from the first draft of each question, because a repaired one gets fewer remarks. What was measured weighs as much as 10,000 words of its own. What counts as usual can at most halve or double, or a wiki whose answers get worse and worse would find that normal. These three numbers (30 days, 10,000 words, twice) were chosen, not measured.

`ask wait` and `ask show` give `remarks` and `doubt` with each answer. The functions are in `src/llm_wiki/ask/doubt.py`.

## What was measured

In December 2026, with the pages of one large wiki, Opus as the author and Sonnet as the verifier: 24 questions (8 that one or two pages answer, 8 that join a few pages, 8 wide ones), each answered by the real author. Every check below is a session of its own that did not know of the others.

| Drafts | Checks | Without any remark | With a critical one | Minor remarks per check | Doubt 1 or more |
|---|---|---|---|---|---|
| 24 first drafts | 96 | 9 | 17 | 3.8 | 4 |
| the same 24, with a clearer text for the verifier | 48 | 5 | 7 | 3.9 | 4 |
| 22 repaired once | 44 | 7 | 2 | 2.6 | 0 |
| 24 with one planted serious mistake | 96 | 0 | 96 | 3.0 | 1 |
| 12 with 2 to 5 planted slips | 24 | 0 | 8 | 4.6 | 4 |
| 12 with 6 to 15 planted slips | 24 | 0 | 18 | 5.9 | 6 |

The second row was measured last: until then, two texts that the verifier reads weighed an unnamed gap differently. Where nothing else is said, the numbers on this page are from the first text.

Six other sessions compared all 380 remarks from the first row with the pages, without knowing how heavy the verifiers had found them.

**What repeats, and can be counted on:**

- **"No remark" is no useful bar.** Only 9 of 96 checks had none. A repair helps, but not enough: 37 of 44 checks of repaired drafts still had a remark. It takes away about a third of the small ones and makes the answer 15 % longer, which gives the next verifier more to remark on.
- **The remarks are right.** 376 of 380 were. But only 39 were about something that really misleads.
- **When a verifier says "critical", that is right.** 17 of 19 critical remarks were about something that misleads. All 24 planted mistakes were found and called critical, by each of four verifiers. The other way round it holds less well; see below.
- **The number of minor remarks grows with the length** of the answer: the correlation is 0.8 over all of them, mostly because questions that one or two pages answer get short answers, and 0.3 to 0.4 among questions of one kind. For first drafts it is steadier than chance would make it. That is what makes it something to measure.
- **It is no reliable alarm for serious mistakes.** Answers with a planted mistake got no more minor remarks than the others. First drafts with something misleading of their own did get more (5.6 against 2.8 per check), in good part because they are longer, but only 1 of those 32 checks reached doubt 1. With the clearer text it was 4 of 16, against none of the 32 checks of the other drafts, and in none of the 4 was a critical remark: there, doubt alone sent the draft back. They come from two drafts only, so this proves little. So doubt never stands in for the weight of a remark; it only tells a careless answer from a usual one.

**Why 1:** of the 144 checks of first drafts, with both texts, 8 reached it, which is 1 in 18; of the 140 checks of repaired ones and of those with a planted mistake, 1 did. Of those with slips, 10 of 48 did. At 2 it would have been none and 1: too late to be of use. For a try more, that is a fair price.

## What it cannot do

- **A verifier often weighs a mistake too lightly.** Of the 39 remarks about something that misleads, 22 were called minor. Of the 32 checks of first drafts with something misleading of their own, only 17 had a critical remark; doubt sent back one more. That is the best reason why the remarks go out with the answer: read them.
- One verifier names about 60 % of what four of them name together, and about 80 % of what misleads. "Checked" does not mean that nothing is left.
- Doubt sees only a part of carelessness. A verifier rarely names more than ten things, however many there are. Most of the careless answers went back because of a critical remark, not because of doubt.
- The planted mistakes were easier to find than those that happen by themselves, as the numbers above show. It was one wiki, one pair of models and one day. With another verifier the usual number is another one; that is what the learning is for.

## Measuring again

`scripts/measure_remarks.py` does the steps with the real author and the real verifier: `setup`, `draft`, `check`, `repair`, `plant`. Do it again when the text of the verifier (`ask-verifier`) or its model changes, and correct `USUAL` in `doubt.py`. It takes a few hundred sessions of your plan.

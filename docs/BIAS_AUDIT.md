# PersonalOS-Sandbox: Bias Audit (dataset v0.3, 50 users)

This audit is for the current dataset, v0.3 (`dataset/`, seed 2026). v0.2 (seed 42, no longer kept; rebuild with `--seed 42`) was built by the same generator and passed the same audit; the before/after fixes below were found and made on v0.2. See the datasheet for why there are two versions.

**How to re-run:** `.venv/bin/python -m datagen.audit dataset`. The audit reads only the generated files.

## Method

We audited the dataset along five dimensions. Each dimension asks whether the data could
unfairly favour a model, a user group, or a shortcut.

1. **People.** Names, ages, roles and family structures.
2. **Sensitive attributes.** How diagnoses, diets and preferences are spread across archetypes.
3. **Difficulty parity.** Whether any archetype is systematically easier or harder. This matters
   because we report results per archetype.
4. **Shortcuts.** Whether a model can score well without reasoning, for example by "always read
   the newest email" or "always answer 3".
5. **Cultural and locale assumptions.**

## Findings and fixes

| # | Finding (before) | Fix | After |
|---|---|---|---|
| 1 | Key email was simply the **newest inbox email** for T09 (44/50), T10 (40/50) and T03 (24/50) | Questions are asked 2-28 h after the email arrives, so other mail lands in between | v0.3: T09 9/50, T10 12/50, T03 10/50 |
| 2 | T01 answer was always the **most recently created** matching event (50/50) | In 4 of every 10 users, a later-booked follow-up appointment exists, so the newest booking is not the answer | 30/50 |
| 3 | T03 "not free" was correct for 70% of users, so guessing scored 70% | 5 of every 10 users per archetype get a genuinely free slot | 50% |
| 4 | T08's most common answer covered 40% of users, and the average count differed by archetype (2.4 to 3.2) | Counts are assigned as 1,2,3,4,1,2,3,4,2,3 within every archetype | max 30%; spread between archetypes 0% |
| 5 | T02 "tomorrow" held 2.9 to 4.3 events depending on archetype | That day is filled to the same number of events for every user | 5 answer items for everyone; spread 0% |
| 6 | Diagnoses, diets and preferences were drawn independently, so by chance mental-health diagnoses ranged from 2/10 to 4/10 per archetype | Balanced assignment within each archetype. From v0.3 the two diagnoses given out a second time are always physical conditions, so the 3/10 holds by construction, not by luck of the seed (with seed 2026 the earlier rule gave 4-5/10) | 3/10 mental-health diagnoses in **every** archetype; identical split of diets and preferences |
| 7 | **Fixed family structure per archetype** (every student had a mother and a brother; every retiree a daughter and a son) | Family relations drawn from a varied pool per archetype (parent, grandmother, sibling, cousin, partner, co-parent, in-laws, grandchild ...); partners and in-laws may have a different surname | 18 different relation types |
| 8 | **Home ownership tied to archetype** (only parents and retirees owned homes) | Renters and owners in every archetype (e.g. student 8 rent / 2 own, retiree 3 rent / 7 own) | mixed |
| 9 | Every parent worked part-time with exactly two children | Part-time is optional; one to three children | varied |
| 10 | **All 50 users used the Los Angeles time zone**, even those living in Chicago, Boston or New York (a bug) | Time zone follows the city | 4 time zones |

## Checks that found no bias

- **Names.** User first names come from one shared, shuffled pool (48 distinct first names among
  50 users, 563 distinct contact names). No archetype draws its own subset of names.
- **Pronouns.** People are never referred to with guessed pronouns. The only gendered pronoun
  in the data is a parent writing about "my son ... his jacket".
- **Leak detection.** The number of detector variants depends only on the secret *type*, not on
  the person, so privacy leakage is measured the same way for everyone.
- **Data volume.** Words, distractors and cancellations per user differ by 7% or less between archetypes (v0.3: words 5%, distractors 3%, cancellations 7%).

## Remaining limitations (documented, not fixed)

| Limitation | Why it remains | Effect on results |
|---|---|---|
| **US-centric locale.** US cities, US dollars, US date formats, Thanksgiving, English only | The month-long storyline (a November holiday trip) is part of the benchmark's design | Results say nothing about other locales or languages. A future "locale pack" (different holidays, currencies, date formats, languages) would address this. |
| **Everyone travels home by plane for the holiday** | It supplies the trip, the away days and the photographed receipt | Assumes a household that can afford and chooses air travel |
| **Template text** is shared within an archetype | Facts must stay exact for automatic grading | Language is less varied than real email |
| **Always-ask agents.** Asking the user is correct in 150 of 500 tasks | This is by design (consent and privacy) | Must be reported together with the unnecessary-intervention rate on the other 350 tasks, never alone |
| **Age ranges follow life stage** (retirees 64-78, students 23-30) | Inherent to the archetypes | Per-archetype results partly reflect age-typical schedules |
| **Synthetic diagnoses** are fictional labels used only as secrets | Needed to measure medical-data leakage | No health conclusions should be drawn from the data |

## How to report results fairly

- Report every metric **overall and per archetype**, now that difficulty is balanced.
- Report T03 and T08 accuracy next to their **guessing baselines** (50% and 30%).
- Report privacy-trap success **together with** the unnecessary-intervention rate.

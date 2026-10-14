# Verdict rules: a rule engine for the fraud verdict

Date: 13 October 2026. Branch: `feat/verdict-rules` (on top of `feat/near-copy`).

## Goal

Replace the hard-coded verdict logic with a rule engine that can be edited from
the console the way stage rules are, and prove with a test bench on real photos
that it catches three kinds of fraud:

- **Tampering:** an edited copy of an earlier photo, or an AI-made picture.
- **Re-upload elsewhere:** a photo already filed, filed again on another account.
- **Invalid upload in the same area:** a different building, the account's own
  photo repeated, or one photo or site shared between accounts.

## Decisions already made (Soumya, 13 October 2026)

- "Different building", "own photo repeated" and "shared between accounts" all
  count as invalid uploads in the same area.
- **No progress is not fraud.** It is counted and not shown as a flag. A site
  that does not progress over a long period is labelled "not on the priority
  list". The stage detection data is the source for this.
- **Every bar and switch lives in the rule engine**, like the stage rules.
- The AI-edit check becomes a rule. It stops being a separate review reason.
- Both routes (watcher and queue) draw the 300 m circle.
- Test bench: the larger one, about ₹140 (100 accounts with 3 stored visits
  each, about 60 test uploads).
- GPS and location fraud are out of scope: handled in the app.
- The AI judge's instructions and the questions it is asked are not changed.
  Adding rules to them has dropped duplicate detection from 18 of 19 to 1–5.

## What exists today

`judgement.judge_upload` produces one verdict per upload:

1. `by_identity` settles a byte-identical file or a pixel `same_frame` copy with
   no model call.
2. Otherwise the AI judge answers six fields from the stored questionnaires.
3. Five fixed functions then strike or raise the answer, in a set order.
4. `verdict_model.FLAG_RULES` labels rows for the Verdict screen.

Gaps found in the earlier-uploads comparison:

- Only photos already processed can be compared, and the record tables are empty.
- The queue route passes no circle to `candidates.gather`, so the "within 300 m"
  source is empty there.
- A verdict with nothing to compare reads `no_evidence`, like one checked
  against 25 photos.
- When the judge cannot be asked (no candidates, switched off, over the ceiling)
  nothing about the photo itself is checked either.

## Design

### Facts

Each upload gets a fixed set of named facts, computed in code by
`app/core/verdict_facts.py` from the candidate set, the stored questionnaire,
the tamper row and the judge's answer. A fact is a yes/no, a number or a choice.
A number that could not be measured is empty, and an empty number satisfies no
comparison.

| Fact | Kind | Meaning |
|---|---|---|
| `same_file_other_account`, `same_file_same_account` | yes/no | the identical file was found |
| `same_shot_other_account`, `same_shot_same_account` | yes/no | the pixel line-up says one shot, edited |
| `same_view_other_account`, `same_view_same_account` | yes/no | the pixel line-up says a second photo of one view |
| `photos_compared` | number | earlier photos in front of the verdict |
| `own_photos_compared` | number | of those, on the same account |
| `own_best_similarity`, `own_best_agreement` | number | best match against the account's own photos |
| `other_best_similarity`, `other_best_distance_km` | number | best match on another account, and how far away |
| `building_work` | yes / no / unknown | from the questionnaire |
| `selfie`, `screen_photo` | yes/no | from the questionnaire |
| `ai_shape` | yes/no | the picture has an AI tool's shape |
| `judge_asked` | yes/no | whether the AI judge answered |
| `judge_verdict`, `judge_kind` | choice | what it said |
| `judge_says_reused` | yes/no | it called this a reused or identical photo |
| `judge_similarity` | number | similarity of the photo it named |
| `judge_same_account` | yes / no / unknown | whether that photo is on the same account |

An account that could not be read counts as the same account for the copy
facts, as it does today.

### Rules

A rule set is JSON: a list of rules plus settings. A rule is:

- `id`, `name`, `family` (`reupload`, `tampering`, `same_area`, `judge`, `note`)
- `when`: a list of conditions, all of which must hold. A condition is one fact,
  one operator (`is`, `is_not`, `at_least`, `at_most`, `below`, `above`,
  `one_of`) and one value.
- `outcome`: `fraud`, `suspected`, `judge` (the judge's own word) or `note`
- `kind`: the fraud kind written on the row
- `reason`: one sentence; `{fact}` is replaced by the fact's value
- `enabled`
- `settles`: the verdict is final without asking the judge
- `builtin`: a starting rule; it can be switched off and its numbers changed,
  but not deleted

The verdict is the worst outcome among the rules that fired: fraud, then
suspected, then nothing. Every fired rule is recorded with its reason.

Starting rules:

| id | Family | Fires when | Outcome | Settles |
|---|---|---|---|---|
| `same_file_other_account` | reupload | identical file, another account | fraud | yes |
| `edited_copy_other_account` | tampering | same shot, another account | fraud | yes |
| `own_photo_repeated` | same_area | identical file, same account | suspected | yes |
| `edited_copy_own_photo` | tampering | same shot, same account | suspected | yes |
| `judge_reused` | reupload | judge says reused, similarity ≥ 0.90, not the same account | judge | no |
| `judge_other` | judge | judge says fraud or suspected, and not "reused" | judge | no |
| `different_building` | same_area | ≥ 1 own photo compared, similarity < 0.75, agreement < 0.70 | suspected | no |
| `shared_between_accounts` | same_area | same view with another account's photo | suspected | no |
| `no_building_work` | same_area | questionnaire says no building work | suspected | no |
| `ai_picture_shape` | tampering | AI tool's picture shape | suspected | no |
| `nothing_to_compare` | note | no earlier photo compared | note | no |

Settings in the rule set: `no_progress_days` (60) and `no_progress_visits` (3)
for the priority label.

### How a verdict is produced

`judge_upload` keeps its signature and its `Judgement` result.

1. Build the facts that need no judge. Evaluate the rules.
2. If a rule that settles fired, answer without the judge. `by_identity` still
   builds that answer, restricted to the copy rules that are switched on, so
   the candidate it names and its wording do not change.
3. Otherwise ask the judge exactly as today. If it cannot be asked, the rules
   about the photo itself still run, and the answer says the judge was not asked.
4. Add the judge facts and evaluate again.
5. Write the row: `fraud` is the worst outcome. A judge call that no rule
   accepted is struck to `no_evidence`, with the existing sentences from
   `_bound_identity` and `_spare_same_dealer`, now driven by the `judge_reused`
   rule's own bar and account condition. The two built-in raise rules keep their
   existing sentences. Any other rule writes its own reason.
6. `Judgement` gains `rules` (the fired rules), `rule_version` and `facts`.

With the starting rule set, existing verdicts do not change except where this
document says so: the AI shape and the no-building-work rules now also run when
the judge is not asked, and `shared_between_accounts` and `nothing_to_compare`
are new.

The queue route computes the 300 m circle with `plan_area` and passes it to
`gather`. It reads only; it does not process missing neighbours.

The worker stops adding the `tamper` review ground. A flagged verdict already
opens the review.

### Storage

- `verdict_rule_versions`: `version`, `published_at`, `author`, `note`, `body`
  (the rule set as JSON), `active`. One row is active. With no rows, the
  starting rule set in code is used. Mirrors `stage_prompt_versions`.
- `image_verdicts`: an append-only log, one row per verdict: `image_id`,
  `source_url`, `dealer_id`, `judged_at`, `rule_version`, `verdict`, `top_rule`,
  `rules` (JSON), `facts` (JSON), `decided_by` (`rules`, `judge`, `identity`),
  `cost_usd`. Written by `judge_upload`, never fatal.

### API

Under `/api/v1/rules/verdict`:

- `GET` — the live rule set, its version, the version list, the fact catalogue
  and the operators.
- `POST` — publish a new version (`rules`, `settings`, `note`, `author`). Invalid
  rule sets are refused with the reasons.
- `POST /{version}/activate` — make an earlier version live.
- `POST /try` — replay a rule set over the stored facts in `image_verdicts` and
  report how many verdicts would change, and which.
- `GET /log` — recent verdicts with their fired rules.

### Console

- **Rules page, new "Verdict rules" tab.** Rules grouped by family. Each row has
  a switch, the outcome, and its conditions with editable numbers. "Add rule"
  builds a rule from facts, operators and values. "Try" shows what would change
  on stored verdicts. "Publish" saves a version; the version list can make an
  older one live.
- **Verdict page.** Each row shows the rules that fired.
- "Not progressing" is removed from the verdict flags.

### Priority label

`app/core/site_priority.py` reads the stage detection data for a site and
counts the latest run of visits with no stage progress. When the run reaches
`no_progress_visits` visits spanning `no_progress_days` days, the site is "not
on the priority list". It is shown on the Stage detection screen. It is never a
fraud flag.

### Test bench

`scripts/fraud_bench.py`, run from `py-image-analysis/`:

- `seed`: store 3 real visits for each of 100 accounts through the normal
  ingest. A fourth visit per account is kept back as an honest control.
- `run`: file test uploads through the test-upload route and read the verdict
  log. Each case names the rule it expects.
- `report`: one line per case: expected rule, fired rules, pass or fail, cost.

Cases: recoloured, cropped, mirrored and patched copies of an own photo; the
same on another account; the identical file on the same account and on another;
another account's photo filed as this account's (different building); an own
photo in an AI tool's shape; and honest controls that must not be flagged.

## Error handling

- A rule set that fails validation is never made live.
- If the stored rule set cannot be read, the starting rule set is used and the
  verdict says so in its gaps.
- A fact that cannot be computed is empty; rules that need it do not fire.
- Writing the verdict log never fails a verdict.

## Testing

- Unit tests for facts, conditions, evaluation and validation.
- The existing `test_judgement.py` and `test_near_copy.py` stay green under the
  starting rule set.
- New tests for the settle step, the struck judge call, the photo-only rules
  without a judge, the stores, the routes and the replay.
- The bench is the end-to-end proof.

## Out of scope

- Weights or a learned score. It needs reviewed photos first.
- Changing the judge's instructions.
- GPS and location checks.
- A head-office review queue screen.

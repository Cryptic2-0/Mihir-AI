# Verdict rules: what decides fraud, and how to change it

Built 2026-10-13 and 2026-10-14 on branch `feat/verdict-rules`. Design:
`docs/superpowers/specs/2026-10-13-verdict-rules-design.md`. Code:
`app/core/verdict_rules.py` (the rules), `verdict_facts.py` (the facts),
`verdict_rule_store.py` (the versions), `verdict_record.py` (the log),
`judgement.apply_rules` (where they meet the AI judge's answer),
`app/api/v1/endpoints/verdict_rules.py` (the routes), and the console's
**Rules → Verdict rules** tab.

## The idea

Before this, a verdict was decided in four places: a settle step for identical
files, the AI judge's instructions, five fixed functions run in a set order, and
a table of labels. Nothing recorded which of them produced a call, and changing
a bar meant changing code.

Now a verdict is decided in two steps:

1. **Facts.** Code works out a fixed set of named facts about an upload. For
   example: the identical file is on another account; the best match against
   this account's own photos is 0.41; the AI judge said suspected.
2. **Rules.** A rule is a list of conditions over those facts, all of which must
   hold, and an outcome: `fraud`, `suspected`, `judge` (take the AI judge's own
   word) or `note`. **The verdict is the worst outcome among the rules that
   fire.** Every fired rule is kept with its reason, so the reviewer sees why.

A new rule over the existing facts needs no code. A new fact does.

The AI judge's instructions are not changed. Adding rules to them dropped
duplicate detection from 18 of 19 to between 1 and 5 of 19, three times. So what
the service makes of the judge's answer is said in the rules instead.

## The starting rules

| Rule | Fires when | Outcome | Settles without the judge |
|---|---|---|---|
| `same_file_other_account` | the identical file is on another account | fraud | yes |
| `edited_copy_other_account` | an edited copy (same shot) is on another account | fraud | yes |
| `own_photo_repeated` | the identical file is filed again on this account | suspected | yes |
| `edited_copy_own_photo` | an edited copy of this account's own photo | suspected | yes |
| `judge_reused` | the judge says reused, similarity ≥ 0.90, not this account's photo | the judge's word | no |
| `judge_other` | the judge says fraud or suspected, and not reuse | the judge's word | no |
| `different_building` | ≥ 1 own photo compared, best similarity < 0.75 and best answer agreement < 0.70 | suspected | no |
| `shared_between_accounts` | a second photo of the same view is on another account | suspected | no |
| `no_building_work` | the questionnaire read no building work | suspected | no |
| `ai_picture_shape` | the picture has an AI tool's shape | suspected | no; **switched off** |
| `nothing_to_compare` | 0 earlier photos compared | note | no |

**`ai_picture_shape` is parked** (2026-10-14). It ships switched off, and the
intake check that feeds it is off too (`TAMPER_CHECK_ENABLED=false`). The code
is kept for later. Edited copies of real photos are still caught: that is the
pixel line-up in the copy rules, not this rule.

**"Not progressing" is no longer a verdict flag.** A site with no progress is
not a fraud. The count is kept and turned into one label on the Stage detection
screen, "Not on priority list", when a site shows no progress over at least
`no_progress_visits` visits (3) and `no_progress_days` days (60). Both numbers
are settings of the rule set. See `app/core/site_priority.py`.

## How a verdict is produced

1. The live rule set is read once (remembered for 30 s). If the store cannot be
   read, the starting rules are used and the verdict says so in its gaps.
2. The copy rules settle what they can: a certain copy is decided without the
   AI judge, at the outcome its rule gives.
3. Otherwise the AI judge is asked. Its answer passes the two reuse guards,
   which are `judge_reused`'s own conditions, with that rule's numbers. Then the
   facts are read and the rules evaluated.
4. A judge's fraud or suspected call that no rule takes is struck to
   `no_evidence`, with a note saying so.
5. Every other rule that fired raises the verdict to its outcome. Rules only
   ever raise; none lowers a call another rule took.
6. If the judge is not asked or does not answer, the rules that read only the
   photo and its copies still run. If one flags, that is the verdict
   (`decided_by = rules`).
7. Every verdict is written to `image_verdicts` with its facts, the rules that
   fired and the rule-set version.

Two environment settings that predate the rules still switch their rule off:
`DEALER_MISMATCH_SIMILARITY` or `DEALER_MISMATCH_SCENE_AGREEMENT` at 0 turns off
`different_building`, and `SUSPECT_WITHOUT_CONSTRUCTION=false` turns off
`no_building_work`. The console marks such a rule "Off by an environment setting".

## Changing the rules

On **Rules → Verdict rules**:

- **Switch** a rule on or off, change its **outcome**, or change its **numbers**.
  A starting rule cannot be deleted; switch it off instead.
- **Add rule**: name, id, family, outcome, conditions and the sentence the
  reviewer reads (`{fact_name}` puts in that fact's value).
- **Try on past verdicts**: reads the draft over the newest 500 logged verdicts
  and says how many would change, with examples. It is free and writes nothing.
- **Publish**: the draft becomes the next version and is live on the next
  verdict. The service checks the whole set first and refuses it with every
  problem listed.
- **Versions → Make live**: rolls back to an earlier version.

The same through the API:

    GET  /api/v1/rules/verdict                 the rules in force, history, vocabulary
    POST /api/v1/rules/verdict                 {rules, settings, note, author}
    POST /api/v1/rules/verdict/{v}/activate    roll back
    POST /api/v1/rules/verdict/try             {rules, settings, limit}
    GET  /api/v1/rules/verdict/log?limit=100   the newest verdicts and their rules

What a published set may not do:
- a flagging rule with no conditions, which would flag every photo;
- a condition on a fact that does not exist, or a value of the wrong kind;
- a settling rule that reads the judge, or one whose outcome is not fraud or suspected;
- remove a starting rule.

**What Try cannot know.** A copy that was settled without the judge, under a set
that would no longer settle it, would go to the judge, whose answer was never
asked. Those are counted (`needs_judge`) and left as they were. And the judge's
facts are read after the reuse guards, so a reuse call that a stricter bar
struck cannot be re-opened by trying a looser one.

## The queue route now sees the 300 m circle

`ingest_worker.check_fraud`, the route an app upload takes, now plans the same
300 m circle the watcher does, from what the corpus already holds
(`allow_embed=False`, so nothing is bought). Before, its "nearby" source was
always empty.

## The bench

`scripts/fraud_bench.py` (`seed`, `run`, `report`) puts real CRM visits into the
corpus, files made-up frauds as decoy uploads on real accounts, runs the real
auto watcher over them, and scores each verdict against the rule it must fire.
The results are below.

<!-- bench results -->

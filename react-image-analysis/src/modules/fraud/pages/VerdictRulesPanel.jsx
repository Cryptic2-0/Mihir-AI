/**
 * Verdict rules — what decides fraud, edited, tried and published without a deploy.
 *
 * A verdict is the worst outcome among the rules that fire on an upload's facts.
 * This panel edits the rule set as a draft in the browser: switch a rule on or
 * off, change what it calls a photo, change its numbers, add a rule of your own.
 * Nothing changes for any photo until Publish.
 *
 * **Try before publishing, and it is free.** Every verdict is logged with the
 * facts it was reached on, so Try reads the draft over the newest of them and
 * says which verdicts would change -- no photo fetched, no model asked.
 *
 * The service checks the whole set before it goes live; the problems shown here
 * as you type are the same checks, said early.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  Badge,
  Btn,
  Field,
  GhostButton,
  Notice,
  PageState,
  Section,
  Select,
  Spinner,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import {
  activateVerdictRules,
  getVerdictRules,
  publishVerdictRules,
  tryVerdictRules,
} from "../api.js";
import {
  FAMILY_LABELS,
  OUTCOME_LABELS,
  blankRule,
  byFamily,
  defaultValue,
  describeCondition,
  operatorsFor,
  problemsOf,
  sameRules,
} from "../lib/verdictRules.js";
import { shortDate } from "../lib/format.js";

const copy = (value) => JSON.parse(JSON.stringify(value));

// The shared field at a set width. `fieldClass` carries `w-full`, and an appended
// width does not reliably beat it, so the width is swapped rather than added.
const sized = (width) => fieldClass.replace("w-full", width);

/** One condition's value, as the input its fact's kind needs. */
function ValueInput({ fact, value, onChange, disabled }) {
  if (fact?.kind === "flag") {
    return (
      <Select
        value={value ? "yes" : "no"}
        disabled={disabled}
        onChange={(picked) => onChange(picked === "yes")}
        options={[{ value: "yes", label: "yes" }, { value: "no", label: "no" }]}
        className="w-20"
      />
    );
  }
  if (fact?.kind === "number") {
    return (
      <input
        type="number"
        step="0.01"
        value={Number.isFinite(value) ? value : ""}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value === "" ? NaN : Number(event.target.value))}
        className={`${sized("w-24")} h-8`}
      />
    );
  }
  const choices = fact?.choices || [];
  if (Array.isArray(value)) {
    return (
      <input
        value={value.join(", ")}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value.split(",").map((one) => one.trim()).filter(Boolean))}
        className={`${sized("w-48")} h-8`}
        title={`Any of: ${choices.join(", ")}`}
      />
    );
  }
  return (
    <Select
      value={value}
      disabled={disabled}
      onChange={onChange}
      options={choices.map((choice) => ({ value: choice, label: choice }))}
      className="w-36"
    />
  );
}

/** A condition. A starting rule's conditions keep their fact and comparison; only
 *  the value is editable, which is how its numbers change. */
function ConditionRow({ condition, facts, operators, locked, onChange, onRemove }) {
  const fact = facts[condition.fact];
  if (locked) {
    return (
      <div className="flex items-center gap-2 flex-wrap text-xs">
        <span className="text-foreground/85">{describeCondition({ ...condition, value: "" }, facts)}</span>
        <ValueInput fact={fact} value={condition.value} onChange={(value) => onChange({ ...condition, value })} />
      </div>
    );
  }
  const allowed = operatorsFor(fact, operators);
  return (
    <div className="flex items-center gap-2 flex-wrap text-xs">
      <Select
        value={condition.fact}
        onChange={(name) => {
          const next = facts[name];
          onChange({ fact: name, op: operatorsFor(next, operators)[0] || "is", value: defaultValue(next) });
        }}
        options={Object.entries(facts).map(([name, spec]) => ({ value: name, label: spec.label }))}
        className="w-72"
      />
      <Select
        value={condition.op}
        onChange={(op) => onChange({
          ...condition,
          op,
          value: op === "one_of" ? [defaultValue(fact)] : (Array.isArray(condition.value) ? defaultValue(fact) : condition.value),
        })}
        options={allowed.map((op) => ({ value: op, label: op.replace(/_/g, " ") }))}
        className="w-28"
      />
      <ValueInput fact={fact} value={condition.value} onChange={(value) => onChange({ ...condition, value })} />
      <GhostButton size="sm" onClick={onRemove} title="Remove this condition">Remove</GhostButton>
    </div>
  );
}

function RuleCard({ rule, facts, operators, outcomes, families, envOff, onChange, onRemove }) {
  const builtin = Boolean(rule.builtin);
  const set = (fields) => onChange({ ...rule, ...fields });
  const outcomeOptions = outcomes
    .filter((outcome) => outcome !== "judge" || rule.outcome === "judge")
    .map((outcome) => ({ value: outcome, label: OUTCOME_LABELS[outcome] || outcome }));
  return (
    <div className={`flex flex-col gap-3 rounded-xl border border-border p-4 ${rule.enabled ? "" : "opacity-60"}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-3 min-w-0">
          <Toggle checked={rule.enabled} onChange={(enabled) => set({ enabled })} label="" />
          {builtin ? (
            <span className="text-sm font-semibold text-foreground">{rule.name}</span>
          ) : (
            <input
              value={rule.name}
              placeholder="Rule name"
              onChange={(event) => set({ name: event.target.value })}
              className={`${sized("w-56")} h-8`}
            />
          )}
          {builtin
            ? <code className="text-[11px] text-muted-foreground">{rule.id}</code>
            : (
              <input
                value={rule.id}
                placeholder="rule_id"
                onChange={(event) => set({ id: event.target.value.trim() })}
                className={`${sized("w-40")} h-8 font-mono`}
              />
            )}
          {rule.settles && <Badge word="checked">Settles without the AI judge</Badge>}
          {envOff && <Badge word="disabled">Off by an environment setting</Badge>}
        </div>
        <div className="flex items-center gap-2">
          {!builtin && (
            <Select
              value={rule.family}
              onChange={(family) => set({ family })}
              options={families.map((family) => ({ value: family, label: FAMILY_LABELS[family] || family }))}
              className="w-36"
            />
          )}
          <Select
            value={rule.outcome}
            onChange={(outcome) => set({ outcome })}
            options={outcomeOptions}
            className="w-44"
          />
          {!builtin && <GhostButton size="sm" onClick={onRemove}>Delete rule</GhostButton>}
        </div>
      </div>

      <div className="flex flex-col gap-2 pl-1">
        <span className="text-[11px] uppercase tracking-wide text-muted-foreground">
          {rule.when.length ? "Fires when all of these hold" : "No conditions yet"}
        </span>
        {rule.when.map((condition, at) => (
          <ConditionRow
            key={at}
            condition={condition}
            facts={facts}
            operators={operators}
            locked={builtin}
            onChange={(next) => set({ when: rule.when.map((one, i) => (i === at ? next : one)) })}
            onRemove={() => set({ when: rule.when.filter((_, i) => i !== at) })}
          />
        ))}
        {!builtin && (
          <div>
            <GhostButton
              size="sm"
              onClick={() => {
                const [name, spec] = Object.entries(facts)[0];
                set({ when: [...rule.when, { fact: name, op: operatorsFor(spec, operators)[0], value: defaultValue(spec) }] });
              }}
            >
              Add condition
            </GhostButton>
          </div>
        )}
      </div>

      {builtin ? (
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">{rule.reason}</p>
      ) : (
        <Field label="What the reviewer reads" hint="{fact_name} puts that fact's value in.">
          <input
            value={rule.reason}
            onChange={(event) => set({ reason: event.target.value })}
            className={`${fieldClass} h-8`}
          />
        </Field>
      )}
    </div>
  );
}

function TryResult({ found }) {
  if (!found) return null;
  const word = (key) => ({ fraud: "Fraud", suspected: "Suspected", clear: "Clear" }[key]);
  return (
    <div className="flex flex-col gap-3">
      <p className="m-0 text-xs text-foreground">{found.message}</p>
      {found.checked > 0 && (
        <div className="grid grid-cols-3 gap-2 text-xs max-w-md">
          {["fraud", "suspected", "clear"].map((key) => (
            <div key={key} className="rounded-xl border border-border p-3 flex flex-col gap-0.5">
              <span className="text-muted-foreground">{word(key)}</span>
              <span className="font-mono text-foreground">
                {found.before[key]} → {found.after[key]}
              </span>
            </div>
          ))}
        </div>
      )}
      {found.examples.length > 0 && (
        <ul className="m-0 pl-4 flex flex-col gap-1 text-xs">
          {found.examples.map((one) => (
            <li key={one.image_id}>
              <code className="text-[11px]">{one.image_id}</code>: {one.was} → {one.now}
              {one.rules.length > 0 && <span className="text-muted-foreground"> ({one.rules.join(", ")})</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function VerdictRulesPanel({ baseUrl, live }) {
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState(null);
  const [error, setError] = useState("");
  const [serverProblems, setServerProblems] = useState([]);
  const [said, setSaid] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const [tried, setTried] = useState(null);

  const take = useCallback((answer) => {
    setData(answer);
    setDraft(copy(answer.rule_set));
    setTried(null);
    setServerProblems([]);
  }, []);

  const load = useCallback(async (signal) => {
    setError("");
    try {
      take(await getVerdictRules(baseUrl, signal));
    } catch (exc) {
      if (exc.name !== "AbortError") setError(exc.message);
    }
  }, [baseUrl, take]);

  useEffect(() => {
    if (!live) return undefined;
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [live, load]);

  const problems = useMemo(
    () => (draft && data ? problemsOf(draft, data.facts, data.operators) : []),
    [draft, data],
  );
  const changed = Boolean(draft && data) && !sameRules(draft, data.rule_set);
  const envOff = new Set(data?.switched_off || []);

  async function act(kind, run) {
    setBusy(kind);
    setError("");
    setServerProblems([]);
    try {
      await run();
    } catch (exc) {
      const listed = exc.body?.detail?.problems;
      if (listed) setServerProblems(listed);
      else setError(exc.message);
    } finally {
      setBusy("");
    }
  }

  if (!data) {
    return error ? (
      <PageState kind="database" title="The verdict rules did not load" detail={error}
        action="Try again" onRetry={() => load()} />
    ) : (
      <div className="py-16 grid place-items-center text-muted-foreground"><Spinner className="w-5 h-5" /></div>
    );
  }

  const updateRule = (at, next) => setDraft({ ...draft, rules: draft.rules.map((one, i) => (i === at ? next : one)) });
  const removeRule = (at) => setDraft({ ...draft, rules: draft.rules.filter((_, i) => i !== at) });

  return (
    <div className="flex flex-col gap-6">
      {!data.saving && <Notice tone="warn">{data.message}</Notice>}
      {data.gap && <Notice tone="warn">{data.gap}</Notice>}
      {error && <Notice tone="bad">{error}</Notice>}
      {said && <Notice tone="ok">{said}</Notice>}

      <Section
        title="Verdict rules"
        aside={
          <span className="text-xs text-muted-foreground">
            {data.version ? `v${data.version} live` : "The starting rules are live"}
            {changed && " · unpublished changes"}
          </span>
        }
      >
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          A verdict is the worst outcome among the rules that fire. Every rule that fires is shown on
          the verdict with its reason. Starting rules can be switched off and their numbers changed,
          but not deleted.
        </p>
        {byFamily(draft.rules, data.families).map((group) => (
          <div key={group.family} className="flex flex-col gap-3">
            <h3 className="m-0 text-xs font-bold uppercase tracking-wide text-muted-foreground">
              {FAMILY_LABELS[group.family] || group.family}
            </h3>
            {group.rules.map(({ rule, at }) => (
              <RuleCard
                key={at}
                rule={rule}
                facts={data.facts}
                operators={data.operators}
                outcomes={data.outcomes}
                families={data.families}
                envOff={envOff.has(rule.id)}
                onChange={(next) => updateRule(at, next)}
                onRemove={() => removeRule(at)}
              />
            ))}
          </div>
        ))}
        <div className="flex gap-2 flex-wrap">
          <GhostButton onClick={() => setDraft({ ...draft, rules: [...draft.rules, blankRule()] })}>
            Add rule
          </GhostButton>
          <GhostButton disabled={!changed} onClick={() => { setDraft(copy(data.rule_set)); setTried(null); }}>
            Discard changes
          </GhostButton>
          <GhostButton onClick={() => { setDraft(copy(data.starting)); setTried(null); }}>
            Back to the starting rules
          </GhostButton>
        </div>
      </Section>

      <Section title="Site priority">
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          A site with no progress over at least this many visits and days is labelled “not on the
          priority list” on the Stage detection screen. It is not a fraud flag.
        </p>
        <div className="flex gap-4 flex-wrap">
          {[["no_progress_visits", "Visits"], ["no_progress_days", "Days"]].map(([name, label]) => (
            <Field key={name} label={label}>
              <input
                type="number"
                min="1"
                step="1"
                value={draft.settings[name] ?? ""}
                onChange={(event) => setDraft({
                  ...draft, settings: { ...draft.settings, [name]: Number(event.target.value) },
                })}
                className={`${sized("w-28")} h-8`}
              />
            </Field>
          ))}
        </div>
      </Section>

      <Section title="The uploader's own photos">
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          Every verdict also compares the photo with this many of the uploading employee's own
          photos: the ones most like it, on any account. The employee is the likeliest to reuse a
          picture. 0 turns it off.
        </p>
        <Field label="Photos compared">
          <input
            type="number"
            min="0"
            step="1"
            value={draft.settings.same_user_matches ?? 3}
            onChange={(event) => setDraft({
              ...draft, settings: { ...draft.settings, same_user_matches: Number(event.target.value) },
            })}
            className={`${sized("w-28")} h-8`}
          />
        </Field>
      </Section>

      <Section title="Front door">
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          Until this day (included) the front door lets a selfie through instead of sending it back,
          and the rule “Selfie let through at the door” flags it. Leave it blank to send selfies back.
        </p>
        <Field label="Let selfies through until">
          <input
            type="date"
            value={draft.settings.selfie_pass_until || ""}
            onChange={(event) => setDraft({
              ...draft, settings: { ...draft.settings, selfie_pass_until: event.target.value },
            })}
            className={`${sized("w-44")} h-8`}
          />
        </Field>
      </Section>

      <Section title="Try and publish">
        {(problems.length > 0 || serverProblems.length > 0) && (
          <Notice tone="bad">
            <ul className="m-0 pl-4">
              {[...problems, ...serverProblems].map((problem) => <li key={problem}>{problem}</li>)}
            </ul>
          </Notice>
        )}
        <div className="flex gap-2 flex-wrap items-end">
          <Btn
            busy={busy === "try"}
            disabled={problems.length > 0}
            onClick={() => act("try", async () => setTried(await tryVerdictRules(baseUrl, draft)))}
          >
            Try on past verdicts
          </Btn>
          <Field label="What changed" className="grow min-w-[16rem]">
            <input value={note} onChange={(event) => setNote(event.target.value)} className={`${fieldClass} h-8`} />
          </Field>
          <Btn
            kind="primary"
            busy={busy === "publish"}
            disabled={!changed || problems.length > 0 || !data.saving}
            onClick={() => act("publish", async () => {
              const answer = await publishVerdictRules(baseUrl, draft, note);
              take(answer);
              setNote("");
              setSaid(answer.message);
            })}
          >
            Publish
          </Btn>
        </div>
        <TryResult found={tried} />
      </Section>

      {data.versions.length > 0 && (
        <Section title="Versions">
          <ul className="m-0 p-0 list-none flex flex-col divide-y divide-divider">
            {data.versions.map((row) => (
              <li key={row.version} className="flex items-center justify-between gap-3 py-2 text-xs">
                <span className="flex items-center gap-2 min-w-0">
                  <span className="font-mono font-semibold">v{row.version}</span>
                  <span className="text-muted-foreground">{shortDate(row.published_at)}</span>
                  <span className="truncate">{row.note || "No note"}</span>
                  <span className="text-muted-foreground">{row.author}</span>
                </span>
                {row.active ? (
                  <Badge word="success">Live</Badge>
                ) : (
                  <GhostButton
                    size="sm"
                    disabled={Boolean(busy)}
                    onClick={() => act(`v${row.version}`, async () => {
                      const answer = await activateVerdictRules(baseUrl, row.version);
                      take(answer);
                      setSaid(answer.message);
                    })}
                  >
                    {busy === `v${row.version}` ? "Switching…" : "Make live"}
                  </GhostButton>
                )}
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}

/**
 * Queue status, read-only, on the Stage rules screen.
 *
 * This was the Start and Stop buttons for the auto watcher and the dialog for its
 * session rules. The watcher is now three step queues -- intake, verdict, stage --
 * each switched on and off in config-manager, so there is nothing here to press:
 * the line says what each queue is doing and where its switch is. The full panel,
 * with the failed jobs and the spend, is at the top of Pipeline.
 */
import { useQueues } from "./QueuesPanel.jsx";
import { Notice } from "./ui.jsx";
import { count } from "../lib/format.js";
import { STEPS, SWITCH_LINE, feederOn, queueTone, switchText } from "../lib/queues.js";

export default function WatchControls({ baseUrl, live }) {
  const { data, error } = useQueues(baseUrl, live);
  return (
    <div className="flex flex-col items-start gap-1.5">
      <div className="flex items-center gap-x-4 gap-y-1 flex-wrap text-[11px] text-muted-foreground">
        {data && (
          <span>
            <span className="font-semibold text-foreground/85">Feeder</span>{" "}
            {feederOn(data) ? "on" : "off (start it on Pipeline)"}
          </span>
        )}
        {data
          ? STEPS.map(([step, label]) => {
              const queue = data.queues?.[step];
              if (!queue) return null;
              return (
                <span key={step}>
                  <span className="font-semibold text-foreground/85">{label}</span>{" "}
                  {switchText(queue)} · {queueTone(queue)} · {count(queue.waiting)} waiting
                  {Number(queue.failed) > 0 ? ` · ${count(queue.failed)} failed` : ""}
                </span>
              );
            })
          : "Reading the queues…"}
      </div>
      <span className="text-[11px] text-muted-foreground">{SWITCH_LINE}</span>
      {error && <Notice tone="bad">{error}</Notice>}
    </div>
  );
}

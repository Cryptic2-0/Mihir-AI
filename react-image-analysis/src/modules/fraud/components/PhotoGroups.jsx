/**
 * History's Groups view, on the Turned away, Flagged and Fraud tabs: the subject's
 * photos with the photos they were flagged against, joined at 90% likeness within
 * one IHB and 95% across IHBs, one card per group, biggest first (built by `GET /history/{users|dealers}/{id}/groups`,
 * see app/core/history_groups.py).
 *
 * "Theirs" is the subject's own photo; "Matched" is one filed elsewhere that a
 * flagged comparison put beside it. A photo with a comparison opens it in the
 * Verdict window; one without (a turned-away photo never reached the fraud check)
 * stays a picture.
 */
import EvidenceImage from "./EvidenceImage.jsx";
import { Badge } from "./ui.jsx";
import { count, dayOnly } from "../lib/format.js";

function Tile({ photo, onOpen }) {
  const body = (
    <>
      <span className="relative block aspect-4/3 bg-subtle overflow-hidden">
        <EvidenceImage src={photo.url} alt="" loading="lazy" className="w-full h-full object-cover" />
        <span className="absolute top-1.5 left-1.5">
          <Badge word={photo.own ? "flagged" : "none"}>{photo.own ? "Theirs" : "Matched"}</Badge>
        </span>
      </span>
      <span className="px-2 pb-2 flex flex-col gap-px min-w-0 text-left">
        <span className="font-mono text-[11px] text-foreground/85">{dayOnly(photo.visit_date)}</span>
        <span className="text-[11px] text-foreground truncate">
          {photo.dealer_name || (photo.dealer_id ? `IHB ${photo.dealer_id}` : "no IHB")}
        </span>
        {!photo.own && (
          <span className="text-[10px] text-muted-foreground truncate">
            {`by ${photo.user_name || photo.post_user || "unknown"}`}
          </span>
        )}
      </span>
    </>
  );
  const frame = `flex flex-col gap-1.5 p-0 rounded-xl border bg-card overflow-hidden ${
    photo.own ? "border-destructive/40" : "border-border"}`;
  return photo.comparison_id ? (
    <button type="button" onClick={() => onOpen(photo)}
      className={`${frame} cursor-pointer transition-colors hover:border-primary/50
        focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40`}>
      {body}
    </button>
  ) : (
    <div className={frame}>{body}</div>
  );
}

export default function PhotoGroups({ groups, onOpen, loading = false, error = "", emptyMessage = "" }) {
  if (error) return <p className="m-0 px-6 py-7 text-center text-[13px] text-destructive">{error}</p>;
  if (!groups) {
    return loading ? (
      <p className="m-0 px-6 py-7 text-center text-[13px] text-muted-foreground">Grouping the photos…</p>
    ) : null;
  }
  if (!groups.length) {
    return <p className="m-0 px-6 py-7 text-center text-[13px] text-muted-foreground">{emptyMessage}</p>;
  }
  return (
    <div className="flex flex-col gap-3 p-4">
      {groups.map((group) => {
        const outside = group.photos.length - group.own;
        const span = group.first_visit && group.last_visit && group.first_visit !== group.last_visit
          ? `${dayOnly(group.first_visit)} – ${dayOnly(group.last_visit)}` : dayOnly(group.first_visit);
        return (
          <section key={group.photos[0].url} role="group"
            className="rounded-2xl border border-border p-3 flex flex-col gap-2.5">
            <span className="text-xs text-foreground/85">
              {[
                `${count(group.own)} of theirs`,
                outside ? `${count(outside)} matched elsewhere` : "",
                group.ihbs ? `${count(group.ihbs)} IHB${group.ihbs === 1 ? "" : "s"}` : "",
                group.first_visit ? span : "",
              ].filter(Boolean).join(" · ")}
            </span>
            <div className="grid gap-2.5" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))" }}>
              {group.photos.map((photo) => <Tile key={photo.url} photo={photo} onOpen={onOpen} />)}
            </div>
          </section>
        );
      })}
    </div>
  );
}

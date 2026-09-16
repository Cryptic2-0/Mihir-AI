"""Derive the four-stage fraud thresholds from the ingested visit selfies.

Runs entirely off the local embedding cache written by ingest_visits.py, so
sweeping thresholds costs no Gemini calls and touches no database.

Every pair of images in the sample is scored on cosine similarity, great-circle
distance and time gap, then bucketed into the four stages the runtime check
uses:

    S1 same user,  <= same-area radius   -- already uploaded here?
    S2 same user,  >  same-area radius   -- reused at another location?
    S3 other user, <= cross-user radius  -- shared between users?
    S4 any pair, any distance            -- near-duplicate anywhere in the corpus?

Usage:
    python scripts/analyze_thresholds.py
    python scripts/analyze_thresholds.py --same-area 100 --cross-radius 500
"""
import argparse
import csv
import json
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts"

EARTH_RADIUS_M = 6371008.8

# dataviz reference palette, light mode, in slot order.
BLUE, ORANGE, AQUA, YELLOW = "#2a78d6", "#eb6834", "#1baf7a", "#eda100"
RED, GRID, INK, INK_2, SURFACE = "#e34948", "#e3e2df", "#0b0b0b", "#52514e", "#fcfcfb"

STAGES = ("S1 same user, same area", "S2 same user, elsewhere",
          "S3 other users, nearby", "S4 anywhere in corpus")
STAGE_COLORS = (BLUE, ORANGE, AQUA, YELLOW)


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--artifacts", type=Path, default=ARTIFACTS)
    p.add_argument("--same-area", type=float, default=100.0, help="Stage 1 radius, metres")
    p.add_argument("--cross-radius", type=float, default=500.0, help="Stage 3 radius, metres")
    p.add_argument("--dupe", type=float, default=0.95, help="Already-uploaded threshold")
    p.add_argument("--high", type=float, default=0.90, help="Suspicious-reuse threshold")
    return p.parse_args()


# --- data loading -----------------------------------------------------------


def load(artifacts: Path):
    with open(artifacts / "manifest.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    cached = np.load(artifacts / "embeddings_cache.npz", allow_pickle=False)
    by_sha = {sha: i for i, sha in enumerate(cached["shas"].tolist())}
    vectors = cached["vectors"]

    keep = [r for r in rows if r["content_sha256"] in by_sha and r["latitude"] and r["longitude"]]
    dropped = len(rows) - len(keep)

    X = np.asarray([vectors[by_sha[r["content_sha256"]]] for r in keep], dtype=np.float32)
    # Cosine similarity is a dot product once the rows are unit length, which
    # is exactly what the vector store's search reports back.
    X /= np.linalg.norm(X, axis=1, keepdims=True).clip(min=1e-12)

    lat = np.asarray([float(r["latitude"]) for r in keep], dtype=np.float64)
    lon = np.asarray([float(r["longitude"]) for r in keep], dtype=np.float64)
    users = np.asarray([r["post_user"] for r in keep])
    dealers = np.asarray([r["dealer_id"] for r in keep])
    times = np.asarray([_epoch(r["entry_timestamp"]) for r in keep], dtype=np.float64)
    return keep, X, lat, lon, users, dealers, times, dropped


def _epoch(stamp: str) -> float:
    try:
        return datetime.strptime(stamp.strip(), "%Y-%m-%d %H:%M:%S").timestamp()
    except (ValueError, AttributeError):
        return np.nan


def haversine_matrix(lat_deg, lon_deg):
    """Full pairwise great-circle distance in metres."""
    lat, lon = np.radians(lat_deg), np.radians(lon_deg)
    dlat = lat[:, None] - lat[None, :]
    dlon = lon[:, None] - lon[None, :]
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat)[:, None] * np.cos(lat)[None, :] * np.sin(dlon / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


# --- reporting --------------------------------------------------------------


def describe(values, label):
    if values.size == 0:
        return {"label": label, "count": 0}
    qs = np.percentile(values, [1, 5, 25, 50, 75, 95, 99, 99.9])
    return {
        "label": label, "count": int(values.size), "mean": float(values.mean()),
        "p1": float(qs[0]), "p5": float(qs[1]), "p25": float(qs[2]), "median": float(qs[3]),
        "p75": float(qs[4]), "p95": float(qs[5]), "p99": float(qs[6]), "p999": float(qs[7]),
        "min": float(values.min()), "max": float(values.max()),
    }


def print_table(stats):
    header = (f"{'stage':<28}{'pairs':>14}{'p1':>8}{'p25':>8}{'med':>8}"
              f"{'p75':>8}{'p95':>8}{'p99':>8}{'p99.9':>8}{'max':>8}")
    print(header)
    print("-" * len(header))
    for s in stats:
        if not s["count"]:
            print(f"{s['label']:<28}{0:>14}")
            continue
        print(f"{s['label']:<28}{s['count']:>14,}{s['p1']:>8.3f}{s['p25']:>8.3f}{s['median']:>8.3f}"
              f"{s['p75']:>8.3f}{s['p95']:>8.3f}{s['p99']:>8.3f}{s['p999']:>8.3f}{s['max']:>8.3f}")


def sweep(values, thresholds):
    return {f"{t:.2f}": int((values >= t).sum()) for t in thresholds}


# --- charts -----------------------------------------------------------------


def style_axes(ax):
    ax.set_facecolor(SURFACE)
    ax.grid(True, color=GRID, linewidth=0.8, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.xaxis.label.set_color(INK_2)
    ax.yaxis.label.set_color(INK_2)
    ax.title.set_color(INK)


def legend(ax, **kwargs):
    handle = ax.legend(frameon=False, fontsize=9, **kwargs)
    for text in handle.get_texts():
        text.set_color(INK_2)
    return handle


def chart_stage_distributions(stage_values, out_path, dupe, high):
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(9.5, 5), dpi=160)
    bins = np.linspace(0.0, 1.0, 121)
    for label, color, values in zip(STAGES, STAGE_COLORS, stage_values):
        if values.size:
            ax.hist(values, bins=bins, density=True, histtype="step",
                    linewidth=2, color=color, label=label, zorder=3)

    top = ax.get_ylim()[1]
    for x, text in ((high, f"reuse {high:.2f}"), (dupe, f"duplicate {dupe:.2f}")):
        ax.axvline(x, color=RED, linewidth=1.5, linestyle="--", zorder=4)
        ax.text(x, top * 0.97, f" {text}", color=RED, fontsize=8, va="top")

    ax.set_xlabel("cosine similarity")
    ax.set_ylabel("density")
    ax.set_title("Similarity by stage — where each check's pairs actually land",
                 fontsize=13, pad=12, loc="left")
    ax.set_xlim(0.0, 1.0)
    style_axes(ax)
    legend(ax, loc="upper left")
    fig.tight_layout()
    fig.savefig(out_path, facecolor=SURFACE)
    plt.close(fig)


def chart_alert_volume(stage_values, n_images, out_path, dupe, high):
    """Alerts raised per 1,000 submissions at each cut-off -- the review-cost curve."""
    import matplotlib.pyplot as plt

    thresholds = np.linspace(0.50, 1.0, 251)
    fig, ax = plt.subplots(figsize=(9.5, 5), dpi=160)
    for label, color, values in zip(STAGES, STAGE_COLORS, stage_values):
        if not values.size:
            continue
        per_1k = np.asarray([(values >= t).sum() for t in thresholds], dtype=float) / max(n_images, 1) * 1000.0
        ax.plot(thresholds, per_1k, color=color, linewidth=2, label=label, zorder=3)

    for x in (high, dupe):
        ax.axvline(x, color=RED, linewidth=1.5, linestyle="--", zorder=4)
        ax.text(x, ax.get_ylim()[1], f" {x:.2f}", color=RED, fontsize=8, va="top")

    ax.set_yscale("symlog", linthresh=0.1)
    ax.set_xlabel("similarity threshold")
    ax.set_ylabel("flagged pairs per 1,000 images")
    ax.set_title("Review load at each threshold", fontsize=13, pad=12, loc="left")
    ax.set_xlim(0.5, 1.0)
    style_axes(ax)
    legend(ax, loc="lower left")
    fig.tight_layout()
    fig.savefig(out_path, facecolor=SURFACE)
    plt.close(fig)


def chart_similarity_vs_distance(dist, sim, out_path, same_area, cross_radius):
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap, LogNorm

    # One hue, light to dark: the cell counts are a magnitude, not an identity.
    ramp = LinearSegmentedColormap.from_list(
        "seq_blue", ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
    )
    finite = np.isfinite(dist) & (dist > 0)
    fig, ax = plt.subplots(figsize=(9.5, 5), dpi=160)
    hb = ax.hexbin(dist[finite], sim[finite], gridsize=60, xscale="log",
                   cmap=ramp, norm=LogNorm(), mincnt=1, zorder=2)
    for radius, label in ((same_area, f"{same_area:.0f} m"), (cross_radius, f"{cross_radius:.0f} m")):
        ax.axvline(radius, color=RED, linewidth=1.5, linestyle="--", zorder=4)
        ax.text(radius, 0.03, f" {label}", color=RED, fontsize=9)

    ax.set_xlabel("distance between the two visits (m, log scale)")
    ax.set_ylabel("cosine similarity")
    ax.set_title("Similarity against distance, same-user pairs", fontsize=13, pad=12, loc="left")
    style_axes(ax)
    bar = fig.colorbar(hb, ax=ax)
    bar.set_label("pairs per cell", color=INK_2, fontsize=9)
    bar.ax.tick_params(colors=INK_2, labelsize=8, length=0)
    bar.outline.set_visible(False)
    fig.tight_layout()
    fig.savefig(out_path, facecolor=SURFACE)
    plt.close(fig)


def chart_per_user(user_ids, medians, p99s, out_path):
    """A user whose own visits look unusually alike is the one worth auditing."""
    import matplotlib.pyplot as plt

    order = np.argsort(medians)
    y = np.arange(len(order))
    fig, ax = plt.subplots(figsize=(9, max(4, 0.34 * len(order) + 1.6)), dpi=160)
    ax.hlines(y, medians[order], p99s[order], color=GRID, linewidth=3, zorder=2)
    ax.scatter(medians[order], y, s=44, color=BLUE, zorder=3, label="median")
    ax.scatter(p99s[order], y, s=44, color=ORANGE, zorder=3, label="99th percentile")
    ax.set_yticks(y)
    ax.set_yticklabels(user_ids[order], fontsize=8)
    ax.set_xlabel("cosine similarity, stage 1 pairs")
    ax.set_ylabel("post_user")
    ax.set_title("Per-user similarity of visits made at the same spot", fontsize=13, pad=12, loc="left")
    style_axes(ax)
    legend(ax, loc="lower left")
    fig.tight_layout()
    fig.savefig(out_path, facecolor=SURFACE)
    plt.close(fig)


# --- main -------------------------------------------------------------------


def main():
    args = parse_args()
    rows, X, lat, lon, users, dealers, times, dropped = load(args.artifacts)
    n = len(rows)
    n_users = len(set(users.tolist()))
    print(f"images analysed: {n:,}  (dropped for missing vector or GPS: {dropped})")
    print(f"users: {n_users}\n")

    sim_matrix = X @ X.T
    dist_matrix = haversine_matrix(lat, lon)
    i, j = np.triu_indices(n, k=1)

    sim = sim_matrix[i, j].astype(np.float64)
    dist = dist_matrix[i, j]
    del sim_matrix, dist_matrix

    same_user = users[i] == users[j]
    same_dealer = dealers[i] == dealers[j]
    dt_hours = np.abs(times[i] - times[j]) / 3600.0

    s1 = same_user & (dist <= args.same_area)
    s2 = same_user & (dist > args.same_area)
    s3 = ~same_user & (dist <= args.cross_radius)
    s4 = np.ones_like(s1)

    stage_masks = (s1, s2, s3, s4)
    stage_values = [sim[m] for m in stage_masks]

    print_table([describe(v, label) for label, v in zip(STAGES, stage_values)])

    # --- per-stage sweeps ---------------------------------------------------
    grid = (0.80, 0.85, 0.88, 0.90, 0.92, 0.95, 0.97, 0.99)
    print(f"\npairs at or above each threshold (and per 1,000 of the {n:,} images):")
    print(f"{'stage':<28}" + "".join(f"{t:>13.2f}" for t in grid))
    print("-" * (28 + 13 * len(grid)))
    for label, values in zip(STAGES, stage_values):
        cells = "".join(f"{int((values >= t).sum()):>13,}" for t in grid)
        print(f"{label:<28}{cells}")
    for label, values in zip(STAGES, stage_values):
        cells = "".join(f"{(values >= t).sum() / max(n, 1) * 1000:>13.2f}" for t in grid)
        print(f"{label + ' /1k':<28}{cells}")

    # --- stage 1 mismatch floor --------------------------------------------
    # "Same place, unrecognisable picture" only means something relative to how
    # unlike two *unrelated* visits normally look, so the floor is read off the
    # far-apart same-user distribution rather than guessed.
    s2_values = stage_values[1]
    floor = float(np.percentile(s2_values, 1)) if s2_values.size else 0.0
    s1_values = stage_values[0]
    below = int((s1_values <= floor).sum())
    print(f"\nstage 1 mismatch floor (p1 of stage 2) = {floor:.3f}")
    print(f"  stage 1 pairs at or below it: {below:,} "
          f"({below / max(s1_values.size, 1) * 100:.2f}% of stage 1 pairs)")

    # --- concrete alert sets ------------------------------------------------
    alerts = {
        "duplicate_same_area": s1 & (sim >= args.dupe),
        "reused_same_area": s1 & (sim >= args.high) & (sim < args.dupe),
        "scene_mismatch": s1 & (sim <= floor),
        "reused_elsewhere": s2 & (sim >= args.high),
        "shared_across_users": s3 & (sim >= args.high),
        "global_near_duplicate": s4 & (sim >= args.dupe),
    }
    print("\nfindings on this sample:")
    for name, mask in alerts.items():
        count = int(mask.sum())
        print(f"  {name:<24}{count:>10,} pairs   {count / max(n, 1) * 1000:>8.2f} per 1k images")

    dump_pairs(args.artifacts / "alerts.csv", rows, i, j, sim, dist, dt_hours, alerts)

    # --- per-user -----------------------------------------------------------
    user_ids, medians, p99s = [], [], []
    for user in sorted(set(users.tolist())):
        values = sim[s1 & (users[i] == user)]
        if values.size < 10:
            continue
        user_ids.append(user)
        medians.append(float(np.median(values)))
        p99s.append(float(np.percentile(values, 99)))

    # --- charts -------------------------------------------------------------
    args.artifacts.mkdir(parents=True, exist_ok=True)
    chart_stage_distributions(stage_values, args.artifacts / "chart_stage_distributions.png", args.dupe, args.high)
    chart_alert_volume(stage_values, n, args.artifacts / "chart_alert_volume.png", args.dupe, args.high)
    chart_similarity_vs_distance(dist[same_user], sim[same_user],
                                 args.artifacts / "chart_similarity_vs_distance.png",
                                 args.same_area, args.cross_radius)
    if user_ids:
        chart_per_user(np.asarray(user_ids), np.asarray(medians), np.asarray(p99s),
                       args.artifacts / "chart_per_user.png")

    thresholds = np.round(np.arange(0.50, 1.001, 0.01), 2)
    summary = {
        "images": n,
        "users": n_users,
        "same_area_radius_m": args.same_area,
        "cross_user_radius_m": args.cross_radius,
        "duplicate_threshold": args.dupe,
        "high_threshold": args.high,
        "mismatch_floor": floor,
        "stages": [describe(v, label) for label, v in zip(STAGES, stage_values)],
        "findings": {name: int(mask.sum()) for name, mask in alerts.items()},
        "sweeps": {label: sweep(values, thresholds) for label, values in zip(STAGES, stage_values)},
    }
    (args.artifacts / "threshold_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\ncharts + threshold_summary.json written to {args.artifacts}")


def dump_pairs(path, rows, i, j, sim, dist, dt_hours, alerts):
    """One row per flagged pair, worst first, so the cut-offs can be eyeballed."""
    labelled = {}
    for name, mask in alerts.items():
        for k in np.flatnonzero(mask):
            labelled.setdefault(int(k), []).append(name)

    order = sorted(labelled, key=lambda k: -sim[k])
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["findings", "similarity", "distance_m", "hours_apart",
                         "user_a", "user_b", "dealer_a", "dealer_b",
                         "image_a", "image_b", "timestamp_a", "timestamp_b"])
        for k in order:
            a, b = rows[i[k]], rows[j[k]]
            writer.writerow(["|".join(labelled[k]), f"{sim[k]:.4f}", f"{dist[k]:.1f}", f"{dt_hours[k]:.2f}",
                             a["post_user"], b["post_user"], a["dealer_id"], b["dealer_id"],
                             a["image_id"], b["image_id"], a["entry_timestamp"], b["entry_timestamp"]])
    print(f"\nflagged pairs written: {path} ({len(order):,} rows)")


if __name__ == "__main__":
    main()

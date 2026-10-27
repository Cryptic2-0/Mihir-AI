// The dealer's photos Gemini's building check was shown, as the verdict stores
// them: `judgement.dealer_compared`, newest first, each "YYYY-MM-DD link"
// (app/core/judgement.py, `_dealer_match`). "?" stands for an undated photo.

/** [{ day, url }], dropping anything that is not a date and a link. */
export function comparedPhotos(items) {
  return (items || [])
    .map((item) => {
      const text = String(item ?? "").trim();
      const space = text.indexOf(" ");
      if (space < 0) return null;
      const day = text.slice(0, space);
      const url = text.slice(space + 1).trim();
      return url ? { day: day === "?" ? "" : day, url } : null;
    })
    .filter(Boolean);
}

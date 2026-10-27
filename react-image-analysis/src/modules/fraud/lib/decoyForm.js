// What the Decoy screen's visit fields send with an upload, kept out of the page so
// it can be tested. See app/api/v1/endpoints/decoy.py: a value sent here is typed,
// and typed beats both the link's own visit row and the home site.

/** The place comes from the link's visit row, or the home site when forced. */
export const WHERE_LOOKUP = "";
/** The coordinates are typed into the form. */
export const WHERE_TYPED = "typed";

/** The select value for one saved place. */
export function siteValue(site) {
  return `site:${site.site_id}`;
}

export function siteLabel(site) {
  return `${site.name} · ${site.latitude}, ${site.longitude}`;
}

function filled(value) {
  return String(value ?? "").trim();
}

/**
 * The upload's visit fields: only the ones answered. A blank box is a field nobody
 * filled in, and sending it would blank what the lookup or the home site supplies.
 */
export function decoyVisitFields({
  where = WHERE_LOOKUP,
  sites = [],
  latitude = "",
  longitude = "",
  dealerId = "",
  postUser = "",
  visitDate = "",
  location = "",
}) {
  const fields = {};
  if (where === WHERE_TYPED) {
    if (filled(latitude) && filled(longitude)) {
      fields.latitude = filled(latitude);
      fields.longitude = filled(longitude);
    }
  } else if (where.startsWith("site:")) {
    const site = sites.find((one) => siteValue(one) === where);
    if (site) {
      fields.latitude = site.latitude;
      fields.longitude = site.longitude;
    }
  }
  for (const [key, value] of [
    ["dealer_id", dealerId],
    ["post_user", postUser],
    ["visit_date", visitDate],
    ["location", location],
  ]) {
    if (filled(value)) fields[key] = filled(value);
  }
  return fields;
}

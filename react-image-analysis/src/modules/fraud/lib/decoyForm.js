// What the Decoy screen sends with an upload: the chosen decoy employee and decoy
// IHB as the visit's own fields. See app/core/decoy_presets.py and
// app/api/v1/endpoints/decoy.py -- a value sent here is typed, and typed beats both
// the link's visit row and the home site.

/** No employee or IHB chosen: the link's visit row, or the home site when forced. */
export const NONE = "";

function filled(value) {
  return String(value ?? "").trim();
}

export function ihbLabel(ihb) {
  const where = filled(ihb.location) || `${ihb.latitude}, ${ihb.longitude}`;
  return [ihb.dealer_id, filled(ihb.name), where].filter(Boolean).join(" · ");
}

export function employeeLabel(employee) {
  return [employee.post_user, filled(employee.name)].filter(Boolean).join(" · ");
}

/** The upload's visit fields, from the choices: only what was chosen or typed. */
export function decoyVisitFields({
  ihbId = NONE,
  employeeId = NONE,
  ihbs = [],
  employees = [],
  visitDate = "",
}) {
  const fields = {};
  const ihb = ihbs.find((one) => String(one.id) === String(ihbId));
  if (ihb) {
    fields.dealer_id = ihb.dealer_id;
    fields.latitude = ihb.latitude;
    fields.longitude = ihb.longitude;
    // A blank address is not an answer; sending it would blank the lookup's.
    if (filled(ihb.location)) fields.location = filled(ihb.location);
  }
  const employee = employees.find((one) => String(one.id) === String(employeeId));
  if (employee) fields.post_user = employee.post_user;
  if (filled(visitDate)) fields.visit_date = filled(visitDate);
  return fields;
}

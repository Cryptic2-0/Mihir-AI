// What the Decoy screen sends with an upload: the chosen employee and IHB as the
// visit's own fields -- one of the ten decoy ones, or a real one from the visit
// index. See app/core/decoy_presets.py and app/api/v1/endpoints/decoy.py -- a value
// sent here is typed, and typed beats both the link's visit row and the home site.

/** No employee or IHB chosen: the link's visit row, or the home site when forced. */
export const NONE = "";

/** A real one, searched for rather than picked from the ten. */
export const REAL = "real";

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

function visitsWord(n) {
  return `${n} visit${n === 1 ? "" : "s"}`;
}

/** A real IHB in the search list: what tells it apart, and how busy it is. */
export function realIhbLabel(ihb) {
  return `${ihbLabel(ihb)} · ${visitsWord(ihb.visits ?? 0)}`;
}

export function realEmployeeLabel(employee) {
  return `${employeeLabel(employee)} · ${visitsWord(employee.visits ?? 0)}`;
}

/** Why the form cannot upload yet: "Real" chosen and nobody searched out. */
export function missingRealChoice({ ihbId = NONE, employeeId = NONE, realIhb = null, realEmployee = null }) {
  if (employeeId === REAL && !realEmployee) return "Search for the real employee, or choose another.";
  if (ihbId === REAL && !realIhb) return "Search for the real IHB, or choose another.";
  return "";
}

/** The upload's visit fields, from the choices: only what was chosen or typed. */
export function decoyVisitFields({
  ihbId = NONE,
  employeeId = NONE,
  ihbs = [],
  employees = [],
  visitDate = "",
  realIhb = null,
  realEmployee = null,
}) {
  const fields = {};
  const ihb =
    ihbId === REAL ? realIhb : ihbs.find((one) => String(one.id) === String(ihbId));
  if (ihb) {
    fields.dealer_id = ihb.dealer_id;
    fields.latitude = ihb.latitude;
    fields.longitude = ihb.longitude;
    // A blank address is not an answer; sending it would blank the lookup's.
    if (filled(ihb.location)) fields.location = filled(ihb.location);
  }
  const employee =
    employeeId === REAL ? realEmployee : employees.find((one) => String(one.id) === String(employeeId));
  if (employee) fields.post_user = employee.post_user;
  if (filled(visitDate)) fields.visit_date = filled(visitDate);
  return fields;
}

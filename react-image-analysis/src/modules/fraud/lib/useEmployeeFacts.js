/**
 * The two reads an employee's page makes beside their visits: who they are in the CRM,
 * and what head office has ruled on their photographs.
 *
 * Both are optional. A page that cannot name the manager, or cannot read the rulings,
 * still has the visits and says what is missing -- so neither failure is allowed to
 * reach the page as an error that blanks it. `status` says which of loading / none / ok /
 * error the findings are in, because "none" (head office ruled nothing; the route answers
 * 404) and "error" (we could not ask) must never be drawn alike: the first is good news
 * about a person and the second is no news at all.
 *
 * Each answer carries the id it was read for, so a read still in flight for the last
 * employee is never drawn under the next one when somebody switches between them.
 */
import { useEffect, useState } from "react";

import { getEmployeeProfile, getFraudEmployee } from "../api.js";

const WAITING = { status: "loading", detail: null, error: "" };

export function useEmployeeFacts(baseUrl, live, empId, revision) {
  const id = empId === null || empId === undefined || empId === "" ? "" : String(empId);
  const [profile, setProfile] = useState({ id: "", data: null, failed: false });
  const [findings, setFindings] = useState({ id: "", ...WAITING });

  useEffect(() => {
    if (!live || !id) return undefined;
    const controller = new AbortController();
    getEmployeeProfile(baseUrl, id, controller.signal)
      .then((data) => setProfile({ id, data, failed: false }))
      .catch((exc) => {
        if (exc.name !== "AbortError") setProfile({ id, data: null, failed: true });
      });
    getFraudEmployee(baseUrl, id, controller.signal)
      .then((detail) => setFindings({ id, status: "ok", detail, error: "" }))
      .catch((exc) => {
        if (exc.name === "AbortError") return;
        if (exc.status === 404) setFindings({ id, status: "none", detail: null, error: "" });
        else setFindings({ id, status: "error", detail: null, error: exc.message });
      });
    return () => controller.abort();
  }, [baseUrl, live, id, revision]);

  const here = profile.id === id;
  return {
    profile: here ? profile.data : null,
    // `unknown` is the CRM not answering; `failed` is our own API not answering.
    profileState: !id ? "idle"
      : !here ? "loading"
        : profile.failed ? "failed"
          : profile.data?.known === false ? "unknown" : "ok",
    findings: findings.id === id ? findings : WAITING,
  };
}

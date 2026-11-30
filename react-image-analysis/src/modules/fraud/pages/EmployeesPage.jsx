/**
 * Employees: who is behind what the checks found, one answer at a time, chosen
 * with three buttons (Soumya, 2026-11-30: switched, not stacked).
 *
 * - Detected fraud: the employees whose uploads raised a reason at the fraud
 *   check (Flagged pairs, `flagged=true`), how many times each.
 * - Turned away: the employees whose photos the front door refused
 *   (Turned away, `verdict=reupload`).
 * - Confirmed fraud: head office's upheld rulings, per employee (`FraudEmployees`).
 *
 * The first two were an "Employees" view on the Detection screens. Over
 * everything, not the Detection screens' filters: narrowing is what those screens
 * are for. The section on show is in the address (`?show=`), so Back, a reload
 * and a shared link keep it.
 */
import { useSearchParams } from "react-router-dom";

import EmployeeCounts from "../components/EmployeeCounts.jsx";
import FraudEmployees from "../components/FraudEmployees.jsx";
import { ReportPage } from "../components/ReportFrame.jsx";
import { Section, Segmented } from "../components/ui.jsx";
import { getIntakeEmployees, getVerdictEmployees } from "../api.js";

export const EMPLOYEE_VIEWS = [
  { value: "detected", label: "Detected fraud" },
  { value: "turned_away", label: "Turned away" },
  { value: "confirmed", label: "Confirmed fraud" },
];

const DETECTED = { flagged: true };
const TURNED_AWAY = { verdict: "reupload" };

export default function EmployeesPage({ baseUrl, live, revision }) {
  const [params, setParams] = useSearchParams();
  const asked = params.get("show");
  const show = EMPLOYEE_VIEWS.some((one) => one.value === asked) ? asked : EMPLOYEE_VIEWS[0].value;
  const choose = (next) => setParams(next === EMPLOYEE_VIEWS[0].value ? {} : { show: next });

  return (
    <ReportPage>
      <Segmented options={EMPLOYEE_VIEWS} value={show} onChange={choose} className="self-start" />
      {show === "detected" && (
        <Section
          title="Detected fraud"
          subtitle="Employees whose photographs the fraud check flagged against another photograph."
          bodyless
        >
          <EmployeeCounts
            baseUrl={baseUrl}
            fetch={getVerdictEmployees}
            params={DETECTED}
            kind="verdict"
            tag="detected-fraud-employees"
          />
        </Section>
      )}
      {show === "turned_away" && (
        <Section
          title="Turned away"
          subtitle="Employees whose photographs were refused at intake and had to be taken again."
          bodyless
        >
          <EmployeeCounts
            baseUrl={baseUrl}
            fetch={getIntakeEmployees}
            params={TURNED_AWAY}
            kind="intake"
            tag="turned-away-employees"
          />
        </Section>
      )}
      {show === "confirmed" && (
        <FraudEmployees baseUrl={baseUrl} live={live} revision={revision} title="Confirmed fraud" />
      )}
    </ReportPage>
  );
}

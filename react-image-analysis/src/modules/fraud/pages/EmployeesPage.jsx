/**
 * Employees: who is behind what the checks found, in three sections.
 *
 * - Detected fraud: the employees whose uploads raised a reason at the fraud
 *   check (Flagged pairs, `flagged=true`), how many times each.
 * - Turned away: the employees whose photos the front door refused
 *   (Turned away, `verdict=reupload`).
 * - Confirmed fraud: head office's upheld rulings, per employee (`FraudEmployees`).
 *
 * The first two were an "Employees" view on the Detection screens; they moved here
 * (Soumya, 2026-11-30) so the three answers sit together. Over everything, not
 * the Detection screens' filters: narrowing is what those screens are for.
 */
import EmployeeCounts from "../components/EmployeeCounts.jsx";
import FraudEmployees from "../components/FraudEmployees.jsx";
import { ReportPage } from "../components/ReportFrame.jsx";
import { Section } from "../components/ui.jsx";
import { getIntakeEmployees, getVerdictEmployees } from "../api.js";

const DETECTED = { flagged: true };
const TURNED_AWAY = { verdict: "reupload" };

export default function EmployeesPage({ baseUrl, live, revision }) {
  return (
    <ReportPage>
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
      <FraudEmployees baseUrl={baseUrl} live={live} revision={revision} title="Confirmed fraud" />
    </ReportPage>
  );
}

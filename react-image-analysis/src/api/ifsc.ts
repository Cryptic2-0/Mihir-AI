// Razorpay's free, public IFSC directory — resolves a bank IFSC to its bank + branch.
// Called directly from the browser (CORS-enabled, no key); only the IFSC code is sent,
// never any user data. Used to autofill bank_name / branch_name on a dealer bank account.
// https://ifsc.razorpay.com/<IFSC>
export interface IfscDetails {
  BANK: string;
  BRANCH: string;
  IFSC: string;
  ADDRESS?: string;
  CITY?: string;
  STATE?: string;
}

const IFSC_RE = /^[A-Z]{4}0[A-Z0-9]{6}$/;

export function isValidIfsc(ifsc: string): boolean {
  return IFSC_RE.test((ifsc || '').trim().toUpperCase());
}

export async function lookupIfsc(ifsc: string): Promise<IfscDetails | null> {
  const code = (ifsc || '').trim().toUpperCase();
  if (!IFSC_RE.test(code)) return null;
  try {
    const res = await fetch(`https://ifsc.razorpay.com/${code}`);
    if (!res.ok) return null; // 404 = unknown IFSC
    return (await res.json()) as IfscDetails;
  } catch {
    return null; // network/CORS failure — autofill is best-effort, entry stays manual
  }
}

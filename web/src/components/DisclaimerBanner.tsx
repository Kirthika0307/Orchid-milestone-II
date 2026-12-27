import { DISCLAIMER, NOTICE } from "@/lib/disclaimer";

export function DisclaimerBanner() {
  return (
    <aside className="disclaimer-banner" aria-label="Medical disclaimer">
      <strong>{DISCLAIMER}</strong>
      <span>{NOTICE}</span>
    </aside>
  );
}

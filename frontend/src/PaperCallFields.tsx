import type { PaperCallDraft } from "./paperCall";

/** Call-form fields for entering a call that was taken on the paper run sheet. */
export function PaperCallFields({ draft, onChange }: { draft: PaperCallDraft; onChange: (patch: Partial<PaperCallDraft>) => void }) {
  return <>
    <label className="check-row span-two"><input type="checkbox" checked={draft.enabled} onChange={event => onChange({ enabled: event.target.checked })} /> This call was taken on the paper run sheet during an outage</label>
    {draft.enabled && <>
      <label>Time received (from the sheet)<input type="datetime-local" value={draft.receivedLocal} onChange={event => onChange({ receivedLocal: event.target.value })} required /></label>
      <label>Run-sheet reference<input value={draft.ref} onChange={event => onChange({ ref: event.target.value })} maxLength={40} required placeholder="2026-12-01 A-07" autoComplete="off" /></label>
      <p className="fine-print span-two">Each sheet line can be entered once. Write the job number the app gives you next to it on the sheet.</p>
    </>}
  </>;
}

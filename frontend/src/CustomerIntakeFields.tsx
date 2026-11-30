import type { Contact, Customer } from "./api";

export const NEW_CUSTOMER = "__new__";

export type IntakeDraft = {
  selection: string; customerType: string; name: string; phone: string; email: string; smsConsent: boolean;
};

/** Customer part of the new-call form. Controlled: the parent owns the draft and submits it. */
export function CustomerIntakeFields({ customers, contacts, draft, onChange }: {
  customers: Customer[];
  contacts: Contact[];
  draft: IntakeDraft;
  onChange: (patch: Partial<IntakeDraft>) => void;
}) {
  const selected = draft.selection && draft.selection !== NEW_CUSTOMER
    ? customers.find(item => item.id === draft.selection) ?? null : null;
  return <>
    <label className="span-two">Customer<select value={draft.selection} onChange={event => onChange({ selection: event.target.value })}>
      <option value="">No customer yet</option>
      <option value={NEW_CUSTOMER}>+ New customer</option>
      {customers.map(item => <option key={item.id} value={item.id}>{item.display_name}</option>)}
    </select></label>
    {draft.selection === NEW_CUSTOMER && <>
      <label>Customer type<select value={draft.customerType} onChange={event => onChange({ customerType: event.target.value })}>
        <option value="individual">Individual</option><option value="commercial">Commercial</option>
        <option value="agency">Agency</option><option value="motor_club">Motor club</option>
      </select></label>
      <label>Customer name<input value={draft.name} onChange={event => onChange({ name: event.target.value })} required autoComplete="off" /></label>
      <label>Phone<input type="tel" value={draft.phone} onChange={event => onChange({ phone: event.target.value })} required placeholder="(352) 555-0100" autoComplete="off" /></label>
      <label>Email (optional)<input type="email" value={draft.email} onChange={event => onChange({ email: event.target.value })} autoComplete="off" /></label>
      <label className="check-row span-two"><input type="checkbox" checked={draft.smsConsent} onChange={event => onChange({ smsConsent: event.target.checked })} /> Customer agreed to receive text messages at this number.</label>
      <p className="fine-print span-two">If a customer with this exact name and phone already exists, the call is linked to that record instead of creating a duplicate.</p>
    </>}
    {selected && <p className="muted span-two" data-testid="selected-customer">{selected.display_name} · {selected.customer_type.replaceAll("_", " ")}{contacts.length ? ` · ${contacts.map(contact => contact.value).join(", ")}` : ""}</p>}
  </>;
}

import type { Contact, Customer } from "./api";

/**
 * Digits used to compare phone numbers on the client. Mirrors the backend's NANP rule:
 * a bare 10-digit number is read as +1, so "(352) 555-0100" and "+1 352 555 0100" match.
 * The server still normalizes and validates every number it stores.
 */
export function phoneDigits(value: string): string {
  const raw = value.replace(/\D/g, "");
  return raw.length === 10 ? `1${raw}` : raw;
}

export type CustomerLookup = {
  customers: (search: string) => Promise<Customer[]>;
  contacts: (customerId: string) => Promise<Contact[]>;
};

/**
 * Existing customers in the current company with the same name (case-insensitive) and a
 * phone contact with the same digits. Both lookups go through the company-scoped API,
 * so another company's customers are never searched.
 */
export async function findExistingCustomers(lookup: CustomerLookup, name: string, phone: string): Promise<Customer[]> {
  const wantedName = name.trim().toLowerCase();
  const wantedPhone = phoneDigits(phone);
  if (!wantedName || !wantedPhone) return [];
  const candidates = (await lookup.customers(name.trim()))
    .filter(item => item.display_name.trim().toLowerCase() === wantedName);
  const matches: Customer[] = [];
  for (const candidate of candidates) {
    const contacts = await lookup.contacts(candidate.id);
    if (contacts.some(contact => contact.kind === "phone" && phoneDigits(contact.value) === wantedPhone)) {
      matches.push(candidate);
    }
  }
  return matches;
}

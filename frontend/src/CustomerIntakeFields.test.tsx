import { useState } from "react";
import { describe, expect, it } from "vitest";
import type { Contact, Customer } from "./api";
import { CustomerIntakeFields, NEW_CUSTOMER, type IntakeDraft } from "./CustomerIntakeFields";
import { byLabel, change, click, render } from "./testDom";

const customers: Customer[] = [
  { id: "a", customer_type: "motor_club", display_name: "Roadside Club", created_at: "2026-11-30T00:00:00Z" }
];
const contacts: Contact[] = [
  { id: "c1", customer_id: "a", kind: "phone", value: "+13525550100", label: "Primary", sms_consent: false, created_at: "2026-11-30T00:00:00Z" }
];
const empty: IntakeDraft = { selection: "", customerType: "individual", name: "", phone: "", email: "", smsConsent: false };

let latest: IntakeDraft = empty;
function Harness({ initial = empty }: { initial?: IntakeDraft }) {
  const [draft, setDraft] = useState(initial);
  latest = draft;
  return <form><CustomerIntakeFields customers={customers} contacts={draft.selection === "a" ? contacts : []} draft={draft} onChange={patch => setDraft(current => ({ ...current, ...patch }))} /></form>;
}

describe("CustomerIntakeFields", () => {
  it("starts with no customer and lists the company's customers", () => {
    const view = render(<Harness />);
    const options = [...byLabel<HTMLSelectElement>(view, "Customer").options].map(item => item.textContent);
    expect(options).toEqual(["No customer yet", "+ New customer", "Roadside Club"]);
    expect(view.querySelector("input")).toBeNull();
  });

  it("shows the selected existing customer with its contacts", () => {
    const view = render(<Harness />);
    change(byLabel<HTMLSelectElement>(view, "Customer"), "a");
    expect(latest.selection).toBe("a");
    expect(view.querySelector("[data-testid=selected-customer]")?.textContent).toBe("Roadside Club · motor club · +13525550100");
    expect(view.querySelector("input")).toBeNull();
  });

  it("collects a new customer's details, with name and phone required", () => {
    const view = render(<Harness />);
    change(byLabel<HTMLSelectElement>(view, "Customer"), NEW_CUSTOMER);
    expect(byLabel<HTMLInputElement>(view, "Customer name").required).toBe(true);
    expect(byLabel<HTMLInputElement>(view, "Phone").required).toBe(true);
    expect(byLabel<HTMLInputElement>(view, "Email").required).toBe(false);
    change(byLabel<HTMLSelectElement>(view, "Customer type"), "commercial");
    change(byLabel<HTMLInputElement>(view, "Customer name"), "Acme Fleet");
    change(byLabel<HTMLInputElement>(view, "Phone"), "(352) 555-0100");
    change(byLabel<HTMLInputElement>(view, "Email"), "ops@acme.example");
    click(view.querySelector("input[type=checkbox]")!);
    expect(latest).toEqual({
      selection: NEW_CUSTOMER, customerType: "commercial", name: "Acme Fleet",
      phone: "(352) 555-0100", email: "ops@acme.example", smsConsent: true
    });
    expect(view.querySelector("[data-testid=selected-customer]")).toBeNull();
  });

  it("hides the new-customer fields when switching back to no customer", () => {
    const view = render(<Harness initial={{ ...empty, selection: NEW_CUSTOMER, name: "Draft" }} />);
    expect(byLabel<HTMLInputElement>(view, "Customer name").value).toBe("Draft");
    change(byLabel<HTMLSelectElement>(view, "Customer"), "");
    expect(view.querySelector("input")).toBeNull();
  });
});

import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, inviteTokenFromHash, type Invite, type InvitePreview, type Member } from "./api";
import { AcceptInvite, inviteLink, Team, type TeamApi } from "./Team";
import { byLabel, change, click, render, settle } from "./testDom";

afterEach(() => vi.restoreAllMocks());

const TOKEN = "a".repeat(43);
const member = (id: string, name: string, extra: Partial<Member> = {}): Member => ({
  membership_id: id, user_id: `u-${id}`, display_name: name, email: `${id}@example.test`, status: "active", roles: ["owner"], driver_id: null, ...extra
});
const pending: Invite = { id: "i1", email: "old@example.test", display_name: "Old Invite", role: "driver", created_at: "2026-12-08T00:00:00Z", expires_at: "2026-12-11T00:00:00Z" };
const ROLES = [
  { key: "billing", name: "Billing", description: "Invoices" },
  { key: "dispatcher", name: "Dispatcher", description: null },
  { key: "driver", name: "Driver", description: "Works assigned jobs" }
];
const button = (view: HTMLElement, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;

function setup(overrides: Partial<TeamApi> = {}) {
  const team: TeamApi = {
    members: vi.fn(async () => [member("m1", "Owner One")]),
    invites: vi.fn(async () => [pending]),
    createInvite: vi.fn(async body => ({ ...pending, id: "i2", email: body.email, display_name: body.display_name, role: body.role, token: TOKEN })),
    revokeInvite: vi.fn(async () => undefined),
    roles: vi.fn(async () => ROLES),
    changeRole: vi.fn(async () => ({ changed: true })),
    setStatus: vi.fn(async () => ({ changed: true })),
    ...overrides
  };
  return { team, view: render(<Team team={team} origin="https://app.example" selfUserId="u-m1" />) };
}

describe("invite links", () => {
  it("keeps the token in the fragment and parses only well-formed tokens", () => {
    expect(inviteLink("https://app.example", TOKEN)).toBe(`https://app.example/#invite=${TOKEN}`);
    expect(inviteTokenFromHash(`#invite=${TOKEN}`)).toBe(TOKEN);
    for (const bad of ["", "#invite=", "#invite=short", `#invite=${TOKEN}&x=1`, `#other=${TOKEN}`]) expect(inviteTokenFromHash(bad)).toBeNull();
  });
});

describe("Team", () => {
  it("lists members and pending invites", async () => {
    const { view } = setup();
    await settle();
    expect(view.textContent).toContain("Owner One");
    expect(view.textContent).toContain("old@example.test");
  });

  it("creates an invite and shows the link once", async () => {
    const { view, team } = setup();
    await settle();
    change(byLabel<HTMLInputElement>(view, "Name"), " Dana Driver ");
    change(byLabel<HTMLInputElement>(view, "Email"), "dana@example.test");
    change(byLabel<HTMLSelectElement>(view, "Role"), "dispatcher");
    click(view.querySelector("form[aria-label='Invite someone'] button.primary")!);
    await settle();
    expect(team.createInvite).toHaveBeenCalledWith({ email: "dana@example.test", display_name: "Dana Driver", role: "dispatcher", ttl_hours: 72 });
    expect(view.querySelector<HTMLInputElement>("input[aria-label='Invite link']")!.value).toBe(`https://app.example/#invite=${TOKEN}`);
    expect(view.textContent).toContain("shown only now");
  });

  it("reports a role the server won't let you grant", async () => {
    const { view } = setup({ createInvite: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    await settle();
    change(byLabel<HTMLInputElement>(view, "Name"), "X");
    change(byLabel<HTMLInputElement>(view, "Email"), "x@example.test");
    click(view.querySelector("form[aria-label='Invite someone'] button.primary")!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("can't invite");
    expect(view.querySelector("input[aria-label='Invite link']")).toBeNull();
  });

  it("revokes a pending invite", async () => {
    const { view, team } = setup();
    await settle();
    click(button(view, "Revoke"));
    await settle();
    expect(team.revokeInvite).toHaveBeenCalledWith("i1");
    expect(view.textContent).not.toContain("old@example.test");
  });

  it("hides inviting when the invite list isn't permitted", async () => {
    const { view } = setup({ invites: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    await settle();
    expect(view.querySelector("form[aria-label='Invite someone']")).toBeNull();
    expect(view.textContent).toContain("Owner One");
  });
});

describe("AcceptInvite", () => {
  const info = (extra: Partial<InvitePreview> = {}): InvitePreview => ({
    company_name: "Demo Towing", email: "dana@example.test", display_name: "Dana", role: "driver", expires_at: "2026-12-11T00:00:00Z", existing_account: false, ...extra
  });

  it("creates a new account with matching passwords and returns to sign in", async () => {
    const accept = vi.fn(async () => ({ email: "dana@example.test" }));
    const done = vi.fn();
    const view = render(<AcceptInvite token={TOKEN} preAuth={async () => "pre"} preview={vi.fn(async () => info())} accept={accept} done={done} />);
    await settle(); await settle();
    expect(view.textContent).toContain("Join Demo Towing");
    change(byLabel<HTMLInputElement>(view, "Choose a password"), "long enough password");
    change(byLabel<HTMLInputElement>(view, "Repeat"), "different password!!");
    click(view.querySelector("button.primary")!);
    expect(accept).not.toHaveBeenCalled();
    change(byLabel<HTMLInputElement>(view, "Repeat"), "long enough password");
    click(view.querySelector("button.primary")!);
    await settle();
    expect(accept).toHaveBeenCalledWith(TOKEN, "long enough password", "Dana", "pre");
    expect(done).toHaveBeenCalledWith("dana@example.test");
  });

  it("asks an existing account for its current password and sends no name", async () => {
    const accept = vi.fn(async () => ({ email: "dana@example.test" }));
    const view = render(<AcceptInvite token={TOKEN} preAuth={async () => "pre"} preview={vi.fn(async () => info({ existing_account: true }))} accept={accept} done={vi.fn()} />);
    await settle(); await settle();
    change(byLabel<HTMLInputElement>(view, "Your current password"), "x");
    click(view.querySelector("button.primary")!);
    await settle();
    expect(accept).toHaveBeenCalledWith(TOKEN, "x", null, "pre");
  });

  it("shows the server's message for a used or expired link", async () => {
    const view = render(<AcceptInvite token={TOKEN} preAuth={async () => "pre"} preview={vi.fn(async () => { throw new ApiError("This invite link isn't valid any more.", 410, "invite_unavailable"); })} accept={vi.fn()} done={vi.fn()} />);
    await settle(); await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("isn't valid any more");
  });
});

describe("managing members", () => {
  const twoMembers = () => [member("m1", "Owner One"), member("m2", "Dana Driver", { roles: ["driver"], driver_id: "d2" })];

  it("never offers to manage yourself", async () => {
    const { view } = setup({ members: vi.fn(async () => twoMembers()) });
    await settle();
    const rows = [...view.querySelectorAll("tbody tr")].filter(row => row.textContent?.includes("@example.test") && !row.textContent.includes("old@"));
    expect(rows[0].textContent).toContain("You");
    expect(rows[0].querySelector("button")).toBeNull();
    expect(rows[1].querySelector("button")?.textContent).toBe("Manage");
  });

  it("grants a role and reloads the member list", async () => {
    const changed = [member("m1", "Owner One"), member("m2", "Dana Driver", { roles: ["dispatcher", "driver"] })];
    const members = vi.fn().mockResolvedValueOnce(twoMembers()).mockResolvedValue(changed);
    const { view, team } = setup({ members });
    await settle();
    click(button(view, "Manage"));
    await settle();
    const dispatcher = [...view.querySelectorAll<HTMLLabelElement>(".member-manager label.check-row")].find(label => label.textContent?.startsWith("Dispatcher"))!;
    const box = dispatcher.querySelector("input")!;
    expect(box.checked).toBe(false);
    click(box);
    await settle();
    expect(team.changeRole).toHaveBeenCalledWith("m2", "dispatcher", true);
    expect(view.textContent).toContain("now has the Dispatcher role");
    expect(members).toHaveBeenCalledTimes(2);
  });

  it("requires a reason to suspend and shows the server's refusal", async () => {
    const setStatus = vi.fn(async () => { throw new ApiError("This driver still has 1 assigned or queued job(s). Reassign or return them first.", 422); });
    const { view } = setup({ members: vi.fn(async () => twoMembers()), setStatus });
    await settle();
    click(button(view, "Manage"));
    await settle();
    click(button(view, "Suspend"));
    await settle();
    expect(setStatus).not.toHaveBeenCalled();
    expect(view.textContent).toContain("Enter a reason");
    change(byLabel<HTMLInputElement>(view, "Reason for suspending"), "Seasonal");
    click(button(view, "Suspend"));
    await settle();
    expect(setStatus).toHaveBeenCalledWith("m2", "suspended", "Seasonal");
    expect(view.textContent).toContain("Reassign or return them first.");
  });

  it("reactivates a suspended member and locks their roles until then", async () => {
    const { view, team } = setup({ members: vi.fn(async () => [member("m1", "Owner One"), member("m2", "Sam", { roles: ["billing"], status: "suspended" })]) });
    await settle();
    click(button(view, "Manage"));
    await settle();
    expect(view.querySelector<HTMLFieldSetElement>(".member-manager fieldset")!.disabled).toBe(true);
    change(byLabel<HTMLInputElement>(view, "Reason for reactivating"), "Back from leave");
    click(button(view, "Reactivate"));
    await settle();
    expect(team.setStatus).toHaveBeenCalledWith("m2", "active", "Back from leave");
  });
});

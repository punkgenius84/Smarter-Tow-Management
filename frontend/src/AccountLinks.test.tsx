import { describe, expect, it, vi } from "vitest";
import { EmailVerificationPanel, ForgotPassword, ResetPassword, VerifyEmailLink } from "./AccountLinks";
import { accountLinkFromLocation, ApiError } from "./api";
import { byLabel, change, click, render, settle } from "./testDom";

const TOKEN = "Ab3_-".repeat(9); // 45 characters, like secrets.token_urlsafe(32)
const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent?.includes(text)) as HTMLButtonElement;
const submit = (root: HTMLElement) => {
  const form = root.querySelector("form") as HTMLFormElement;
  click(form.querySelector("button.primary") as HTMLButtonElement);
};

describe("accountLinkFromLocation", () => {
  it("reads the token after # on the two link pages only", () => {
    expect(accountLinkFromLocation("/reset-password", `#token=${TOKEN}`)).toEqual({ kind: "reset", token: TOKEN });
    expect(accountLinkFromLocation("/verify-email/", `#token=${TOKEN}`)).toEqual({ kind: "verify", token: TOKEN });
    for (const [path, hash] of [
      ["/", `#token=${TOKEN}`], ["/reset-password", ""], ["/reset-password", "#token=short"],
      ["/reset-password", `#token=${TOKEN}&next=/x`], ["/reset-password", `#invite=${TOKEN}`], ["/other", `#token=${TOKEN}`]
    ]) expect(accountLinkFromLocation(path, hash)).toBeNull();
  });
});

describe("ForgotPassword", () => {
  it("sends the trimmed address with a fresh pre-auth token and shows the server's generic answer", async () => {
    const request = vi.fn(async () => ({ detail: "If that address has an account, we've sent a link to reset the password." }));
    const root = render(<ForgotPassword preAuth={async () => "pre-1"} request={request} back={vi.fn()} />);
    change(byLabel<HTMLInputElement>(root, "Email address"), "  owner@example.com ");
    submit(root);
    await settle();
    expect(request).toHaveBeenCalledWith("owner@example.com", "pre-1");
    expect(root.querySelector("[role=status]")?.textContent).toContain("If that address has an account");
    expect(root.querySelector("form")).toBeNull();
  });

  it("shows a refusal with its wait time and keeps the form", async () => {
    const request = vi.fn(async () => { throw new ApiError("Too many requests.", 429, undefined, 30); });
    const root = render(<ForgotPassword preAuth={async () => "pre"} request={request} back={vi.fn()} />);
    change(byLabel<HTMLInputElement>(root, "Email address"), "a@example.com");
    submit(root);
    await settle();
    expect(root.querySelector("[role=alert]")?.textContent).toBe("Too many requests. Try again in 30 seconds.");
    expect(root.querySelector("form")).not.toBeNull();
  });
});

describe("ResetPassword", () => {
  it("checks length and match before calling the server", async () => {
    const complete = vi.fn();
    const root = render(<ResetPassword token={TOKEN} preAuth={async () => "pre"} complete={complete} done={vi.fn()} />);
    change(byLabel<HTMLInputElement>(root, "New password"), "short");
    change(byLabel<HTMLInputElement>(root, "Repeat the new password"), "short");
    submit(root);
    expect(root.querySelector("[role=alert]")?.textContent).toContain("at least 12 characters");
    change(byLabel<HTMLInputElement>(root, "New password"), "a long new passphrase");
    change(byLabel<HTMLInputElement>(root, "Repeat the new password"), "a long new passphrase!");
    submit(root);
    expect(root.querySelector("[role=alert]")?.textContent).toBe("The passwords don't match.");
    expect(complete).not.toHaveBeenCalled();
  });

  it("saves the new password with the link's token and hands the server's notice to sign in", async () => {
    const complete = vi.fn(async () => ({ detail: "Your password was changed. Sign in with your new password." }));
    const done = vi.fn();
    const root = render(<ResetPassword token={TOKEN} preAuth={async () => "pre-2"} complete={complete} done={done} />);
    change(byLabel<HTMLInputElement>(root, "New password"), "a long new passphrase");
    change(byLabel<HTMLInputElement>(root, "Repeat the new password"), "a long new passphrase");
    submit(root);
    await settle();
    expect(complete).toHaveBeenCalledWith(TOKEN, "a long new passphrase", "pre-2");
    expect(done).toHaveBeenCalledWith("Your password was changed. Sign in with your new password.");
  });

  it("shows an expired link's message", async () => {
    const complete = vi.fn(async () => { throw new ApiError("This reset link is invalid or has expired. Ask for a new one.", 400); });
    const done = vi.fn();
    const root = render(<ResetPassword token={TOKEN} preAuth={async () => "pre"} complete={complete} done={done} />);
    change(byLabel<HTMLInputElement>(root, "New password"), "a long new passphrase");
    change(byLabel<HTMLInputElement>(root, "Repeat the new password"), "a long new passphrase");
    submit(root);
    await settle();
    expect(root.querySelector("[role=alert]")?.textContent).toContain("invalid or has expired");
    expect(done).not.toHaveBeenCalled();
  });
});

describe("VerifyEmailLink", () => {
  it("does nothing until the button is pressed, then verifies once", async () => {
    const verify = vi.fn(async () => ({ detail: "Your email address is verified." }));
    const done = vi.fn();
    const root = render(<VerifyEmailLink token={TOKEN} preAuth={async () => "pre-3"} verify={verify} done={done} />);
    await settle();
    expect(verify).not.toHaveBeenCalled();
    click(button(root, "Verify my email"));
    await settle();
    expect(verify).toHaveBeenCalledWith(TOKEN, "pre-3");
    expect(done).toHaveBeenCalledWith("Your email address is verified.");
  });
});

describe("EmailVerificationPanel", () => {
  it("offers the link only for an unverified address and shows the server's answer", async () => {
    const request = vi.fn(async () => ({ detail: "We've sent a link to your email address." }));
    const verified = render(<EmailVerificationPanel email="a@example.com" verified request={request} />);
    expect(verified.textContent).toContain("Verified");
    expect(button(verified, "Send verification email")).toBeUndefined();

    const root = render(<EmailVerificationPanel email="b@example.com" verified={false} request={request} />);
    expect(root.textContent).toContain("Not verified");
    click(button(root, "Send verification email"));
    await settle();
    expect(request).toHaveBeenCalledTimes(1);
    expect(root.querySelector("[role=status]")?.textContent).toContain("We've sent a link");
    expect(button(root, "Send verification email")).toBeUndefined();
  });

  it("says when mail isn't set up on the server", async () => {
    const request = vi.fn(async () => { throw new ApiError("Email isn't set up on this server yet, so it can't send a verification link.", 409); });
    const root = render(<EmailVerificationPanel email="b@example.com" verified={false} request={request} />);
    click(button(root, "Send verification email"));
    await settle();
    expect(root.querySelector("[role=alert]")?.textContent).toContain("isn't set up on this server");
  });
});

/** The startup choice belongs to one account in one browser, and says when it cannot be kept. */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { readStartupPage, setStartupPage } from "../entry";
import { StartupSetting } from "../startup-setting";
import { adminSession, renderApp } from "@/test-support/render";

describe("StartupSetting", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("remembers Library as the account's startup page", async () => {
    renderApp(<StartupSetting />, { auth: adminSession({ verified: true }) });

    const choice = screen.getByRole("combobox");
    expect(choice).toHaveValue("/home");
    await userEvent.selectOptions(choice, "Library");

    expect(choice).toHaveValue("/");
    expect(readStartupPage(1)).toBe("/");
    expect(readStartupPage(2)).toBe("/home");
  });

  it("returns to Home", async () => {
    setStartupPage(1, "/");
    renderApp(<StartupSetting />, { auth: adminSession({ verified: true }) });

    await userEvent.selectOptions(screen.getByRole("combobox"), "Home");

    expect(readStartupPage(1)).toBe("/home");
  });

  it("keeps showing the stored page when the browser refuses to save", async () => {
    setStartupPage(1, "/");
    renderApp(<StartupSetting />, { auth: adminSession({ verified: true }) });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "QuotaExceededError");
    });

    await userEvent.selectOptions(screen.getByRole("combobox"), "Home");

    expect(screen.getByRole("alert")).toBeVisible();
    expect(screen.getByRole("combobox")).toHaveValue("/");
  });

  it("keeps the confirmation open when the browser refuses an assistant change", async () => {
    renderApp(<StartupSetting />, {
      auth: adminSession({ verified: true }),
      at: "/settings?section=design&startup=gallery&account=1",
    });
    const dialog = await screen.findByRole("dialog");
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "QuotaExceededError");
    });
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(dialog).toContainElement(screen.getByRole("alert"));
    expect(readStartupPage(1)).toBe("/home");
  });

  it("waits for a verified session", () => {
    renderApp(<StartupSetting />, { auth: adminSession({ verified: false }) });

    expect(screen.queryByRole("combobox")).toBeNull();
  });
});

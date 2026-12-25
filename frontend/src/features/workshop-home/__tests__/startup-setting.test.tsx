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
  });

  it("remembers Home as the account's startup page", async () => {
    renderApp(<StartupSetting />, { auth: adminSession({ verified: true }) });

    const choice = screen.getByRole("combobox");
    expect(choice).toHaveValue("/");
    await userEvent.selectOptions(choice, "Home");

    expect(choice).toHaveValue("/home");
    expect(readStartupPage(1)).toBe("/home");
    expect(readStartupPage(2)).toBe("/");
  });

  it("returns to Library", async () => {
    setStartupPage(1, "/home");
    renderApp(<StartupSetting />, { auth: adminSession({ verified: true }) });

    await userEvent.selectOptions(screen.getByRole("combobox"), "Library");

    expect(readStartupPage(1)).toBe("/");
  });

  it("keeps showing the stored page when the browser refuses to save", async () => {
    renderApp(<StartupSetting />, { auth: adminSession({ verified: true }) });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "QuotaExceededError");
    });

    await userEvent.selectOptions(screen.getByRole("combobox"), "Home");

    expect(screen.getByRole("alert")).toBeVisible();
    expect(screen.getByRole("combobox")).toHaveValue("/");
  });

  it("waits for a verified session", () => {
    renderApp(<StartupSetting />, { auth: adminSession({ verified: false }) });

    expect(screen.queryByRole("combobox")).toBeNull();
  });
});

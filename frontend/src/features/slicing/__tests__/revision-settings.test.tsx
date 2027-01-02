/** Local process presets are isolated by account and reviewed before they can replace current settings. */
import { useState } from "react";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { sliceDefaults, sliceFile, sliceProfile } from "@/test-support/slicing";
import { adminSession, memberSession, renderApp } from "@/test-support/render";
import type { SliceProfile } from "@/types/slicing";
import type { Captured } from "../captured";
import type { PresetDocument } from "../preset-source";
import { RevisionSettings } from "../revision-settings";
import english from "../messages/en.json";

const button = (name: string) => screen.getByRole("button", { name });
const input = (name: string) => screen.getByRole("textbox", { name });
const tab = (name: string) => screen.getByRole("tab", { name });
const file = () => screen.getByLabelText("Process JSON");
const controls = { ...sliceDefaults, wall_loops: 6 };
const standard = {
  type: "process",
  inherits: sliceProfile.process,
  name: "Fine walls",
  wall_loops: "5",
};
const json = (value: PresetDocument) =>
  new File([JSON.stringify(value)], "process.json", { type: "application/json" });
function Harness({ profile }: { profile: SliceProfile }) {
  const [selected, apply] = useState<Captured | null>(null);
  return (
    <>
      <RevisionSettings
        text={(key, values) => formatMessage("en", english[key], values)}
        file={sliceFile}
        settings={controls}
        profile={profile}
        profiles={[profile]}
        revisions={[]}
        apply={apply}
      />
      <output aria-label="Current process">
        {selected ? selected.name + " · " + selected.settings.wall_loops : "Default"}
      </output>
    </>
  );
}
function open(auth = adminSession(), profile = sliceProfile) {
  const user = userEvent.setup();
  const app = renderApp(<Harness profile={profile} />, { auth });
  const show = () => user.click(button("Presets"));
  async function save(name: string) {
    await user.clear(input("Preset name"));
    await user.type(input("Preset name"), name);
    await user.click(button("Save preset"));
  }
  return { user, app, show, save };
}
function storedKey() {
  const key = Object.keys(localStorage).find((name) =>
    name.startsWith("printstash.slicing.presets."),
  );
  if (!key) throw new Error("Missing stored preset");
  return key;
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("scrollTo", () => {});
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Process presets", () => {
  it("keeps presets available without revision history", async () => {
    const { show } = open();
    await show();
    expect(tab("Saved")).toHaveAttribute("aria-selected", "true");
    expect(tab("Import")).toBeEnabled();
    expect(screen.queryByRole("tab", { name: "From a revision" })).toBeNull();
    expect(button("Save preset")).toBeDisabled();
  });
  it("saves the current process for later use", async () => {
    const { show, save, app } = open();
    await show();
    await save("Workshop");
    app.unmount();
    const next = open();
    await next.show();
    expect(screen.getByText("Workshop")).toBeVisible();
    await next.user.click(button("Use settings"));
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Workshop · 6");
    expect(next.app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("renames a saved process without changing its settings", async () => {
    const { show, save, user } = open();
    await show();
    await save("Rough");
    await user.click(button("Rename Rough"));
    await user.clear(input("New preset name"));
    await user.type(input("New preset name"), "Solid{Enter}");
    expect(screen.queryByText("Rough")).toBeNull();
    await user.click(button("Use settings"));
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Solid · 6");
  });
  it("requires confirmation before removing a preset", async () => {
    const { show, save, user } = open();
    await show();
    await save("Disposable");
    await user.click(button("Delete Disposable"));
    await user.click(button("Cancel"));
    expect(screen.getByText("Disposable")).toBeVisible();
    await user.click(button("Delete Disposable"));
    await user.click(button("Delete"));
    expect(screen.queryByText("Disposable")).toBeNull();
    expect(screen.queryByRole("button", { name: "Use settings" })).toBeNull();
  });
  it("rejects a duplicate preset name", async () => {
    const { show, save } = open();
    await show();
    await save("Studio");
    await save(" studio ");
    expect(screen.getByRole("alert")).toHaveTextContent("Choose a different name");
    expect(screen.getAllByRole("button", { name: "Use settings" })).toHaveLength(1);
    expect(screen.getByText("Studio")).toBeVisible();
  });
  it("allows exporting safe process JSON", async () => {
    const { show, save, user } = open();
    await show();
    await save("Walls");
    const exports: Blob[] = [];
    const filenames: string[] = [];
    vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => {
      if (blob instanceof Blob) exports.push(blob);
      return "blob:local";
    });
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      function (this: HTMLAnchorElement) {
        filenames.push(this.download);
      },
    );
    await user.click(button("Export Walls as JSON"));
    expect(filenames).toEqual(["Walls.json"]);
    expect(exports[0].type).toBe("application/json");
    expect(JSON.parse(await exports[0].text())).toEqual({
      format: "printstash.process",
      version: 1,
      name: "Walls",
      inherits: { profile_id: sliceProfile.id, profile_sha256: sliceProfile.sha256 },
      settings: { wall_loops: 6 },
    });
  });
});

describe("User preferences", () => {
  it("requires an active verified user for preset storage", () => {
    open(adminSession({ verified: false }));
    expect(screen.queryByRole("button", { name: "Presets" })).toBeNull();
    expect(
      Object.keys(localStorage).some((name) => name.startsWith("printstash.slicing.presets.")),
    ).toBe(false);
  });
  it("preserves the shelf at the local preset limit", async () => {
    const first = open();
    await first.show();
    await first.save("Wall");
    const key = storedKey();
    first.app.unmount();
    const rows = Array.from({ length: 64 }, (_, i) =>
      JSON.stringify({
        format: "printstash.process",
        version: 1,
        name: "Plate " + i,
        inherits: { profile_id: sliceProfile.id, profile_sha256: sliceProfile.sha256 },
        settings: { wall_loops: 4 },
      }),
    );
    localStorage.setItem(key, JSON.stringify(rows));
    const next = open();
    await next.show();
    await next.save("Overflow");
    expect(screen.getByRole("alert")).toHaveTextContent("Remove an unused preset");
    expect(localStorage.getItem(key)).toBe(JSON.stringify(rows));
  });
  it("separates saved presets by signed-in account", async () => {
    const first = open();
    await first.show();
    await first.save("Private label");
    first.app.unmount();
    const other = open(memberSession());
    await other.show();
    expect(screen.queryByText("Private label")).toBeNull();
    await other.save("Other model");
    other.app.unmount();
    await open().show();
    expect(screen.getByText("Private label")).toBeVisible();
    expect(screen.queryByText("Other model")).toBeNull();
  });
  it("retains unavailable presets after a profile update", async () => {
    const first = open();
    await first.show();
    await first.save("Print farm");
    first.app.unmount();
    await open(adminSession(), { ...sliceProfile, sha256: "e".repeat(64) }).show();
    expect(screen.getByText("Print farm")).toBeVisible();
    expect(button("Use settings")).toBeDisabled();
    expect(button("Delete Print farm")).toBeEnabled();
    expect(button("Export Print farm as JSON")).toBeDisabled();
  });
  it("preserves the previous shelf on a conflicting write", async () => {
    const { show, save } = open();
    await show();
    await save("A");
    const key = storedKey();
    localStorage.setItem(key, "[]");
    await save("B");
    expect(screen.getByRole("alert")).toHaveTextContent("another tab");
    expect(localStorage.getItem(key)).toBe("[]");
  });
  it("reports refused storage without pretending to save", async () => {
    const { show, save } = open();
    await show();
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Quota exceeded", "QuotaExceededError");
    });
    await save("Blocked");
    expect(screen.getByRole("alert")).toHaveTextContent("browser storage");
    expect(screen.queryByRole("button", { name: "Use settings" })).toBeNull();
  });
  it("does not overwrite damaged local presets", async () => {
    const first = open();
    await first.show();
    await first.save("A");
    const key = storedKey();
    first.app.unmount();
    localStorage.setItem(key, "broken");
    await open().show();
    expect(screen.getByRole("alert")).toHaveTextContent("couldn’t be read");
    expect(localStorage.getItem(key)).toBe("broken");
  });
});

describe("Process file review", () => {
  it("requires a fresh review for each imported file", async () => {
    const { user, show } = open();
    await show();
    await user.click(tab("Import"));
    await user.upload(file(), json({ ...standard, unknown_brim_width: "8" }));
    await user.click(await screen.findByRole("checkbox", { name: "Skip the listed options" }));
    expect(button("Save and apply")).toBeEnabled();
    await user.upload(file(), json({ ...standard, name: "Second", description: "Turning model" }));
    expect(await screen.findByText("description")).toBeVisible();
    expect(screen.getByRole("checkbox", { name: "Skip the listed options" })).not.toBeChecked();
    expect(button("Save and apply")).toBeDisabled();
    expect(input("Preset name")).toHaveValue("Second");
  });
  it("shows translated expert changes before applying", async () => {
    const { user, show } = open(adminSession(), {
      ...sliceProfile,
      expert_defaults: { ironing_type: "no ironing", ironing_speed: 30 },
    });
    await show();
    await user.click(tab("Import"));
    await user.upload(file(), json({ ...standard, ironing_type: "top", ironing_speed: "46" }));
    expect(await screen.findByText("All top surfaces")).toBeVisible();
    expect(screen.getByText("46 mm/s")).toBeVisible();
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Default");
  });
  it("requires explicit review of unrecognized process keys", async () => {
    const { show, user } = open();
    await show();
    await user.click(tab("Import"));
    await user.upload(file(), json({ ...standard, unknown_brim_width: "8" }));
    expect(await screen.findByText("unknown_brim_width")).toBeVisible();
    expect(button("Save and apply")).toBeDisabled();
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Default");
    await user.click(screen.getByRole("checkbox", { name: "Skip the listed options" }));
    await user.click(button("Save and apply"));
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Fine walls · 5");
    expect(localStorage.getItem(storedKey())).not.toContain("unknown_brim_width");
  });
  it("recovers after an unsafe preset import", async () => {
    const { show, user } = open();
    await show();
    await user.click(tab("Import"));
    await user.upload(file(), json({ ...standard, post_process: "untrusted" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("scripts");
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Default");
    await user.upload(file(), json({ ...standard, inherits: "" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(button("Save and apply")).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: "Inherit the current process" }));
    await user.click(button("Save and apply"));
    expect(screen.getByLabelText("Current process")).toHaveTextContent("Fine walls · 5");
  });
});

/*
 * The PrintStash tab inside OrcaSlicer, driven as a person drives it.
 *
 * The page is one file without a framework or a build, so nothing else compiles or
 * renders it. Its only link to the plugin is `window.orca`, which is stood in for here.
 * The plugin's half of the conversation is in
 * `backend/tests/unit/integrations/orcaslicer/`.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runInThisContext } from "node:vm";

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

const root = resolve(import.meta.dirname, "../../../integrations/orcaslicer/printstash");
const page = readFileSync(resolve(root, "page.html"), "utf8");
const languages: Record<string, Record<string, string>> = JSON.parse(
  readFileSync(resolve(root, "messages.json"), "utf8"),
);

interface SavedExport {
  id: string;
  name: string;
  size: number;
  created: number;
  state: string;
  problem: string;
  detail: string;
  progress: number;
  viewable: boolean;
}

interface State {
  type: "state";
  connected: boolean;
  connecting: boolean;
  problem: { code: string; detail: string } | null;
  url: string;
  username: string;
  collection: string;
  saving: boolean;
  exports: SavedExport[];
}

type Message =
  | State
  | { type: "denied" }
  | { type: "collections"; query: string; items: { path: string; label: string }[] };

const CONNECTED: State = {
  type: "state",
  connected: true,
  connecting: false,
  problem: null,
  url: "http://nas:3000",
  username: "ana",
  collection: "",
  saving: true,
  exports: [],
};
const DISCONNECTED: State = { ...CONNECTED, connected: false, url: "", username: "" };
const EXPORT: SavedExport = {
  id: "one",
  name: "bracket.gcode",
  size: 1_048_576,
  created: 1_767_225_600,
  state: "saved",
  problem: "",
  detail: "",
  progress: 0,
  viewable: true,
};

function openTab(state: State) {
  const sent = vi.fn<(message: { type: string }) => void>();
  let receive: (message: Message) => void = () => {};
  vi.stubGlobal("orca", {
    postMessage: sent,
    onMessage: (handler: typeof receive) => {
      receive = handler;
    },
  });
  const [markup, script] = page
    .replace("__MESSAGES__", () => JSON.stringify(languages.en))
    .match(/<body>([\s\S]*)<script>([\s\S]*)<\/script>/)!
    .slice(1);
  document.documentElement.lang = "en";
  document.body.innerHTML = markup!;
  runInThisContext(`{${script}}`);
  receive(state);
  sent.mockClear();
  return { sent, receive: (message: Message) => receive(message) };
}

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("connect", () => {
  it("sends what was typed to sign in", async () => {
    const { sent } = openTab(DISCONNECTED);

    await userEvent.type(screen.getByLabelText("Address"), "nas:3000");
    await userEvent.type(screen.getByLabelText("Username"), "ana");
    await userEvent.type(screen.getByLabelText("Password"), "secret{Enter}");

    expect(sent).toHaveBeenCalledExactlyOnceWith({
      type: "connect",
      url: "nas:3000",
      username: "ana",
      password: "secret",
      key: "",
    });
  });

  it("goes to the first empty field instead of sending", async () => {
    const { sent } = openTab(DISCONNECTED);
    await userEvent.type(screen.getByLabelText("Address"), "nas:3000");

    await userEvent.click(screen.getByRole("button", { name: "Connect" }));

    expect(screen.getByLabelText("Username")).toHaveFocus();
    expect(sent).not.toHaveBeenCalled();
  });

  it("sends only the key once a key is chosen", async () => {
    const { sent } = openTab(DISCONNECTED);
    await userEvent.type(screen.getByLabelText("Username"), "ana");
    await userEvent.click(screen.getByRole("button", { name: "Use an API key" }));

    await userEvent.type(screen.getByLabelText("Address"), "nas:3000");
    await userEvent.type(screen.getByLabelText("API key"), "psk_1{Enter}");

    expect(sent).toHaveBeenCalledExactlyOnceWith({
      type: "connect",
      url: "nas:3000",
      username: "",
      password: "",
      key: "psk_1",
    });
  });

  it("waits while it connects", () => {
    openTab({ ...DISCONNECTED, connecting: true });

    expect(screen.getByRole("button", { name: "Connecting…" })).toBeDisabled();
  });

  it.each([
    { code: "sign_in_refused", detail: "", shown: "Wrong username or password." },
    { code: "key_refused", detail: "", shown: "PrintStash does not accept this key." },
    {
      code: "address_moved",
      detail: "https://nas",
      shown: "This address leads to https://nas. Use that one.",
    },
  ])("explains $code", ({ code, detail, shown }) => {
    openTab({ ...DISCONNECTED, problem: { code, detail } });

    expect(screen.getByRole("alert")).toHaveTextContent(shown);
  });

  it("explains a connection OrcaSlicer was not allowed to make", () => {
    const { receive } = openTab(DISCONNECTED);

    receive({ type: "denied" });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "OrcaSlicer needs your permission to reach PrintStash.",
    );
  });

  it("remembers the address after disconnecting", () => {
    openTab({ ...CONNECTED, connected: false });

    expect(screen.getByLabelText("Address")).toHaveValue("http://nas:3000");
  });

  it("forgets the password once connected", async () => {
    const { receive } = openTab(DISCONNECTED);
    const password = screen.getByLabelText<HTMLInputElement>("Password");
    await userEvent.type(password, "secret");

    receive(CONNECTED);

    expect(password.value).toBe("");
  });
});

describe("connected", () => {
  it("says which account is connected to which server", () => {
    openTab(CONNECTED);

    expect(screen.getByText("Connected to nas:3000 as ana")).toBeVisible();
  });

  it.each([
    { saving: true, asks: false },
    { saving: false, asks: true },
  ])("turns saving from $saving to $asks", async ({ saving, asks }) => {
    const { sent } = openTab({ ...CONNECTED, saving });

    await userEvent.click(screen.getByRole("switch", { name: "Save exports" }));

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "saving", on: asks });
  });
});

describe("collection", () => {
  it("saves in the collection chosen", async () => {
    const { sent, receive } = openTab(CONNECTED);
    await userEvent.click(screen.getByRole("button", { name: /^Collection/ }));
    receive({
      type: "collections",
      query: "",
      items: [{ path: "parts/brackets", label: "Parts/Brackets" }],
    });

    await userEvent.click(screen.getByRole("button", { name: "Parts/Brackets" }));

    expect(sent).toHaveBeenLastCalledWith({
      type: "collection",
      path: "parts/brackets",
      label: "Parts/Brackets",
    });
  });

  it("ignores the answer to an older search", async () => {
    const { sent, receive } = openTab(CONNECTED);
    await userEvent.click(screen.getByRole("button", { name: /^Collection/ }));
    await userEvent.type(screen.getByLabelText("Search collections"), "br");
    const search = { type: "collections", query: "br" };
    await vi.waitFor(() => expect(sent).toHaveBeenLastCalledWith(search));

    receive({ type: "collections", query: "b", items: [{ path: "b", label: "Boxes" }] });

    expect(screen.queryByRole("button", { name: "Boxes" })).toBeNull();
  });

  it("closes with Escape", async () => {
    openTab(CONNECTED);
    const picker = screen.getByRole("button", { name: /^Collection/ });
    await userEvent.click(picker);

    await userEvent.keyboard("{Escape}");

    expect(picker).toHaveAttribute("aria-expanded", "false");
  });
});

describe("exports", () => {
  it("says what to do while there are none", () => {
    openTab(CONNECTED);

    expect(screen.getByText("Nothing exported yet")).toBeVisible();
  });

  it.each([
    { state: "saved", problem: "", button: "View", asks: "view" },
    { state: "sliced", problem: "", button: "Save", asks: "retry" },
    { state: "failed", problem: "too_large", button: "Try again", asks: "retry" },
    { state: "waiting", problem: "unreachable", button: "Try again", asks: "retry" },
  ])("offers $button for a $state export", async ({ state, problem, button, asks }) => {
    const { sent } = openTab({ ...CONNECTED, exports: [{ ...EXPORT, state, problem }] });

    await userEvent.click(screen.getByRole("button", { name: button }));

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: asks, id: "one" });
  });

  it("offers nothing to press during an upload", () => {
    openTab({ ...CONNECTED, exports: [{ ...EXPORT, state: "sending", progress: 0.42 }] });

    const row = screen.getByText("Uploading 42%").closest<HTMLElement>(".export")!;
    expect(within(row).queryAllByRole("button")).toEqual([]);
  });

  it("shows the reason PrintStash gave", () => {
    const refused = { ...EXPORT, state: "failed", problem: "refused", detail: "Not a G-code file" };
    openTab({ ...CONNECTED, exports: [refused] });

    expect(screen.getByText("Not a G-code file")).toBeVisible();
  });

  it("shows a file name as text", () => {
    openTab({ ...CONNECTED, exports: [{ ...EXPORT, name: "<img src=x>.gcode" }] });

    expect(screen.getByText("<img src=x>.gcode")).toBeVisible();
  });

  it("keeps the focus on a button while the list changes", () => {
    const { receive } = openTab({ ...CONNECTED, exports: [EXPORT] });
    screen.getByRole("button", { name: "View" }).focus();

    receive({ ...CONNECTED, exports: [{ ...EXPORT, id: "two", name: "new.gcode" }, EXPORT] });

    const row = screen.getByText("bracket.gcode").closest<HTMLElement>(".export")!;
    expect(within(row).getByRole("button", { name: "View" })).toHaveFocus();
  });
});

describe("texts", () => {
  it("names only texts that exist", () => {
    const used = [...page.matchAll(/(?:say\(|data-text=)"([\w.]+)"/g)].map(([, name]) => name!);

    expect(used.filter((name) => !(name in languages.en!))).toEqual([]);
  });
});

/*
 * The PrintStash tab inside OrcaSlicer, driven as a person drives it.
 *
 * The page is one file without a framework or a build, so nothing else compiles or
 * renders it. Its only link to the plugin is `window.orca`, which is stood in for here.
 * The plugin's half of the conversation is in
 * `backend/tests/unit/integrations/orcaslicer/`.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { closePage, missingTexts, openPage } from "../orcaslicer-pages";

interface SavedExport {
  id: string;
  name: string;
  label: string;
  project: string;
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
  projects: boolean;
  panel: boolean;
  tip: boolean;
  exports: SavedExport[];
}

interface FoundModel {
  id: number;
  name: string;
  collection: string;
  gcodes: number;
  picture: string;
}

type Message =
  | State
  | { type: "denied" }
  | { type: "errand"; token: string }
  | {
      type: "models";
      query: string;
      items?: FoundModel[];
      total?: number;
      most?: number;
      problem?: string;
    }
  | { type: "picture"; id: number; data: string }
  | {
      type: "adding";
      id: number;
      state: string;
      problem?: string;
      files?: { id: number; name: string; size: number }[];
    }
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
  projects: true,
  panel: true,
  tip: true,
  exports: [],
};
const DISCONNECTED: State = { ...CONNECTED, connected: false, url: "", username: "" };
const EXPORT: SavedExport = {
  id: "one",
  name: "bracket.gcode",
  label: "",
  project: "none",
  size: 1_048_576,
  created: 1_767_225_600,
  state: "saved",
  problem: "",
  detail: "",
  progress: 0,
  viewable: true,
};

const BRACKET: FoundModel = {
  id: 7,
  name: "Bracket",
  collection: "Parts",
  gcodes: 2,
  picture: "",
};

function openTab(state: State) {
  const page = openPage<Message>("page.html");
  page.receive(state);
  page.sent.mockClear();
  return page;
}

function openLibrary(items: FoundModel[], total = items.length) {
  const page = openTab(CONNECTED);
  page.receive({ type: "models", query: "", items, total, most: 200 });
  return page;
}

const card = (name: string) => screen.getByText(name).closest<HTMLElement>(".model")!;

afterEach(closePage);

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
    { setting: "saving", title: "Save exports", on: true },
    { setting: "saving", title: "Save exports", on: false },
    { setting: "projects", title: "Save the project too", on: true },
    { setting: "panel", title: "Panel beside the plate", on: true },
  ])("turns $setting from $on to the opposite", async ({ setting, title, on }) => {
    const { sent } = openTab({ ...CONNECTED, [setting]: on });

    await userEvent.click(screen.getByRole("switch", { name: title }));

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "switch", name: setting, on: !on });
  });

  it("answers an errand of the plugin", () => {
    const { sent, receive } = openTab(CONNECTED);

    receive({ type: "errand", token: "abc" });

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "errand", token: "abc" });
  });
});

describe("library", () => {
  it("asks for the newest models once connected", () => {
    const { sent, receive } = openPage<Message>("page.html");

    receive(CONNECTED);
    receive(CONNECTED);

    const asked = sent.mock.calls.filter(([message]) => message.type === "models");
    expect(asked).toEqual([[{ type: "models", query: "", count: 24 }]]);
  });

  it("shows more when asked", async () => {
    const { sent } = openLibrary([BRACKET], 31);

    expect(screen.getByText("Showing 1 of 31")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Show more" }));

    expect(sent).toHaveBeenLastCalledWith({ type: "models", query: "", count: 25 });
  });

  it("offers no more than the plugin can bring", () => {
    const { receive } = openTab(CONNECTED);

    receive({ type: "models", query: "", items: [BRACKET], total: 31, most: 1 });

    expect(screen.getByText("Showing 1 of 31")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("ignores the answer to an older search", async () => {
    const { sent, receive } = openLibrary([]);
    await userEvent.type(screen.getByLabelText("Search your library"), "br");
    const search = { type: "models", query: "br", count: 24 };
    await vi.waitFor(() => expect(sent).toHaveBeenLastCalledWith(search));

    receive({ type: "models", query: "b", items: [{ ...BRACKET, name: "Box" }], total: 1 });

    expect(screen.queryByText("Box")).toBeNull();
  });

  it.each([
    { answer: { items: [], total: 0 }, shown: "Your library has no models yet." },
    { answer: { problem: "unreachable" }, shown: "PrintStash does not answer at this address." },
  ])("explains an empty list: $shown", ({ answer, shown }) => {
    const { receive } = openTab(CONNECTED);

    receive({ type: "models", query: "", ...answer });

    expect(screen.getByText(shown)).toBeVisible();
  });

  it("asks again after a failure", async () => {
    const { sent, receive } = openTab(CONNECTED);
    receive({ type: "models", query: "", problem: "unreachable" });
    sent.mockClear();

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "models", query: "", count: 24 });
    expect(screen.getByText("Loading…")).toBeVisible();
  });

  it("shows a picture when it arrives", () => {
    const { receive } = openLibrary([BRACKET]);

    receive({ type: "picture", id: 7, data: "data:image/webp;base64,AA" });

    expect(card("Bracket").querySelector("img")).toHaveAttribute(
      "src",
      "data:image/webp;base64,AA",
    );
  });

  it("adds a model to the plate", async () => {
    const { sent } = openLibrary([BRACKET]);
    const add = () => screen.getByRole("button", { name: "Add to plate: Bracket" });

    await userEvent.click(add());
    await userEvent.click(add());

    expect(sent).toHaveBeenCalledExactlyOnceWith({ type: "add", id: 7, file: 0 });
    expect(within(add()).getByRole("status")).toHaveTextContent("Adding…");
  });

  it("forgets how adding ended with the next list", () => {
    const { receive } = openLibrary([BRACKET]);
    receive({ type: "adding", id: 7, state: "opened" });

    receive({ type: "models", query: "", items: [BRACKET], total: 1 });

    expect(within(card("Bracket")).queryByRole("status")).toBeNull();
  });

  it.each([
    { state: "opened", problem: undefined, shown: "Sent to the plate." },
    { state: "nothing", problem: undefined, shown: "It has no file OrcaSlicer can open." },
    { state: "failed", problem: "gone", shown: "It is no longer in PrintStash." },
  ])("says how adding ended: $state", ({ state, problem, shown }) => {
    const { receive } = openLibrary([BRACKET]);

    receive({ type: "adding", id: 7, state, problem });

    expect(within(card("Bracket")).getByRole("status")).toHaveTextContent(shown);
  });

  it("adds the file chosen from a model with several", async () => {
    const { sent, receive } = openLibrary([BRACKET]);
    const files = [
      { id: 1, name: "body.stl", size: 2048 },
      { id: 2, name: "lid.stl", size: 2048 },
    ];
    receive({ type: "adding", id: 7, state: "choose", files });

    const choices = screen.getByRole("dialog", { name: "Which file of Bracket?" });
    await userEvent.click(within(choices).getByRole("button", { name: /lid\.stl/ }));

    expect(sent).toHaveBeenLastCalledWith({ type: "add", id: 7, file: 2 });
    expect(choices).not.toBeVisible();
  });

  it("returns to the model when no file is chosen", async () => {
    const { receive } = openLibrary([BRACKET]);
    const files = [{ id: 1, name: "body.stl", size: 2048 }];
    receive({ type: "adding", id: 7, state: "choose", files });

    await userEvent.keyboard("{Escape}");

    expect(screen.getByRole("button", { name: "Add to plate: Bracket" })).toHaveFocus();
  });

  it("explains a second window of OrcaSlicer", () => {
    const { receive } = openLibrary([BRACKET]);

    receive({ type: "adding", id: 7, state: "second_window" });

    expect(screen.getByRole("alert")).toHaveTextContent("OrcaSlicer opened it in another window.");
  });

  it("explains the questions of OrcaSlicer until dismissed", async () => {
    const { sent, receive } = openLibrary([BRACKET]);
    receive({ type: "adding", id: 7, state: "opened" });
    const tip = screen.getByText(/OrcaSlicer asks before it opens each file/).parentElement!;

    await userEvent.click(within(tip).getByRole("button", { name: "Dismiss" }));

    expect(tip).not.toBeVisible();
    expect(sent).toHaveBeenLastCalledWith({ type: "switch", name: "tip", on: false });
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

  it("shows the label beside the project it was saved with", () => {
    openTab({ ...CONNECTED, exports: [{ ...EXPORT, label: "Strong", project: "saved" }] });

    expect(screen.getByText(/^Strong · .* · 1 MB · with project$/)).toBeVisible();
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
    expect(missingTexts("page.html")).toEqual([]);
  });
});

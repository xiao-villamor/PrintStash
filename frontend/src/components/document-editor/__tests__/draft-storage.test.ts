/**
 * A draft outlives its tab. It belongs to one account and one Document, and a stored
 * value that cannot be read is ignored instead of filling the editor with nonsense.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  storedDrafts,
  type DraftContent,
  type DraftOwner,
} from "@/components/document-editor/draft-storage";
import { useKeptDraft } from "@/components/document-editor/use-kept-draft";

const OWNER: DraftOwner = { userId: 1, document: "document-3" };
const FIELDS = { name: "Setup", body: "First", model_visibility: "direct" as const };
const CONTENT: DraftContent = {
  base: { ...FIELDS, edit_epoch: "a".repeat(32), edit_version: 1 },
  fields: { ...FIELDS, body: "Written" },
};

const daysAgo = (days: number) => new Date(Date.now() - days * 86_400_000).toISOString();

function keep(draft: DraftContent | null = CONTENT) {
  return renderHook(({ content }) => useKeptDraft(OWNER, content), {
    initialProps: { content: draft },
  });
}

describe("useKeptDraft", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("keeps the newest text while the person goes on typing", () => {
    const editor = keep();
    act(() => vi.advanceTimersByTime(200));
    const typing = { ...CONTENT, fields: { ...FIELDS, body: "Written on" } };
    editor.rerender({ content: typing });
    act(() => vi.advanceTimersByTime(100));

    expect(storedDrafts(OWNER, null)).toMatchObject([typing]);
  });

  it("keeps the last words when the page closes at once", () => {
    keep();

    act(() => window.dispatchEvent(new Event("pagehide")));

    expect(storedDrafts(OWNER, null)).toMatchObject([CONTENT]);
  });

  it("removes the copy once the text is back to what is saved", () => {
    const editor = keep();
    act(() => vi.advanceTimersByTime(300));

    editor.rerender({ content: null });

    expect(storedDrafts(OWNER, null)).toEqual([]);
  });

  it("leaves nothing behind when the editor closes after a discard", () => {
    const editor = keep();
    editor.result.current.forget();

    editor.unmount();

    expect(storedDrafts(OWNER, null)).toEqual([]);
  });

  function removeFromAnotherTab(key: string | null) {
    if (key === null) throw new Error("the editor has no copy");
    localStorage.removeItem(key);
    window.dispatchEvent(new StorageEvent("storage", { key, newValue: null }));
  }

  it("puts its copy back at once when another tab discards it", () => {
    const editor = keep();
    act(() => vi.advanceTimersByTime(300));

    act(() => removeFromAnotherTab(editor.result.current.key));

    expect(storedDrafts(OWNER, null)).toMatchObject([CONTENT]);
  });

  it("leaves a copy on closing even if it missed the discard of another tab", () => {
    const editor = keep();
    act(() => vi.advanceTimersByTime(300));
    localStorage.removeItem(String(editor.result.current.key));

    act(() => window.dispatchEvent(new Event("pagehide")));

    expect(storedDrafts(OWNER, null)).toMatchObject([CONTENT]);
  });

  it("does not bring back a draft that its own editor gave up", () => {
    const editor = keep();
    act(() => vi.advanceTimersByTime(300));
    const { key } = editor.result.current;
    editor.rerender({ content: null });

    act(() => removeFromAnotherTab(key));

    expect(storedDrafts(OWNER, null)).toEqual([]);
  });

  it("keeps the time of the last words when the page closes later", () => {
    keep();
    act(() => vi.advanceTimersByTime(300));
    const [{ savedAt }] = storedDrafts(OWNER, null);
    act(() => vi.advanceTimersByTime(3_600_000));

    act(() => window.dispatchEvent(new Event("pagehide")));

    expect(storedDrafts(OWNER, null)).toMatchObject([{ savedAt }]);
  });

  it("clears the expired drafts of every guide when an editor opens", () => {
    const old = "printstash.document-draft.1.document-9.a";
    const recent = "printstash.document-draft.1.document-9.b";
    localStorage.setItem(old, JSON.stringify({ savedAt: daysAgo(31), ...CONTENT }));
    localStorage.setItem(recent, JSON.stringify({ savedAt: daysAgo(29), ...CONTENT }));

    keep(null);

    expect(localStorage.getItem(old)).toBeNull();
    expect(localStorage.getItem(recent)).not.toBeNull();
  });

  it("says that the browser refused the copy", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const editor = keep();

    act(() => vi.advanceTimersByTime(300));

    expect(editor.result.current.refused).toBe(true);
  });
});

describe("storedDrafts", () => {
  const store = (key: string, savedAt: string) =>
    localStorage.setItem(
      `printstash.document-draft.${key}`,
      JSON.stringify({ savedAt, ...CONTENT }),
    );

  it("lists the newest draft first", () => {
    const [older, newer] = [daysAgo(2), daysAgo(1)];
    store("1.document-3.a", older);
    store("1.document-3.b", newer);

    expect(storedDrafts(OWNER, null).map(({ savedAt }) => savedAt)).toEqual([newer, older]);
  });

  it("leaves out a draft older than its lifetime", () => {
    store("1.document-3.a", daysAgo(31));

    expect(storedDrafts(OWNER, null)).toEqual([]);
  });

  it("leaves out what this editor did not leave behind", () => {
    store("11.document-3.a", daysAgo(1));
    store("1.document-33.a", daysAgo(1));
    store("1.document-3.own", daysAgo(1));

    expect(storedDrafts(OWNER, "printstash.document-draft.1.document-3.own")).toEqual([]);
  });

  it.each([
    { label: "broken text", raw: "{" },
    { label: "an empty value", raw: "null" },
    { label: "an unreadable date", raw: JSON.stringify({ ...CONTENT, savedAt: "x" }) },
    { label: "a missing base", raw: JSON.stringify({ savedAt: daysAgo(1), fields: FIELDS }) },
    {
      label: "a base without its version",
      raw: JSON.stringify({
        savedAt: daysAgo(1),
        fields: FIELDS,
        base: { ...FIELDS, edit_epoch: "a" },
      }),
    },
    {
      label: "an unknown visibility",
      raw: JSON.stringify({
        ...CONTENT,
        savedAt: daysAgo(1),
        fields: { ...FIELDS, model_visibility: 1 },
      }),
    },
  ])("ignores $label", ({ raw }) => {
    localStorage.setItem("printstash.document-draft.1.document-3.a", raw);

    expect(storedDrafts(OWNER, null)).toEqual([]);
  });
});

/**
 * Library links follow the verified account, including changes while mounted.
 * Browser persistence is best effort. A failed preference must not block navigation.
 */
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthContext, type AuthState } from "@/lib/auth-context";
import { adminSession, memberSession } from "@/test-support/render";
import {
  LAST_COLLECTION_STORAGE_KEY,
  LAST_VIEW_STORAGE_KEY,
} from "@printstash/domain/last-collection";
import {
  lastVaultHref,
  readLastCollection,
  readLastView,
  rememberLastCollection,
  rememberLastView,
  discardRejectedVaultCollection,
  readVaultView,
  rememberVaultCollection,
  rememberVaultView,
  useLastVaultHref,
} from "../last-collection";

/** Access can fail before the browser even exposes getItem. */
function withUnavailableStorage(mode: "missing" | "blocked", body: () => void): void {
  const original = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  if (mode === "missing") Reflect.deleteProperty(globalThis, "localStorage");
  else
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      get() {
        throw new Error("access denied");
      },
    });
  try {
    body();
  } finally {
    if (original) Object.defineProperty(globalThis, "localStorage", original);
    else Reflect.deleteProperty(globalThis, "localStorage");
  }
}

/** A store that refuses every operation, as a locked-down browser profile does. */
const HOSTILE_STORAGE = {
  getItem: () => {
    throw new Error("storage disabled");
  },
  setItem: () => {
    throw new Error("storage disabled");
  },
  removeItem: () => {
    throw new Error("storage disabled");
  },
};

afterEach(() => {
  vi.unstubAllGlobals();
});

function LibraryLink() {
  return <a href={useLastVaultHref()}>Library</a>;
}

function library(auth: AuthState = adminSession({ verified: true })) {
  return (
    <AuthContext.Provider value={auth}>
      <LibraryLink />
    </AuthContext.Provider>
  );
}

describe("rememberLastCollection", () => {
  it("stores the path it was given", () => {
    rememberLastCollection("spoolers");

    expect(readLastCollection()).toBe("spoolers");
  });

  it.each([null, ""])("clears the remembered collection at the root (%j)", (path) => {
    rememberLastCollection("spoolers");

    rememberLastCollection(path);

    expect(localStorage.getItem(LAST_COLLECTION_STORAGE_KEY)).toBeNull();
    expect(readLastCollection()).toBeNull();
  });

  it("says nothing when the browser refuses to clear it", () => {
    vi.stubGlobal("localStorage", HOSTILE_STORAGE);

    expect(() => rememberLastCollection(null)).not.toThrow();
  });

  it("says nothing when the browser refuses to store it", () => {
    vi.stubGlobal("localStorage", HOSTILE_STORAGE);

    expect(() => rememberLastCollection("spoolers")).not.toThrow();
  });
});

describe("readLastCollection", () => {
  it("returns null when nothing is stored", () => {
    expect(readLastCollection()).toBeNull();
  });

  it("reads an empty stored path as nothing stored", () => {
    // The root is "no collection"; an empty string would mean "a collection
    // named nothing" one layer up.
    window.localStorage.setItem(LAST_COLLECTION_STORAGE_KEY, "");

    expect(readLastCollection()).toBeNull();
  });

  it("returns null when the browser refuses to read", () => {
    vi.stubGlobal("localStorage", HOSTILE_STORAGE);

    expect(readLastCollection()).toBeNull();
  });
});

describe("rememberLastView", () => {
  it("stores the tab the user was on", () => {
    rememberLastView("docs");

    expect(readLastView()).toBe("docs");
  });

  it("says nothing when the browser refuses to store it", () => {
    vi.stubGlobal("localStorage", HOSTILE_STORAGE);

    expect(() => rememberLastView("docs")).not.toThrow();
  });
});

describe("readLastView", () => {
  it("starts at the model grid", () => {
    expect(readLastView()).toBe("models");
  });

  it.each(["unexpected", "multipart"])("opens the grid for an unsupported tab (%s)", (view) => {
    window.localStorage.setItem(LAST_VIEW_STORAGE_KEY, view);

    expect(readLastView()).toBe("models");
  });

  it("falls back to the model grid when the browser refuses to read", () => {
    vi.stubGlobal("localStorage", HOSTILE_STORAGE);

    expect(readLastView()).toBe("models");
  });
});

describe("lastVaultHref", () => {
  it("points at the root when nothing is remembered", () => {
    expect(lastVaultHref()).toBe("/");
  });

  it("carries the remembered collection", () => {
    rememberLastCollection("spoolers");

    expect(lastVaultHref()).toBe("/?c=spoolers");
  });

  it("encodes nested paths containing spaces", () => {
    rememberLastCollection("spoolers/old prints");

    expect(lastVaultHref()).toBe("/?c=spoolers%2Fold%20prints");
  });

  it("carries the documents tab", () => {
    rememberLastView("docs");

    expect(lastVaultHref()).toBe("/?v=docs");
  });

  it("combines both remembered values", () => {
    rememberLastCollection("spoolers");
    rememberLastView("docs");

    expect(lastVaultHref()).toBe("/?c=spoolers&v=docs");
  });

  it("leaves the model grid out of the href", () => {
    // The default needs no parameter, or every vault link carries a redundant
    // one and the two spellings of the same page cache separately.
    rememberLastCollection("spoolers");
    rememberLastView("models");

    expect(lastVaultHref()).toBe("/?c=spoolers");
  });

  it("points at the root when the browser refuses to read", () => {
    vi.stubGlobal("localStorage", HOSTILE_STORAGE);

    expect(lastVaultHref()).toBe("/");
  });

  it("points at the root when storage cannot even be reached", () => {
    withUnavailableStorage("blocked", () => {
      expect(lastVaultHref()).toBe("/");
    });
  });
});

describe("account-scoped Library context", () => {
  it("restores each account's own location after switching accounts", () => {
    rememberLastCollection("Calibration/Boats", 1);
    rememberLastView("docs", 1);
    expect(lastVaultHref(2)).toBe("/");
    rememberLastCollection("Brackets", 2);
    expect(lastVaultHref(2)).toBe("/?c=Brackets");
    expect(lastVaultHref(1)).toBe("/?c=Calibration%2FBoats&v=docs");
  });

  it("does not adopt an unowned collection or view", () => {
    rememberLastCollection("Previous account");
    rememberLastView("docs");
    expect(lastVaultHref(1)).toBe("/");
  });

  it("falls back to Library root when scoped storage is unavailable", () => {
    withUnavailableStorage("blocked", () => {
      expect(() => rememberLastCollection("Calibration/Boats", 1)).not.toThrow();
      expect(() => rememberLastView("docs", 1)).not.toThrow();
      expect(lastVaultHref(1)).toBe("/");
    });
  });
});

describe("useLastVaultHref", () => {
  it("only restores the current verified account", () => {
    localStorage.setItem("printstash.last.collection.1", "Parts");
    localStorage.setItem("printstash.last.view.2", "docs");

    const { rerender } = render(library(adminSession({ verified: false })));
    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "/");
    rerender(library());
    expect(link).toHaveAttribute("href", "/?c=Parts");
    rerender(library(memberSession({ verified: true })));
    expect(link).toHaveAttribute("href", "/?v=docs");
    rerender(library(adminSession({ user: null, verified: true })));
    expect(link).toHaveAttribute("href", "/");
  });

  it("restores the persisted location on remount", () => {
    const { unmount } = render(library());
    act(() => {
      rememberVaultCollection(1, "Parts/Cable Clips");
      rememberVaultView(1, "docs");
    });
    unmount();

    expect(localStorage.getItem("printstash.last.collection.1")).toBe("Parts/Cable Clips");
    expect(localStorage.getItem("printstash.last.view.1")).toBe("docs");
    render(library());
    expect(screen.getByRole("link")).toHaveAttribute("href", "/?c=Parts%2FCable%20Clips&v=docs");
  });

  it("updates the mounted link after same-tab writes", () => {
    render(library());
    const link = screen.getByRole("link");

    act(() => rememberVaultCollection(1, "Parts"));
    expect(link).toHaveAttribute("href", "/?c=Parts");
    act(() => rememberVaultView(1, "docs"));
    expect(link).toHaveAttribute("href", "/?c=Parts&v=docs");
    act(() => discardRejectedVaultCollection(1, "Parts"));
    expect(link).toHaveAttribute("href", "/?v=docs");
  });

  it("ignores an unencodable stored path without losing the tab", () => {
    localStorage.setItem("printstash.last.collection.1", "\uD800");
    localStorage.setItem("printstash.last.view.1", "docs");

    render(library());

    expect(screen.getByRole("link")).toHaveAttribute("href", "/?v=docs");
  });

  it("refreshes the mounted link on a storage event", () => {
    render(library());
    localStorage.setItem("printstash.last.collection.1", "New");

    act(() => {
      window.dispatchEvent(new StorageEvent("storage"));
    });

    expect(screen.getByRole("link")).toHaveAttribute("href", "/?c=New");
  });
});

describe("discardRejectedVaultCollection", () => {
  it("preserves a newer destination after a late rejection", () => {
    rememberVaultCollection(1, "Current");

    discardRejectedVaultCollection(1, "Old");

    expect(localStorage.getItem("printstash.last.collection.1")).toBe("Current");
  });
});

describe("readVaultView", () => {
  it("ignores the legacy view without a verified user", () => {
    localStorage.setItem("printstash.last.view", "docs");

    expect(readVaultView(null)).toBe("models");
  });

  it("tolerates missing browser storage", () => {
    withUnavailableStorage("missing", () => {
      expect(() => rememberVaultView(1, "docs")).not.toThrow();
      expect(() => rememberVaultCollection(1, "Parts")).not.toThrow();
      expect(readVaultView(1)).toBe("models");
      expect(lastVaultHref(1)).toBe("/");
    });
  });
});

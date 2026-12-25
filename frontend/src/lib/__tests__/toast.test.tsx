/*
 * How a failure reaches the user.
 *
 * `toast.error` is handed two different kinds of thing, and they need opposite
 * treatment. A thrown `ApiError` carries a machine code that has to be
 * translated into a sentence somebody can act on. But a dozen call sites pass a
 * literal message they wrote themselves — "Enter a temperature between 0 and
 * 500." — and translating *that* destroys it: free text matches no HTTP envelope
 * and no detail code, so the parser falls back to `unknown` and the user is told
 * the server is unreachable because they typed a letter into a number field.
 *
 * A detail code is a single snake_case token by construction, which is what
 * makes the two separable at all.
 *
 * These render the real `Toaster`, so what is asserted is the text on screen
 * rather than the argument some library function received.
 */

import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/errors";
import { toast, toastCatch, undoLastChange } from "@/lib/toast";
import { clearLogin } from "@/lib/auth-store";
import { renderApp } from "@/test-support/render";

/** Mount the toaster, then raise one error through it. */
function raise(cause: unknown) {
  renderApp(<p>the page</p>);
  act(() => {
    toast.error(cause);
  });
}

const NETWORK_COPY = /Check that PrintStash is running/;

beforeEach(() => {
  // Own Sonner's delayed exit callbacks so they cannot outlive jsdom.
  vi.useFakeTimers({ shouldAdvanceTime: true });
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("toast.persistentError", () => {
  it("stays until it is closed", async () => {
    renderApp(<p>the page</p>);
    act(() => toast.persistentError("The printer may still be running."));
    await screen.findByText("The printer may still be running.");
    await act(async () => vi.advanceTimersByTimeAsync(3_600_000));
    expect(screen.getByText("The printer may still be running.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() =>
      expect(screen.queryByText("The printer may still be running.")).not.toBeInTheDocument(),
    );
  });
});

describe("toast.error", () => {
  describe("a message the app wrote", () => {
    it("shows it as written", async () => {
      // Translating it destroys the only information the user can act on.
      raise("Enter a temperature between 0 and 500.");

      expect(await screen.findByText("Enter a temperature between 0 and 500.")).toBeInTheDocument();
    });

    it("shows a Chinese validation message without spaces as written", async () => {
      raise("名称和文件夹路径为必填项。");

      expect(await screen.findByText("名称和文件夹路径为必填项。")).toBeInTheDocument();
    });

    it("shows a single lowercase word as authored", async () => {
      raise("incomplete");

      expect(await screen.findByText("incomplete")).toBeInTheDocument();
    });

    it("does not replace it with the generic network copy", async () => {
      raise("Name and folder path are required.");

      await screen.findByText("Name and folder path are required.");
      expect(screen.queryByText(NETWORK_COPY)).toBeNull();
    });
  });

  describe("a code the server sent", () => {
    it("translates a bare detail code into a sentence", async () => {
      // Background jobs report a bare code with no HTTP envelope around it.
      raise("model_not_found");

      expect(await screen.findByText("This model no longer exists.")).toBeInTheDocument();
    });

    it("translates an HTTP error envelope passed as a string", async () => {
      raise('HTTP 404: {"detail":"model_not_found"}');

      expect(await screen.findByText("This model no longer exists.")).toBeInTheDocument();
    });

    it("translates a thrown ApiError", async () => {
      raise(new ApiError(404, "model_not_found", "not found"));

      expect(await screen.findByText("This model no longer exists.")).toBeInTheDocument();
    });

    it("shows translated recovery copy for an unavailable library root", async () => {
      // A blank toast is worse than an awkward one: the user learns nothing.
      raise("root_path_missing");

      expect(
        await screen.findByText("The library folder is unavailable. Check its path and mount."),
      ).toBeInTheDocument();
    });

    it("shows the reference of an unexpected server failure", async () => {
      // "It failed" cannot be reported; the reference finds the cause in the server log.
      raise(new ApiError(500, "internal_server_error", "", "3f9a1c2b4d5e"));

      expect(await screen.findByText(/Reference: 3f9a1c2b4d5e/)).toBeInTheDocument();
    });

    it("names a code it has no sentence for", async () => {
      raise("future_error_code");

      expect(await screen.findByText(/Error: future_error_code/)).toBeInTheDocument();
    });
  });

  describe("something else entirely", () => {
    it("uses neutral recovery copy for a thrown non-Error", async () => {
      raise({ nope: true });

      expect(
        await screen.findByText("This request could not be completed. Try again."),
      ).toBeInTheDocument();
      expect(screen.queryByText(NETWORK_COPY)).not.toBeInTheDocument();
    });
  });
});

describe("toast.successAction", () => {
  it("runs the offered action when selected", async () => {
    renderApp(<p>the page</p>);
    const action = vi.fn<() => void>();

    act(() => toast.successAction("Import ready", "Open Model", action));
    fireEvent.click(await screen.findByRole("button", { name: "Open Model" }));

    expect(action).toHaveBeenCalledOnce();
  });
});

describe("toast.success", () => {
  it("shows one confirmation for repeated identical messages", async () => {
    renderApp(<p>the page</p>);
    await act(async () => {
      toast.success("Changes saved");
      toast.success("Changes saved");
      await vi.advanceTimersByTimeAsync(20);
    });

    expect(screen.getAllByText("Changes saved")).toHaveLength(1);
  });

  it("keeps confirmations with different messages", async () => {
    renderApp(<p>the page</p>);
    act(() => {
      toast.success("Changes saved");
      toast.success("Model uploaded");
    });

    expect(await screen.findByText("Changes saved")).toBeInTheDocument();
    expect(await screen.findByText("Model uploaded")).toBeInTheDocument();
  });

  it("automatically removes a plain confirmation within three seconds", async () => {
    vi.useFakeTimers();
    renderApp(<p>the page</p>);
    await act(async () => {
      toast.success("Changes saved");
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(screen.getByText("Changes saved")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2979);
    });
    expect(screen.queryByText("Changes saved")).not.toBeInTheDocument();
  });
});

describe("toast.undo", () => {
  it("invokes undo from the visible notification", async () => {
    renderApp(<p>the page</p>);
    const undo = vi.fn<() => Promise<void>>().mockResolvedValue();

    act(() => toast.undo("Model moved", undo));
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

    await waitFor(() => expect(undo).toHaveBeenCalledOnce());
  });
});
describe("undoLastChange", () => {
  it("expires keyboard undo with its visible notice", async () => {
    vi.useFakeTimers();
    renderApp(<p>Library</p>);
    const undo = vi.fn<() => void>();
    act(() => toast.undo("Moved Model", undo));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6500);
    });
    expect(undoLastChange()).toBe(false);
    expect(undo).not.toHaveBeenCalled();
  });
  it("consumes the visible captured undo once", async () => {
    renderApp(<p>Library</p>);
    const undo = vi.fn<() => void>();
    act(() => toast.undo("Moved Model", undo));
    await screen.findByRole("button", { name: "Undo" });
    expect(undoLastChange()).toBe(true);
    expect(undoLastChange()).toBe(false);
    await waitFor(() => expect(undo).toHaveBeenCalledOnce());
  });
  it("retires an Undo captured by an earlier session", async () => {
    renderApp(<p>Library</p>);
    const undo = vi.fn<() => void>();
    act(() => toast.undo("Moved Model", undo));
    await screen.findByRole("button", { name: "Undo" });
    act(() => clearLogin());
    expect(undoLastChange()).toBe(false);
    expect(undo).not.toHaveBeenCalled();
  });
  it("shows recovery when the current captured Undo fails", async () => {
    renderApp(<p>Library</p>);
    act(() =>
      toast.undo("Moved Model", async () => {
        throw new ApiError(404, "model_not_found", "gone");
      }),
    );
    await screen.findByRole("button", { name: "Undo" });
    undoLastChange();
    expect(await screen.findByText("This model no longer exists.")).toBeVisible();
  });
});
describe("toastCatch", () => {
  it("returns the successful operation result", async () => {
    await expect(toastCatch(Promise.resolve(25))).resolves.toBe(25);
  });
  it("shows recovery guidance for a failed operation", async () => {
    renderApp(<p>the page</p>);

    const result = await toastCatch(Promise.reject(new ApiError(404, "model_not_found", "gone")));

    expect(result).toBeUndefined();
    expect(await screen.findByText("This model no longer exists.")).toBeVisible();
  });
});

describe("a notice with an id", () => {
  it("is replaced by the next notice with the same id", async () => {
    renderApp(<p>the page</p>);
    act(() => {
      toast.info("Still preparing.", undefined, "job:1");
    });
    expect(await screen.findByText("Still preparing.")).toBeVisible();
    act(() => {
      toast.successAction("Ready.", "Open", () => {}, "job:1");
    });
    expect(await screen.findByText("Ready.")).toBeVisible();
    await waitFor(() => expect(screen.queryByText("Still preparing.")).toBeNull());
  });
  it("shows a server fault as a server problem", async () => {
    raise(new ApiError(503, "503", "down"));
    expect(
      await screen.findByText("The server had a problem. Try again in a moment. Error: HTTP 503"),
    ).toBeVisible();
  });
});

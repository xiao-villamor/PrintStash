"use client";

/**
 * Thin toast wrapper over the ``sonner`` library.
 *
 * RULES:
 * - ``toast.error`` for API errors and failures → auto-dismiss after 6 s.
 * - ``toast.success`` for confirmations → one visible copy, auto-dismiss after 2.5 s.
 * - ``toast.warning`` for auth-related nudges → amber, 5 s.
 * - ``toast`` (neutral) for one-off info messages.
 *
 * Centralising imports here means every component picks up ``sonner`` from
 * one place; if we later swap the library we only touch this file.
 */

import { toast as sonner } from "sonner";
import { isAuthoredErrorMessage, userMessage, parseApiError } from "@/lib/errors";
import { uiText } from "./locale";
import { getSessionVersion } from "./session-transport";

type UndoNotice = {
  session: number;
  run: () => void | Promise<void>;
  consumed: boolean;
  id: string | number | null;
};
let undoNotice: UndoNotice | null = null;

function runUndo(notice: UndoNotice): boolean {
  if (notice.consumed || notice.session !== getSessionVersion()) return false;
  notice.consumed = true;
  if (undoNotice === notice) undoNotice = null;
  if (notice.id !== null) sonner.dismiss(notice.id);
  void Promise.resolve()
    .then(() => {
      if (notice.session === getSessionVersion()) return notice.run();
    })
    .catch((error) => {
      if (notice.session === getSessionVersion()) toast.error(error);
    });
  return true;
}

/** The keyboard and visible Undo action consume the same captured command once. */
export function undoLastChange(): boolean {
  return undoNotice !== null && runUndo(undoNotice);
}

// ---------------------------------------------------------------------------
// Typed helpers — prefer these over the raw `toast()` function.
// ---------------------------------------------------------------------------

export const toast = {
  /** Show a red error toast with a description parsed from the thrown value. */
  error(cause: unknown): void {
    // oxlint-disable-next-line anti-slop/no-runtime-typeof -- this error boundary also accepts authored strings.
    if (typeof cause === "string" && isAuthoredErrorMessage(cause)) {
      sonner.error(cause, { duration: 6000 });
      return;
    }
    const msg = userMessage(cause);
    console.debug("PrintStash API error", parseApiError(cause));
    sonner.error(msg, { duration: 6000 });
  },

  persistentError(message: string): void {
    sonner.error(message, { duration: Infinity });
  },

  /** Confirm the operation without adding duplicate messages to the stack. */
  success(message: string): void {
    sonner.success(message, { id: `confirmation:${message}`, duration: 2500 });
  },

  successAction(message: string, label: string, onClick: () => void, id?: string): void {
    sonner.success(message, { id, duration: 10000, action: { label, onClick } });
  },

  dismiss(id: string): void {
    sonner.dismiss(id);
  },

  undo(message: string, onUndo: () => void | Promise<void>): void {
    const notice: UndoNotice = {
      session: getSessionVersion(),
      run: onUndo,
      consumed: false,
      id: null,
    };
    undoNotice = notice;
    const expire = () => {
      if (undoNotice === notice) undoNotice = null;
    };
    notice.id = sonner.success(message, {
      duration: 6000,
      onDismiss: expire,
      onAutoClose: expire,
      action: {
        label: uiText("Undo"),
        onClick: () => {
          runUndo(notice);
        },
      },
    });
  },

  /** Show an amber warning toast. */
  warning(message: string, description?: string): void {
    sonner.warning(message, { description, duration: 5000 });
  },

  /** Show a spinner toast that stays until `dismiss(id)`. */
  progress(message: string, id: string): void {
    sonner.loading(message, { id });
  },

  /** Show a neutral info toast. */
  info(message: string, description?: string, id?: string): void {
    sonner.info(message, { id, description, duration: 4000 });
  },
};

/**
 * Convenience: wraps an async function. On success does nothing; on failure
 * calls `toast.error(e)`.
 *
 * ```ts
 * await toast.catch(deleteModel(id));
 * ```
 */
export async function toastCatch<T>(promise: Promise<T>): Promise<T | undefined> {
  try {
    return await promise;
  } catch (e) {
    toast.error(e);
    return undefined;
  }
}

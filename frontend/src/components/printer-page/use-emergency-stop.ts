import { useEffect, useRef, useState } from "react";

import { emergencyStopPrinter } from "@/lib/api";
import { holdSessionExpiry } from "@/lib/auth-store";
import { parseApiError, type ApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { UseRequireAuthReturn } from "@/lib/use-require-auth";

type EmergencyStop =
  | { kind: "idle" }
  | { kind: "asking" }
  | { kind: "sending" }
  | { kind: "sent" }
  | { kind: "failed"; error: ApiError };

export function emergencyStopFailure() {
  return uiText("Emergency stop not confirmed. The printer may still be running.");
}

/**
 * The emergency stop, from the question to its answer. A confirmed stop is always sent: what
 * this page last heard of the printer, the connection or the access may be out of date, and
 * only the server can refuse. It ends as sent, or as a failure that stays until the operator
 * closes or retries it. It is never repeated on its own. An expired session waits for that
 * too, because signing out would take the failure off the screen. An operator who has left
 * the page is told wherever they are.
 */
export function useEmergencyStop(printerId: number, auth: UseRequireAuthReturn) {
  const [stop, setStop] = useState<EmergencyStop>({ kind: "idle" });
  const sending = useRef(false);
  const onPage = useRef(true);
  const heldSession = useRef<(() => void) | null>(null);

  function releaseSession() {
    heldSession.current?.();
    heldSession.current = null;
  }

  useEffect(() => {
    onPage.current = true;
    return () => {
      onPage.current = false;
      releaseSession();
    };
  }, []);

  async function confirm() {
    if (sending.current) return;
    sending.current = true;
    heldSession.current ??= holdSessionExpiry();
    setStop({ kind: "sending" });
    try {
      await emergencyStopPrinter(printerId);
      setStop({ kind: "sent" });
      releaseSession();
      if (!onPage.current) toast.success(uiText("Emergency stop command sent"));
    } catch (error) {
      setStop({ kind: "failed", error: parseApiError(error) });
      if (!onPage.current) toast.persistentError(emergencyStopFailure());
    } finally {
      sending.current = false;
    }
  }

  return {
    open: stop.kind !== "idle" && stop.kind !== "sent",
    sending: stop.kind === "sending",
    sent: stop.kind === "sent",
    error: stop.kind === "failed" ? stop.error : null,
    inFlight: () => sending.current,
    ask: () => {
      if (auth.isAuthenticated) setStop({ kind: "asking" });
      else auth.showAuthRequiredToast();
    },
    dismiss: () => {
      if (sending.current) return;
      setStop({ kind: "idle" });
      releaseSession();
    },
    confirm,
  };
}

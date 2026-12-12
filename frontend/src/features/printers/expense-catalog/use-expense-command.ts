import { useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { parseApiError } from "@/lib/errors";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

type Submitted<T> = { send: (key: string) => Promise<T>; key: string; session: number };

export function useExpenseCommand<T>(onReceipt: (receipt: T) => void) {
  const inFlight = useRef(false);
  const submitted = useRef<Submitted<T> | null>(null);
  const [uncertain, setUncertain] = useState(false);
  const mutation = useMutation({
    retry: false,
    mutationFn: ({ send, key, session }: Submitted<T>) => {
      requireSessionVersion(session);
      return send(key);
    },
  });
  async function send(command: Submitted<T>) {
    if (inFlight.current) return;
    inFlight.current = true;
    submitted.current = command;
    setUncertain(false);
    try {
      const receipt = await mutation.mutateAsync(command);
      requireSessionVersion(command.session);
      submitted.current = null;
      onReceipt(receipt);
    } catch (error) {
      if (command.session !== getSessionVersion()) {
        submitted.current = null;
        return;
      }
      const { status } = parseApiError(error);
      if (status === 0 || status >= 500) setUncertain(true);
      else submitted.current = null;
    } finally {
      inFlight.current = false;
    }
  }

  return {
    pending: mutation.isPending,
    locked: mutation.isPending || uncertain,
    uncertain,
    error: mutation.error,
    errorUpdatedAt: mutation.submittedAt,
    run(operation: Submitted<T>["send"]) {
      if (submitted.current) return;
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      const key = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
      void send({ send: operation, key, session: getSessionVersion() });
    },
    retry() {
      if (uncertain && submitted.current) void send(submitted.current);
    },
    reset: mutation.reset,
  };
}

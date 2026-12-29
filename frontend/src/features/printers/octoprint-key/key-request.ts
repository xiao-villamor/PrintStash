import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import {
  askOctoPrintForKey,
  forgetOctoPrintKeyRequest,
  readOctoPrintKeySupport,
  waitForOctoPrintKey,
} from "@/lib/api/octoprint-keys";

export type KeyProblem = "refused" | "expired" | "unavailable";
export type KeyRequest =
  | { phase: "idle"; problem: KeyProblem | null }
  | { phase: "waiting" }
  | { phase: "allowed"; id: string };

export interface OctoPrintKey {
  address: string | null;
  supported: boolean;
  request: KeyRequest;
  ask: () => Promise<void>;
  /** Give the request up, so that a key can be typed. */
  drop: () => void;
  /** The printer was saved with the key, which ends the request on the server. */
  used: () => void;
}

interface Exchange {
  controller: AbortController;
  id: string | null;
}

const IDLE: KeyRequest = { phase: "idle", problem: null };

export function octoPrintAddress(typed: string): string | null {
  const url = URL.parse(typed.trim());
  if (!url || !/^https?:$/.test(url.protocol)) return null;
  if (url.username || url.password || url.search || url.hash) return null;
  return typed.trim();
}

function forget(id: string) {
  // The server forgets it by itself after a few minutes.
  forgetOctoPrintKeyRequest(id).catch(() => undefined);
}

async function decided(id: string, signal: AbortSignal) {
  for (;;) {
    const { state } = await waitForOctoPrintKey(id, signal);
    if (state !== "waiting") return state;
  }
}

/** One key request for `typed`. It ends when the address changes or the caller unmounts. */
export function useOctoPrintKey(typed: string | null): OctoPrintKey {
  const address = typed === null ? null : octoPrintAddress(typed);
  const support = useQuery({
    queryKey: ["octoprint-key-support", address],
    queryFn: () => readOctoPrintKeySupport(address ?? ""),
    enabled: address !== null,
    retry: false,
    staleTime: 30_000,
  });
  const [shown, setShown] = useState({ address, request: IDLE });
  const exchange = useRef<Exchange | null>(null);

  function end() {
    const held = exchange.current;
    exchange.current = null;
    if (!held) return;
    held.controller.abort();
    if (held.id) forget(held.id);
  }

  useEffect(() => end, [address]);

  async function ask() {
    if (address === null) return;
    end();
    const own: Exchange = { controller: new AbortController(), id: null };
    const { signal } = own.controller;
    exchange.current = own;
    setShown({ address, request: { phase: "waiting" } });
    try {
      const { id } = await askOctoPrintForKey(address);
      if (signal.aborted) {
        forget(id);
        return;
      }
      own.id = id;
      const state = await decided(id, signal);
      if (state === "allowed") {
        setShown({ address, request: { phase: "allowed", id } });
        return;
      }
      exchange.current = null;
      setShown({ address, request: { phase: "idle", problem: state } });
    } catch {
      if (signal.aborted) return;
      end();
      setShown({ address, request: { phase: "idle", problem: "unavailable" } });
    }
  }

  return {
    address,
    supported: support.data?.supported ?? false,
    request: shown.address === address ? shown.request : IDLE,
    ask,
    drop: () => {
      end();
      setShown({ address, request: IDLE });
    },
    used: () => {
      exchange.current = null;
    },
  };
}

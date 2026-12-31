import { useEffect, useRef, useState } from "react";

import {
  FLEET_LIVE_REFRESH_MS,
  PRINTER_JOBS_STALE_MS,
  printerKeys,
  type usePrinterResources,
} from "@/features/printers/queries";
import { activePrintState } from "@/features/printers/telemetry";
import { openPrinterWS } from "@/lib/api";
import { isLoggedIn, onAuthChange } from "@/lib/auth-store";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { PrinterSnapshot } from "@/types";
import {
  isSnapshotSection,
  mergeSnapshot,
  printChanged,
  type PrintStats,
} from "./printer-snapshot";
import type { PrinterTelemetry } from "./use-printer-telemetry";

const RECONNECT_MIN_MS = 3_000;
const RECONNECT_MAX_MS = 30_000;
const SILENCE_MS = 15_000;

function abandon(socket: WebSocket) {
  socket.onopen = null;
  socket.onclose = null;
  socket.onmessage = null;
  socket.onerror = null;
  socket.close();
}

function watchSilence(onSilence: () => void) {
  let timer: ReturnType<typeof setTimeout> | null = null;
  const stop = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
  return {
    stop,
    heard: (type: string) => {
      if (timer === null && type !== "alive") return;
      stop();
      timer = setTimeout(onSilence, SILENCE_MS);
    },
  };
}

function followJobs(printerId: number, refresh: ReturnType<typeof usePrinterResources>["refresh"]) {
  let lastRead = 0;
  return (previous: PrintStats | undefined, stats: PrintStats) => {
    const interval = activePrintState(stats.state) ? FLEET_LIVE_REFRESH_MS : PRINTER_JOBS_STALE_MS;
    const elapsed = performance.now();
    const changed = previous !== undefined && printChanged(previous, stats);
    if (!previous || changed || elapsed - lastRead >= interval) {
      lastRead = elapsed;
      void refresh(printerKeys.jobs(printerId));
    }
    if (changed) void refresh(printerKeys.detail(printerId));
  };
}

/**
 * The printer's live socket, and the lifetime of everything asked of this printer.
 *
 * A lost socket or a failed ticket request is a transient outage (a server restart, a proxy
 * drop, the laptop waking up): it retries quickly after a blip and backs off during a long
 * one, while the header says Reconnecting. Only a refusal is final. Malformed frames are
 * ignored.
 *
 * A dead link often closes nothing, and its last frame would pass for the present. The
 * server says `alive` every few seconds, so a silence is a lost socket. So is a browser
 * that reports it went offline.
 *
 * Some providers repeat the whole print state on every heater tick. A transition rereads the
 * jobs at once; unchanged reports are bounded by the fleet cadence or idle history freshness.
 *
 * A request made through `beginRequest` belongs to the connection it was made under: once
 * the account, the access or the page goes, its answer has nobody to report to and its
 * follow-up must not be sent.
 */
export function usePrinterConnection(
  printerId: number,
  {
    accessDenied,
    refresh,
    refreshAll,
  }: Pick<ReturnType<typeof usePrinterResources>, "accessDenied" | "refresh" | "refreshAll">,
  { report, serverAlive, disconnect: disconnectTelemetry, forgetHeaters }: PrinterTelemetry,
) {
  const [error, setError] = useState<string | null>(null);
  const lifetime = useRef(0);
  const requests = useRef(new AbortController());

  useEffect(() => {
    let disposed = false;
    let generation = 0;
    let socket: WebSocket | null = null;
    let controller: AbortController | null = null;
    let reconnect: ReturnType<typeof setTimeout> | null = null;
    const silence = watchSilence(lose);
    let opened = false;
    let failures = 0;
    let latest: PrinterSnapshot = {};
    const jobs = followJobs(printerId, refresh);

    function release() {
      silence.stop();
      const previous = socket;
      socket = null;
      if (previous) abandon(previous);
    }

    function retire() {
      generation += 1;
      lifetime.current += 1;
      requests.current.abort();
      requests.current = new AbortController();
      controller?.abort();
      controller = null;
      if (reconnect !== null) clearTimeout(reconnect);
      reconnect = null;
      release();
    }

    function scheduleReconnect() {
      const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_MIN_MS * 2 ** failures);
      failures += 1;
      reconnect = setTimeout(() => {
        reconnect = null;
        void connect();
      }, delay);
    }

    function disconnect(state: "lost" | "offline") {
      latest = {};
      disconnectTelemetry(state);
    }

    function lose() {
      if (!socket) return;
      release();
      disconnect("lost");
      scheduleReconnect();
    }

    async function connect() {
      if (disposed || accessDenied || !isLoggedIn()) return;
      const version = generation;
      const ticket = new AbortController();
      controller = ticket;
      try {
        const ws = await openPrinterWS(printerId, ticket.signal);
        if (disposed || version !== generation) {
          ws.close();
          return;
        }
        controller = null;
        socket = ws;
        const current = () => !disposed && version === generation && socket === ws;
        ws.onopen = () => {
          if (!current()) return;
          failures = 0;
          setError(null);
          if (opened) void refreshAll();
          opened = true;
        };
        ws.onclose = () => {
          if (current()) lose();
        };
        ws.onerror = () => {};
        ws.onmessage = (ev) => {
          if (!current()) return;
          try {
            const msg = JSON.parse(ev.data);
            silence.heard(msg.type);
            if (msg.type === "alive") {
              serverAlive();
              return;
            }
            if (msg.type === "offline") {
              disconnect("offline");
              return;
            }
            if (msg.type !== "snapshot" && msg.type !== "update") return;
            if (!isSnapshotSection(msg.data)) return;
            const data: PrinterSnapshot = msg.data;
            const age = Number.isFinite(msg.age_s) ? Math.max(0, msg.age_s) : 0;
            const at = Date.now() - age * 1000;
            const previous = latest.print_stats;
            latest = msg.type === "snapshot" ? data : mergeSnapshot(latest, data);
            report({ snapshot: latest, reported: data, full: msg.type === "snapshot", at });
            const stats = latest.print_stats;
            if (data.print_stats && stats?.state) jobs(previous, stats);
          } catch {
            return;
          }
        };
      } catch (e) {
        if (disposed || version !== generation) return;
        controller = null;
        const { status } = parseApiError(e);
        if (status === 401 || status === 403 || status === 404) {
          setError(
            uiText("WS error: {value1}", { value1: String(e instanceof Error ? e.message : e) }),
          );
          return;
        }
        disconnect("lost");
        scheduleReconnect();
      }
    }

    retire();
    void connect();
    const stopAuth = onAuthChange(() => {
      retire();
      disconnect("lost");
      forgetHeaters();
      setError(null);
      if (isLoggedIn()) void connect();
    });
    window.addEventListener("offline", lose);
    return () => {
      disposed = true;
      window.removeEventListener("offline", lose);
      stopAuth();
      retire();
      disconnect("lost");
    };
  }, [
    accessDenied,
    printerId,
    refresh,
    refreshAll,
    report,
    serverAlive,
    disconnectTelemetry,
    forgetHeaters,
  ]);

  return {
    error,
    clearError: () => setError(null),
    beginRequest: () => {
      const version = lifetime.current;
      return {
        signal: requests.current.signal,
        isCurrent: () => version === lifetime.current,
      };
    },
  };
}

export type PrinterConnection = ReturnType<typeof usePrinterConnection>;

"use client";

/**
 * The events socket: one shared connection per tab that tells the UI when
 * background work changed, so views refetch instead of polling blind.
 *
 * A notice carries ids and a hint, never data a reader needs authorization for;
 * a listener refetches through the authorized endpoints. Delivery is best
 * effort: a notice can be dropped, and after any reconnect the server sends
 * `resync`, which means "refetch whatever you show".
 *
 * Channels are implicit for the user's own Jobs (and, for administrators, every
 * Job); a view that shows a Model follows `model:<id>` to hear about its
 * derivatives, and the server acknowledges each channel it accepts with
 * `subscribed`.
 */

import { createEventsTicket } from "@/lib/api/work";
import { isLoggedIn, onAuthChange } from "@/lib/auth-store";
import { isConnectionFailure } from "@/lib/errors";
import { withSessionRequest } from "@/lib/session-transport";
import { getWsUrl } from "@/lib/api/request";
import type { DerivativeState, JobState } from "@/types";

export type EventNotice =
  | { type: "resync" }
  | { type: "answered" }
  | { type: "derivative_policy" }
  | { type: "telemetry"; printer_id: number }
  | { type: "analytics_changed" }
  | { type: "analytics_insights_changed" }
  // `revision` is present on Model channels only: the Model's derivative
  // revision when the subscription took effect (`ModelRead.derivatives_revision`).
  | { type: "subscribed"; channel: string; revision?: string }
  | {
      type: "job";
      job_id: string;
      kind: string;
      state: JobState;
      progress: number | null;
      task_visible: boolean;
    }
  | { type: "model"; model_id: number }
  | {
      type: "derivative";
      model_id: number;
      file_id: number;
      kind: string;
      state: DerivativeState;
    };

export type EventListener = (notice: EventNotice) => void;

/** The subset of `WebSocket` the client uses, so tests can drive a fake. */
export interface EventSocket {
  onopen: (() => void) | null;
  onclose: (() => void) | null;
  onmessage: ((event: { data: string }) => void) | null;
  send(data: string): void;
  close(): void;
}

export type EventSocketFactory = (signal: AbortSignal) => Promise<EventSocket>;

const RECONNECT_MIN_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;
const UNREACHABLE_RECONNECT_MAX_MS = 10_000;
const IDLE_CLOSE_MS = 10_000;

async function openEventSocket(signal: AbortSignal): Promise<EventSocket> {
  let closeOpened = () => {};
  try {
    return await withSessionRequest(async (request) => {
      const { ticket } = await createEventsTicket(request.signal);
      request.assertCurrent();
      const ws = new WebSocket(getWsUrl(`/api/v1/events/ws?ticket=${encodeURIComponent(ticket)}`));
      closeOpened = () => ws.close();
      const adapter: EventSocket = {
        onopen: null,
        onclose: null,
        onmessage: null,
        send: (data) => ws.send(data),
        close: () => {
          ws.onopen = null;
          ws.onclose = null;
          ws.onmessage = null;
          ws.close();
        },
      };
      ws.onopen = () => adapter.onopen?.();
      ws.onclose = () => adapter.onclose?.();
      // The server only sends text frames.
      ws.onmessage = (event) => adapter.onmessage?.({ data: String(event.data) });
      return adapter;
    }, signal);
  } catch (error) {
    closeOpened();
    throw error;
  }
}

let socketFactory: EventSocketFactory = openEventSocket;
const listeners = new Set<EventListener>();
const followed = new Map<string, number>();
let socket: EventSocket | null = null;
let open = false;
let connecting = false;
let generation = 0;
let ticketController: AbortController | null = null;
let stopAuth: (() => void) | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let idleTimer: ReturnType<typeof setTimeout> | null = null;
// A notice arrived while nobody listened; the next listener is owed a resync.
let missed = false;
let failures = 0;

/** Point the client at a different socket (tests); resets any live connection. */
export function setEventSocketFactory(factory: EventSocketFactory): void {
  disconnect();
  socketFactory = factory;
  failures = 0;
  void connect();
}

/** Whether notices can currently arrive; polling remains a recovery path. */
export function isEventSocketOpen(): boolean {
  return open;
}

function isBrowser(): boolean {
  return "window" in globalThis;
}

function deliver(notice: EventNotice, current: () => boolean): void {
  for (const listener of listeners) {
    if (!current()) return;
    listener(notice);
  }
}

function parse(data: string): EventNotice | null {
  try {
    // The server writes every frame from `app/modules/work/events.py`; a frame
    // with an unknown type (a newer server) is ignored rather than guessed at.
    const notice: EventNotice = JSON.parse(data);
    return notice.type === "resync" ||
      notice.type === "derivative_policy" ||
      notice.type === "telemetry" ||
      notice.type === "analytics_changed" ||
      notice.type === "analytics_insights_changed" ||
      notice.type === "subscribed" ||
      notice.type === "job" ||
      notice.type === "model" ||
      notice.type === "derivative"
      ? notice
      : null;
  } catch {
    return null;
  }
}

function send(message: { subscribe: string } | { unsubscribe: string }): void {
  if (socket && open) socket.send(JSON.stringify(message));
}

function scheduleReconnect(longestMs = RECONNECT_MAX_MS): void {
  if (reconnectTimer !== null || listeners.size === 0 || !isLoggedIn()) return;
  const delay = Math.min(longestMs, RECONNECT_MIN_MS * 2 ** failures);
  failures += 1;
  reconnectTimer = setTimeout(
    () => {
      reconnectTimer = null;
      if (!document.hidden) void connect();
    },
    delay * (1 - Math.random() / 2),
  );
}

function clearReconnect(): void {
  if (reconnectTimer !== null) clearTimeout(reconnectTimer);
  reconnectTimer = null;
}

function reconnectSoon(): void {
  if (socket || connecting || document.hidden) return;
  clearReconnect();
  failures = 0;
  scheduleReconnect();
}

async function connect(): Promise<void> {
  if (socket || connecting || listeners.size === 0 || !isBrowser() || !isLoggedIn()) return;
  const version = generation;
  const controller = new AbortController();
  ticketController = controller;
  connecting = true;
  let next: EventSocket;
  try {
    next = await socketFactory(controller.signal);
  } catch (error) {
    if (version !== generation) return;
    ticketController = null;
    connecting = false;
    scheduleReconnect(isConnectionFailure(error) ? UNREACHABLE_RECONNECT_MAX_MS : undefined);
    return;
  }
  if (version !== generation) {
    next.close();
    return;
  }
  ticketController = null;
  connecting = false;
  socket = next;
  const current = () => version === generation && socket === next;
  next.onopen = () => {
    if (!current()) return;
    open = true;
    failures = 0;
    for (const channel of followed.keys()) send({ subscribe: channel });
  };
  next.onmessage = (event) => {
    if (!current()) return;
    const notice = parse(event.data);
    if (!notice) return;
    if (listeners.size === 0) missed = true;
    else deliver(notice, current);
  };
  next.onclose = () => {
    if (!current()) return;
    next.onopen = null;
    next.onclose = null;
    next.onmessage = null;
    const refused = !open;
    socket = null;
    open = false;
    scheduleReconnect();
    if (refused) deliver({ type: "answered" }, () => version === generation);
  };
}

function cancelIdleClose(): void {
  if (idleTimer === null) return;
  clearTimeout(idleTimer);
  idleTimer = null;
}

/** Stop listening for session changes and drop the connection. */
function retire(): void {
  disconnect();
  stopAuth?.();
  stopAuth = null;
  window.removeEventListener("online", reconnectSoon);
  document.removeEventListener("visibilitychange", reconnectSoon);
}

function disconnect(): void {
  generation += 1;
  cancelIdleClose();
  missed = false;
  ticketController?.abort();
  ticketController = null;
  connecting = false;
  clearReconnect();
  const current = socket;
  socket = null;
  open = false;
  if (current) {
    current.onopen = null;
    current.onclose = null;
    current.onmessage = null;
    current.close();
  }
}

/**
 * Hear every notice this tab receives. The socket lives while anyone listens
 * and for `IDLE_CLOSE_MS` after the last listener leaves, so one view handing
 * over to the next (a route change) keeps the connection instead of paying for
 * a ticket, a handshake and the server's `resync`. A notice that arrived in
 * such a gap reached nobody, so the next listener hears a `resync` for it.
 */
export function subscribeEvents(listener: EventListener): () => void {
  if (!isBrowser()) return () => {};
  cancelIdleClose();
  listeners.add(listener);
  if (missed) {
    missed = false;
    const version = generation;
    queueMicrotask(() => deliver({ type: "resync" }, () => version === generation));
  }
  stopAuth ??= onAuthChange(() => {
    if (listeners.size === 0) {
      retire();
      return;
    }
    disconnect();
    failures = 0;
    void connect();
  });
  window.addEventListener("online", reconnectSoon);
  document.addEventListener("visibilitychange", reconnectSoon);
  void connect();
  let active = true;
  return () => {
    if (!active) return;
    active = false;
    listeners.delete(listener);
    if (listeners.size > 0) return;
    // Only an established connection is worth keeping; a pending ticket or a
    // reconnect timer has nothing to hand over.
    if (socket === null) retire();
    else idleTimer = setTimeout(retire, IDLE_CLOSE_MS);
  };
}

export function whenServerReturns(resume: () => void): () => void {
  const stop = subscribeEvents((notice) => {
    if (notice.type !== "resync" && notice.type !== "answered") return;
    stop();
    resume();
  });
  if (socket && open) {
    const doubted = socket;
    doubted.onclose?.();
    doubted.close();
  }
  return stop;
}

/**
 * Hear about one Model's derivatives (a placeholder becoming a thumbnail), a
 * change to the Model that no reader made (a print marking its revision), every
 * `resync`, and the server's `subscribed` acknowledgement of this Model's
 * channel: a derivative that settled before the subscription took effect was
 * announced to nobody, so a follower refetches on that acknowledgement unless
 * it already holds the revision the acknowledgement names. The server checks
 * the viewer may see the Model.
 */
export function followModel(modelId: number, listener: EventListener): () => void {
  const channel = `model:${modelId}`;
  const filtered: EventListener = (notice) => {
    if (
      notice.type === "resync" ||
      notice.type === "derivative_policy" ||
      (notice.type === "subscribed" && notice.channel === channel) ||
      ((notice.type === "derivative" || notice.type === "model") && notice.model_id === modelId)
    )
      listener(notice);
  };
  return followChannel(channel, filtered);
}

export function followPrinterTelemetry(printerId: number, listener: EventListener): () => void {
  const channel = `telemetry:printer:${printerId}`;
  return followChannel(channel, (notice) => {
    if (
      notice.type === "resync" ||
      (notice.type === "subscribed" && notice.channel === channel) ||
      (notice.type === "telemetry" && notice.printer_id === printerId)
    )
      listener(notice);
  });
}

export function followAnalytics(listener: EventListener): () => void {
  return followChannel("analytics:changed", (notice) => {
    if (notice.type === "resync" || notice.type === "analytics_changed") listener(notice);
  });
}

export function followAnalyticsInsights(listener: EventListener): () => void {
  const channel = "analytics:insights";
  return followChannel(channel, (notice) => {
    if (
      notice.type === "resync" ||
      notice.type === "analytics_insights_changed" ||
      (notice.type === "subscribed" && notice.channel === channel)
    )
      listener(notice);
  });
}

function followChannel(channel: string, listener: EventListener): () => void {
  const unsubscribe = subscribeEvents(listener);
  const count = followed.get(channel) ?? 0;
  followed.set(channel, count + 1);
  if (count === 0) send({ subscribe: channel });
  let active = true;
  return () => {
    if (!active) return;
    active = false;
    unsubscribe();
    const remaining = (followed.get(channel) ?? 1) - 1;
    if (remaining > 0) {
      followed.set(channel, remaining);
      return;
    }
    followed.delete(channel);
    send({ unsubscribe: channel });
  };
}

/** The browsers paired with this account; a pairing code is never cached. */
import { useEffect, useRef } from "react";
import { queryOptions, useQueryClient } from "@tanstack/react-query";
import * as browserApi from "@/lib/api/browser-pairings";
import { ApiError, parseApiError } from "@/lib/errors";
import { onAuthChange } from "@/lib/auth-store";
import { requireSessionVersion } from "@/lib/session-transport";
import type { BrowserDeviceRead } from "@/types";
import type { EditingBase } from "@/types/editing";

export type BrowserPairingsTransport = typeof browserApi;
export const browserDevicesKey = ["browser-devices"] as const;

export function browserDevicesOptions(api: BrowserPairingsTransport = browserApi) {
  return queryOptions({
    queryKey: browserDevicesKey,
    queryFn: ({ signal }) => api.listBrowserDevices({ signal }),
    retry: false,
  });
}

export function useBrowserDeviceCommands(api: BrowserPairingsTransport = browserApi) {
  const client = useQueryClient();
  const live = useRef(true);
  const active = useRef<AbortController | null>(null);
  useEffect(() => {
    live.current = true;
    const release = onAuthChange(() => {
      active.current?.abort();
      active.current = null;
    });
    return () => {
      live.current = false;
      active.current?.abort();
      active.current = null;
      release();
    };
  }, []);

  // A pairing code is a secret, so it stays out of the mutation history, and an answer
  // that arrives after the page is gone is dropped.
  async function run<T>(
    session: number,
    operation: (signal: AbortSignal, current: () => void) => Promise<T>,
  ): Promise<T> {
    requireSessionVersion(session);
    if (!live.current) throw new DOMException("Browser settings disposed", "AbortError");
    if (active.current) throw new Error("Browser command already pending");
    const request = new AbortController();
    active.current = request;
    const current = () => {
      requireSessionVersion(session);
      request.signal.throwIfAborted();
    };
    try {
      await client.cancelQueries({ queryKey: browserDevicesKey });
      current();
      const result = await operation(request.signal, current);
      current();
      return result;
    } catch (error) {
      current();
      if ([401, 403, 404].includes(parseApiError(error).status))
        await client.invalidateQueries({ queryKey: browserDevicesKey });
      throw error;
    } finally {
      if (active.current === request) active.current = null;
    }
  }
  return {
    pair: (session: number) => run(session, (signal) => api.createBrowserPairing({ signal })),
    rename: (id: number, name: string, base: EditingBase, session: number) =>
      run(session, async (signal, current) => {
        const result = await api.renameBrowserDevice(id, { name }, { base, signal });
        current();
        await client.cancelQueries({ queryKey: browserDevicesKey });
        current();
        client.setQueryData<BrowserDeviceRead[]>(browserDevicesKey, (rows) =>
          rows?.map((row) =>
            row.id === result.id &&
            !(row.edit_epoch === result.edit_epoch && row.edit_version > result.edit_version)
              ? result
              : row,
          ),
        );
        return result;
      }),
    reviewDevice: (id: number, session: number) =>
      run(session, async (signal, current) => {
        const rows = await api.listBrowserDevices({ signal });
        current();
        const snapshot = rows.find((row) => row.id === id);
        if (!snapshot)
          throw new ApiError(404, "browser_device_not_found", "browser_device_not_found");
        return snapshot;
      }),
    revoke: (id: number, session: number) =>
      run(session, async (signal, current) => {
        await api.revokeBrowserDevice(id, { signal });
        current();
        await client.invalidateQueries({ queryKey: browserDevicesKey });
      }),
  };
}

/** Materials confirms inventory against the current session and provider settings. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { storeLogin } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { ErrorState } from "@/components/ui/error-state";
import { listSpools } from "@/lib/api/spoolman";
import { useI18n } from "@/lib/i18n";
import { useSpoolmanStatus, useSpools } from "@/lib/queries";
import { useSpoolmanCommands } from "@/lib/queries/settings-spoolman";
import { queryKeys } from "@/lib/query-client";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";
import type { SpoolRead } from "@/types";
import type { Inventory } from "@/types/inventory";
import MaterialsPage from "@/pages/materials";
import { aLocalSpool, aSpool, aSpoolmanStatus, aVaultConfig } from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
} from "@/test-support/render";

const statusPath = "/api/v1/spoolman";
const spoolPath = `${statusPath}/spools`;
const spoolmanSource: Inventory = { source: "spoolman", spools: [] };
const timeout = json(
  { detail: { code: "spoolman_unavailable", reason: "timeout", http_status: null } },
  503,
);
const unreachable = json(
  { detail: { code: "spoolman_unavailable", reason: "unreachable", http_status: null } },
  503,
);

function renderMaterials(options: RenderAppOptions = {}) {
  return renderApp(<MaterialsPage />, {
    at: "/materials",
    auth: adminSession({ verified: true }),
    ...options,
    seed: [[["inventory", "stock"], spoolmanSource], ...(options.seed ?? [])],
    routes: {
      "GET /api/v1/inventory": json(spoolmanSource),
      [`GET ${statusPath}`]: json(aSpoolmanStatus()),
      [`GET ${spoolPath}`]: json([aSpool()]),
      ...options.routes,
    },
  });
}

function PrepareStock({ localizedRetry = false }: { localizedRetry?: boolean }) {
  const { t } = useI18n();
  const status = useSpoolmanStatus();
  const stock = useSpools({ enabled: status.data?.enabled ?? false });
  return (
    <>
      <ul aria-label="Prepare stock">
        {stock.data?.map(({ id, location }) => (
          <li key={id}>{location}</li>
        ))}
      </ul>
      {stock.isError &&
        (localizedRetry ? (
          <ErrorState
            title="Couldn't load picker stock"
            message={spoolmanErrorMessage(stock.error)}
            retryLabel={t("Retry")}
            onRetry={() => void stock.refetch()}
            retrying={stock.isFetching}
          />
        ) : (
          <p role="status">Couldn't load picker stock</p>
        ))}
      <button type="button" onClick={() => void stock.refetch()}>
        Retry picker
      </button>
    </>
  );
}

function RefreshPickerSettings({ source }: { source?: "refresh" | "adopt" | "save" }) {
  const status = useSpoolmanStatus();
  const commands = useSpoolmanCommands(true);
  return (
    <button
      type="button"
      onClick={() => {
        const session = getSessionVersion();
        if (source === "adopt") void commands.adopt(session);
        else if (source === "save" && status.data)
          void commands.save({ base_url: "http://replacement.test" }, status.data, session);
        else void status.refetch();
      }}
    >
      Refresh picker settings
    </button>
  );
}

function pickerStock() {
  return within(screen.getByRole("list", { name: "Prepare stock" }));
}

function refreshButton() {
  return screen.getByRole("button", { name: "Refresh" });
}

async function startOverlappingPickerRead() {
  const inventory = Promise.withResolvers<Response>();
  const picker = Promise.withResolvers<Response>();
  const started = Promise.withResolvers<AbortSignal>();
  const app = renderMaterials({
    seed: [
      [queryKeys.spoolmanStatus, aSpoolmanStatus()],
      [queryKeys.spools, [aSpool({ location: "Old shelf" })]],
    ],
    routes: {
      [`GET ${spoolPath}`]: (_url, init) => {
        if (new Headers(init?.headers).has("If-Match")) return inventory.promise;
        if (!init?.signal) throw new Error("Missing picker signal");
        started.resolve(init.signal);
        return picker.promise;
      },
    },
  });
  app.rerender(
    <>
      <PrepareStock />
      <MaterialsPage />
    </>,
  );
  expect(pickerStock().getByText("Old shelf")).toBeVisible();
  await waitFor(() =>
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1),
  );
  await userEvent.click(screen.getByRole("button", { name: "Retry picker" }));
  return { app, inventory, picker, signal: await started.promise };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("Ordinary picker stock", () => {
  const replacement = aSpoolmanStatus({ edit_version: 2, base_url: "http://replacement.test" });

  it.each(["refresh", "adopt", "save"] as const)(
    "retires warm stock when %s publishes a settings revision",
    async (source) => {
      const current = Promise.withResolvers<Response>();
      const app = renderMaterials({
        seed: [
          [queryKeys.spoolmanStatus, aSpoolmanStatus()],
          [queryKeys.spools, [aSpool({ location: "Old shelf" })]],
        ],
        routes: {
          [`GET ${statusPath}`]: json(replacement),
          [`PUT ${statusPath}`]: json(replacement),
          [`GET ${spoolPath}`]: () => current.promise,
        },
      });
      app.rerender(
        <>
          <RefreshPickerSettings source={source} />
          <PrepareStock />
        </>,
      );
      expect(pickerStock().getByText("Old shelf")).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: "Refresh picker settings" }));
      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.spoolmanStatus)).toEqual(replacement),
      );
      expect(pickerStock().queryByText("Old shelf")).toBeNull();
      current.resolve(json([aSpool({ location: "Replacement shelf" })]));
      expect(await pickerStock().findByText("Replacement shelf")).toBeVisible();
    },
  );

  it.each([0, 2])("cancels the old list with %i picker observers", async (observers) => {
    const old = Promise.withResolvers<Response>();
    const started = Promise.withResolvers<AbortSignal>();
    const app = renderMaterials({
      seed: [
        [queryKeys.spoolmanStatus, aSpoolmanStatus()],
        [queryKeys.spools, [aSpool({ location: "Old shelf" })]],
      ],
      routes: {
        [`GET ${statusPath}`]: json(replacement),
        [`GET ${spoolPath}`]: (_url, init) => {
          if (!init?.signal) throw new Error("Missing picker signal");
          started.resolve(init.signal);
          return old.promise;
        },
      },
    });
    app.rerender(
      <>
        <RefreshPickerSettings />
        {observers > 0 && <PrepareStock />}
        {observers > 1 && <PrepareStock />}
      </>,
    );
    const oldRead =
      observers === 0
        ? app.client
            .fetchQuery({
              queryKey: queryKeys.spools,
              staleTime: 0,
              queryFn: ({ signal }) => listSpools(false, { signal }),
            })
            .catch(() => undefined)
        : userEvent.click(screen.getAllByRole("button", { name: "Retry picker" })[0]);
    if (observers > 0) await oldRead;
    const signal = await started.promise;
    const newRows = [aSpool({ location: "Replacement shelf" })];
    app.route({ [`GET ${spoolPath}`]: json(newRows) });

    await userEvent.click(screen.getByRole("button", { name: "Refresh picker settings" }));
    await waitFor(() =>
      expect(app.client.getQueryData(queryKeys.spoolmanStatus)).toEqual(replacement),
    );
    await act(async () => {
      old.resolve(json([aSpool({ location: "Late old shelf" })]));
      await oldRead;
    });

    expect(signal.aborted).toBe(true);
    expect(screen.queryAllByText("Late old shelf")).toHaveLength(0);
    await waitFor(() =>
      expect(app.client.getQueryData(queryKeys.spools)).toEqual(
        observers > 0 ? newRows : undefined,
      ),
    );
    expect(screen.queryAllByText("Replacement shelf")).toHaveLength(observers);
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(
      observers > 0 ? 2 : 1,
    );
  });

  it("requests one replacement list per settings revision", async () => {
    const app = renderMaterials({
      seed: [
        [queryKeys.spoolmanStatus, aSpoolmanStatus()],
        [queryKeys.spools, [aSpool({ location: "Old shelf" })]],
      ],
      routes: {
        [`GET ${statusPath}`]: json(replacement),
        [`GET ${spoolPath}`]: json([aSpool({ location: "Replacement shelf" })]),
      },
    });
    app.rerender(
      <>
        <RefreshPickerSettings />
        <PrepareStock />
      </>,
    );
    const refresh = screen.getByRole("button", { name: "Refresh picker settings" });
    await userEvent.click(refresh);
    expect(await pickerStock().findByText("Replacement shelf")).toBeVisible();
    await userEvent.click(refresh);
    await waitFor(() =>
      expect(app.client.getQueryState(queryKeys.spoolmanStatus)?.fetchStatus).toBe("idle"),
    );
    expect(pickerStock().getByText("Replacement shelf")).toBeVisible();
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1);
  });

  it("expires an open picker five minutes after the list succeeds", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    vi.setSystemTime(new Date("2026-10-04T10:00:00Z"));
    const pending = Promise.withResolvers<Response>();
    const app = renderMaterials({
      seed: [[queryKeys.spoolmanStatus, aSpoolmanStatus()]],
      routes: { [`GET ${spoolPath}`]: () => pending.promise },
    });
    app.rerender(<PrepareStock />);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    await act(async () => pending.resolve(json([aSpool({ location: "Original shelf" })])));
    await act(() => vi.advanceTimersByTimeAsync(5 * 60_000 - 1));
    expect(pickerStock().getByText("Original shelf")).toBeVisible();

    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(pickerStock().queryByText("Original shelf")).toBeNull();
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1);
  });

  it("recovers expired stock through the localized Retry action", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    vi.setSystemTime(new Date("2026-10-04T10:00:00Z"));
    const app = renderMaterials({
      locale: "es",
      seed: [
        [queryKeys.spoolmanStatus, aSpoolmanStatus()],
        [queryKeys.spools, [aSpool({ location: "Original shelf" })]],
      ],
      routes: { [`GET ${spoolPath}`]: json([aSpool({ location: "Fresh shelf" })]) },
    });
    app.rerender(<PrepareStock localizedRetry />);
    await act(() => vi.advanceTimersByTimeAsync(5 * 60_000));
    expect(screen.getByText("Sin actualizar")).toBeVisible();
    const retry = screen.getByRole("button", { name: "Reintentar" });
    expect(retry).toBeEnabled();
    fireEvent.click(retry);
    await act(() => vi.advanceTimersByTimeAsync(5));
    expect(pickerStock().getByText("Fresh shelf")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(4 * 60_000));
    expect(pickerStock().getByText("Fresh shelf")).toBeVisible();
  });
});

describe("Inventory source", () => {
  function renderFirstRead(inventory: Inventory) {
    return renderApp(<MaterialsPage />, {
      at: "/materials",
      auth: adminSession({ verified: true }),
      routes: { "GET /api/v1/inventory": json(inventory) },
    });
  }

  it("keeps the spools itself without asking Spoolman", async () => {
    const app = renderFirstRead({ source: "local", spools: [aLocalSpool()] });

    expect(await screen.findByRole("row", { name: /Ocean PLA/ })).toBeVisible();
    expect(app.requests().filter(({ url }) => url.startsWith(statusPath))).toEqual([]);
  });

  it("offers both inventories to an installation that has chosen none", async () => {
    renderFirstRead({ source: "unconfigured", spools: [] });

    expect(await screen.findByRole("button", { name: "Add spool" })).toBeVisible();
    expect(screen.getByText(/you can’t switch to Spoolman later/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Connect Spoolman" })).toHaveAttribute(
      "href",
      "/settings?section=spoolman",
    );
  });

  it("offers no local spool while Spoolman keeps the inventory", async () => {
    renderMaterials();

    expect(await screen.findByText("PLA Red")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add spool" })).toBeNull();
  });

  it("reads no inventory for a member", () => {
    const app = renderMaterials({ auth: memberSession({ verified: true }) });

    expect(screen.getByRole("alert")).toBeVisible();
    expect(app.requests()).toEqual([]);
  });
});

describe("Materials", () => {
  it("reopens the picker without offering stock from before a connection refusal", async () => {
    const app = renderMaterials({
      routes: { [`GET ${spoolPath}`]: json([aSpool({ location: "Old shelf" })]) },
    });
    app.rerender(<PrepareStock />);
    expect(await pickerStock().findByText("Old shelf")).toBeVisible();
    const previousReads = app.requests().filter(({ url }) => url === spoolPath).length;
    app.route({
      [`GET ${statusPath}`]: json(aSpoolmanStatus({ connected: false, error: "unreachable" })),
      [`GET ${spoolPath}`]: unreachable,
    });
    app.rerender(<MaterialsPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't connect to Spoolman");
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(previousReads + 1);

    const recovery = Promise.withResolvers<Response>();
    app.route({ [`GET ${spoolPath}`]: () => recovery.promise });
    app.rerender(<PrepareStock />);
    expect(pickerStock().queryByText("Old shelf")).toBeNull();
    await waitFor(() =>
      expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(previousReads + 2),
    );
    recovery.resolve(json([aSpool({ location: "New shelf" })]));
    expect(await pickerStock().findByText("New shelf")).toBeVisible();
  });

  it.each([statusPath, spoolPath])(
    "keeps the Materials observation when refresh fails at %s",
    async (path) => {
      const app = renderMaterials();
      app.rerender(
        <>
          <PrepareStock />
          <MaterialsPage />
        </>,
      );
      await screen.findByText("PLA Red");
      const stamp = screen.getByText(/^Last read:/).getAttribute("datetime");
      app.route({ [`GET ${path}`]: unreachable });
      app.client.setQueryData(queryKeys.spools, [aSpool({ location: "Old shelf" })]);
      expect(await pickerStock().findByText("Old shelf")).toBeVisible();

      const readsBeforeFailure = app.requests().filter(({ url }) => url === spoolPath).length;
      await userEvent.click(refreshButton());

      expect(await screen.findByText(/Couldn't connect to Spoolman/)).toBeVisible();
      expect(screen.getByText("Out of date")).toBeVisible();
      expect(screen.getByText("PLA Red")).toBeVisible();
      expect(screen.getByText(/^Last read:/)).toHaveAttribute("datetime", stamp);
      expect(pickerStock().queryByText("Old shelf")).toBeNull();
      expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(
        readsBeforeFailure + (path === spoolPath ? 1 : 0),
      );
    },
  );

  it("withholds stock after ordinary picker revalidation fails", async () => {
    const rows = [aSpool({ location: "Picker shelf" })];
    const app = renderMaterials({
      seed: [
        [queryKeys.spoolmanStatus, aSpoolmanStatus()],
        [queryKeys.spools, rows],
      ],
    });
    app.rerender(<PrepareStock />);
    expect(pickerStock().getByText("Picker shelf")).toBeVisible();
    app.route({ [`GET ${spoolPath}`]: unreachable });

    await userEvent.click(screen.getByRole("button", { name: "Retry picker" }));
    expect(await screen.findByText("Couldn't load picker stock")).toBeVisible();
    expect(pickerStock().queryByText("Picker shelf")).toBeNull();

    app.route({ [`GET ${spoolPath}`]: json(rows) });
    await userEvent.click(screen.getByRole("button", { name: "Retry picker" }));
    expect(await pickerStock().findByText("Picker shelf")).toBeVisible();
  });

  it("discards an older picker read after Materials loses its connection", async () => {
    const inventory = Promise.withResolvers<Response>();
    const earlierRows = Promise.withResolvers<SpoolRead[]>();
    const started = Promise.withResolvers<AbortSignal>();
    const app = renderMaterials({ routes: { [`GET ${spoolPath}`]: () => inventory.promise } });
    const earlier = app.client
      .fetchQuery({
        queryKey: queryKeys.spools,
        queryFn: ({ signal }) => {
          started.resolve(signal);
          return earlierRows.promise;
        },
      })
      .catch(() => undefined);
    const signal = await started.promise;
    await waitFor(() => expect(app.requests().some(({ url }) => url === spoolPath)).toBe(true));
    inventory.resolve(unreachable.clone());
    await screen.findByRole("alert");
    earlierRows.resolve([aSpool({ location: "Old shelf" })]);
    await earlier;

    expect(signal.aborted).toBe(true);
    expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
  });

  it("preserves a pending newer picker read during an outage", async () => {
    const { app, inventory, picker, signal } = await startOverlappingPickerRead();
    inventory.resolve(unreachable.clone());
    await screen.findByRole("alert");

    expect(pickerStock().queryByText("Old shelf")).toBeNull();
    expect(signal.aborted).toBe(false);
    picker.resolve(json([aSpool({ location: "Old shelf" })]));
    expect(await pickerStock().findByText("Old shelf")).toBeVisible();
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(2);
  });

  it("keeps recovered stock when a slower Materials read fails", async () => {
    const { app, inventory, picker, signal } = await startOverlappingPickerRead();
    picker.resolve(json([aSpool({ location: "New shelf" })]));
    await pickerStock().findByText("New shelf");
    inventory.resolve(unreachable.clone());
    await screen.findByRole("alert");

    expect(pickerStock().getByText("New shelf")).toBeVisible();
    expect(signal.aborted).toBe(false);
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(2);
  });

  it("requires a fresh read when a newer picker read was canceled", async () => {
    const { app, inventory, picker } = await startOverlappingPickerRead();
    inventory.resolve(unreachable.clone());
    await screen.findByRole("alert");
    await act(() => app.client.cancelQueries({ queryKey: queryKeys.spools, exact: true }));
    expect(pickerStock().queryByText("Old shelf")).toBeNull();
    expect(screen.getByText("Couldn't load picker stock")).toBeVisible();

    picker.resolve(json([aSpool({ location: "Old shelf" })]));
    app.route({ [`GET ${spoolPath}`]: json([aSpool({ location: "Retried shelf" })]) });
    await userEvent.click(screen.getByRole("button", { name: "Retry picker" }));
    expect(await pickerStock().findByText("Retried shelf")).toBeVisible();
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(3);
  });

  it("preserves settings denial through a transient status failure", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    app.route({ [`GET ${statusPath}`]: json({ detail: "access_denied" }, 403) });
    await userEvent.click(refreshButton());
    await screen.findByRole("alert");
    app.route({ [`GET ${statusPath}`]: unreachable });
    await userEvent.click(refreshButton());
    await waitFor(() => expect(refreshButton()).toHaveAttribute("aria-busy", "false"));

    app.rerender(<PrepareStock />);
    await waitFor(() =>
      expect(app.client.getQueryState(queryKeys.spoolmanStatus)?.fetchStatus).toBe("idle"),
    );
    expect(screen.getByRole("list", { name: "Prepare stock" })).toBeEmptyDOMElement();
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1);
  });

  it("ignores an old actor's late operational failure", async () => {
    const first = Promise.withResolvers<Response>();
    const app = renderMaterials({ routes: { [`GET ${spoolPath}`]: () => first.promise } });
    await waitFor(() => expect(app.requests().some(({ url }) => url === spoolPath)).toBe(true));
    const admin = adminSession().user;
    if (!admin) throw new Error("Expected an administrator fixture");
    const current = [aSpool({ location: "Current shelf" })];
    app.route({ [`GET ${spoolPath}`]: json(current) });
    act(() => storeLogin("", admin));
    app.rerender(<PrepareStock />);
    expect(await pickerStock().findByText("Current shelf")).toBeVisible();

    await act(async () => first.resolve(unreachable.clone()));
    expect(pickerStock().getByText("Current shelf")).toBeVisible();
  });

  it("confirms current settings before requesting or rendering inventory", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderMaterials({
      seed: [
        [queryKeys.spoolmanStatus, aSpoolmanStatus()],
        [queryKeys.spools, [aSpool({ location: "Old shelf" })]],
      ],
      routes: {
        [`GET ${statusPath}`]: () => pending.promise,
        [`GET ${spoolPath}`]: json([aSpool({ location: "New shelf" })]),
      },
    });
    await waitFor(() =>
      expect(app.requests()).toContainEqual({ method: "GET", url: statusPath, body: "" }),
    );
    expect(app.requests().some(({ url }) => url === spoolPath)).toBe(false);
    expect(screen.queryByText("Old shelf")).toBeNull();

    pending.resolve(json(aSpoolmanStatus()));
    expect(await screen.findByRole("cell", { name: "New shelf" }, { timeout: 5000 })).toBeVisible();
    expect(screen.queryByText("Old shelf")).toBeNull();
    expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
  });

  it.each([401, 403, 412])(
    "cancels stale Prepare stock when inventory returns HTTP %i",
    async (status) => {
      const app = renderMaterials();
      await screen.findByText("PLA Red");
      app.client.setQueryData(queryKeys.spools, [aSpool({ location: "Old shelf" })]);
      const pending = Promise.withResolvers<SpoolRead[]>();
      const started = Promise.withResolvers<AbortSignal>();
      const older = app.client
        .fetchQuery({
          queryKey: queryKeys.spools,
          staleTime: 0,
          queryFn: ({ signal }) => {
            started.resolve(signal);
            return pending.promise;
          },
        })
        .catch(() => undefined);
      const signal = await started.promise;
      app.route({ [`GET ${spoolPath}`]: json({ detail: "access_denied" }, status) });

      await userEvent.click(refreshButton());
      await screen.findByRole("alert");
      pending.resolve([aSpool({ location: "Old shelf" })]);
      await older;

      expect(signal.aborted).toBe(true);
      expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
    },
  );

  it("discards a Prepare read started before inventory confirmation", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const status = Promise.withResolvers<Response>();
    const inventory = Promise.withResolvers<Response>();
    const picker = Promise.withResolvers<SpoolRead[]>();
    const app = renderMaterials({
      routes: {
        [`GET ${statusPath}`]: () => status.promise,
        [`GET ${spoolPath}`]: () => inventory.promise,
      },
    });
    const earlier = app.client.fetchQuery({
      queryKey: queryKeys.spools,
      queryFn: () => picker.promise,
    });
    status.resolve(json(aSpoolmanStatus()));
    await waitFor(() => expect(app.requests().some(({ url }) => url === spoolPath)).toBe(true));
    vi.setSystemTime(Date.now() + 1_000);
    picker.resolve([aSpool({ location: "Old shelf" })]);
    await earlier;
    inventory.resolve(json([aSpool({ location: "New shelf" })]));

    expect(await screen.findByText("New shelf")).toBeVisible();
    expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
  });

  it("preserves a Prepare request that starts during inventory confirmation", async () => {
    const inventory = Promise.withResolvers<Response>();
    const picker = Promise.withResolvers<SpoolRead[]>();
    const started = Promise.withResolvers<AbortSignal>();
    const app = renderMaterials({ routes: { [`GET ${spoolPath}`]: () => inventory.promise } });
    app.client.setQueryData(queryKeys.spools, [aSpool({ location: "Old shelf" })]);
    await waitFor(() => expect(app.requests().some(({ url }) => url === spoolPath)).toBe(true));
    const later = app.client
      .fetchQuery({
        queryKey: queryKeys.spools,
        staleTime: 0,
        queryFn: ({ signal }) => {
          started.resolve(signal);
          return picker.promise;
        },
      })
      .catch(() => undefined);
    const signal = await started.promise;
    inventory.resolve(json([aSpool({ location: "New shelf" })]));
    await screen.findByText("New shelf");

    expect(signal.aborted).toBe(false);
    const updated = [aSpool({ location: "Current shelf" })];
    picker.resolve(updated);
    await later;
    expect(app.client.getQueryData(queryKeys.spools)).toEqual(updated);
  });

  it("keeps the catalog frame mounted across stock states", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderMaterials({ routes: { [`GET ${spoolPath}`]: () => pending.promise } });
    const frame = screen.getByRole("region", { name: "Spool inventory" });
    const search = within(frame).getByRole("searchbox", { name: "Search spools" });
    expect(search).toBeDisabled();
    expect(within(frame).getAllByRole("columnheader")).toHaveLength(7);

    pending.resolve(json([aSpool()]));
    await within(frame).findByText("PLA Red");
    expect(search).toBeEnabled();

    app.route({ [`GET ${spoolPath}`]: timeout });
    await userEvent.click(refreshButton());
    expect(await within(frame).findByText("Out of date")).toBeVisible();
    expect(within(frame).getByRole("searchbox", { name: "Search spools" })).toBe(search);

    app.route({ [`GET ${spoolPath}`]: json({ detail: "access_denied" }, 403) });
    await userEvent.click(refreshButton());
    expect(await within(frame).findByRole("alert")).toBeVisible();
    expect(within(frame).queryByText("PLA Red")).toBeNull();
    expect(within(frame).queryByText(/^Last read:/)).toBeNull();
    expect(search).toBeDisabled();
  });

  it("does not start private reads without a verified administrator session", () => {
    const app = renderMaterials({ auth: adminSession({ verified: false }) });

    expect(screen.getByRole("alert")).toBeVisible();
    expect(app.requests()).toHaveLength(0);
  });

  it("shows a confirmed disabled integration", async () => {
    const app = renderMaterials({
      seed: [[queryKeys.spools, [aSpool({ location: "Old shelf" })]]],
      routes: { [`GET ${statusPath}`]: json(aSpoolmanStatus({ enabled: false })) },
    });

    expect(await screen.findByText("No spools yet")).toBeVisible();
    expect(screen.getByRole("link", { name: "Connect Spoolman" })).toHaveAttribute(
      "href",
      "/settings?section=spoolman",
    );
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
    expect(app.requests().some(({ url }) => url === spoolPath)).toBe(false);
  });

  it("shows an enabled integration without an address as unconfigured", async () => {
    const app = renderMaterials({
      routes: { [`GET ${statusPath}`]: json(aSpoolmanStatus({ base_url: null })) },
    });

    expect(await screen.findByRole("link", { name: "Connect Spoolman" })).toBeVisible();
    expect(app.requests().some(({ url }) => url === spoolPath)).toBe(false);
  });

  it("confirms an empty enabled inventory from a successful read", async () => {
    renderMaterials({ routes: { [`GET ${spoolPath}`]: json([]) } });

    expect(await screen.findByText("No spools yet")).toBeVisible();
    expect(screen.getByText("Add spools in Spoolman and they appear here.")).toBeVisible();
    expect(screen.queryByRole("link", { name: "Connect Spoolman" })).toBeNull();
    expect(screen.getByText(/^Last read:/)).toHaveAttribute("datetime");
  });

  it("shows no matches separately from an empty inventory", async () => {
    renderMaterials();
    await screen.findByText("PLA Red");
    await userEvent.type(screen.getByRole("searchbox", { name: "Search spools" }), "#666");

    expect(screen.getByText("No spools match your search.")).toBeVisible();
    expect(screen.queryByText("No spools yet")).toBeNull();
  });

  it("uses the physical bobina terminology in the Spanish catalog", async () => {
    renderMaterials({ locale: "es" });

    expect(await screen.findByRole("searchbox", { name: "Buscar bobinas" })).toBeVisible();
    expect(screen.getByRole("columnheader", { name: "Bobina" })).toBeVisible();
  });

  it("searches the whole catalog beyond its initial render limit", async () => {
    const rows = Array.from({ length: 123 }, (_, index) =>
      aSpool({ id: index + 1, filament_name: `Stock ${index + 1}` }),
    );
    rows[122] = aSpool({ id: 123, filament_name: "Last spool", location: "East cabinet" });
    renderMaterials({ routes: { [`GET ${spoolPath}`]: json(rows) } });
    const search = await screen.findByRole("searchbox", { name: "Search spools" });
    expect(screen.queryByText("Last spool")).toBeNull();
    expect(await screen.findByText("Showing 50 of 123")).toBeVisible();

    await userEvent.type(search, "east cabinet");

    expect(screen.getByText("Last spool")).toBeVisible();
    expect(screen.getByText("Showing 1 of 1")).toBeVisible();
    expect(search).toHaveFocus();
  });

  it("reveals the next batch without losing the control's keyboard focus", async () => {
    const rows = Array.from({ length: 51 }, (_, index) =>
      aSpool({ id: index + 1, filament_name: `Stock ${index + 1}` }),
    );
    renderMaterials({ routes: { [`GET ${spoolPath}`]: json(rows) } });
    const more = await screen.findByRole("button", { name: "Show more" });
    more.focus();
    await userEvent.keyboard("{Enter}");

    expect(screen.getByText("Stock 51")).toBeVisible();
    expect(more).toHaveFocus();
    expect(more).toHaveAttribute("aria-disabled", "true");
  });

  it.each([
    [0, "Exhausted"],
    [-0.008, "Exhausted (-0.008 g)"],
    [0.0007, "< 0.001 g"],
    [0.28, "0.28 g"],
    [null, "Unknown"],
  ])("presents %s grams without losing its stock meaning", async (remaining_weight, expected) => {
    renderMaterials({ routes: { [`GET ${spoolPath}`]: json([aSpool({ remaining_weight })]) } });

    const row = await screen.findByRole("row", { name: /PLA Red/ });
    expect(within(row).getAllByRole("cell")[4]).toHaveTextContent(expected);
  });

  it("gauges each spool's filament against what it started with", async () => {
    renderMaterials({
      routes: {
        [`GET ${spoolPath}`]: json([
          aSpool({ id: 1, filament_name: "PLA Full", remaining_weight: 812, used_weight: 188 }),
          aSpool({ id: 2, filament_name: "PLA Low", remaining_weight: 120, used_weight: 880 }),
          aSpool({
            id: 3,
            filament_name: "PLA Untracked",
            remaining_weight: 500,
            used_weight: null,
          }),
        ]),
      },
    });

    const full = await screen.findByRole("row", { name: /PLA Full/ });
    const fullCell = within(full).getAllByRole("cell")[4];
    expect(within(fullCell).getByRole("meter", { name: "Filament left" })).toHaveAttribute(
      "aria-valuenow",
      "81",
    );
    expect(within(fullCell).getByText("81%")).not.toHaveClass("text-warning");

    const low = screen.getByRole("row", { name: /PLA Low/ });
    const lowCell = within(low).getAllByRole("cell")[4];
    expect(within(lowCell).getByRole("meter")).toHaveAttribute("aria-valuenow", "12");
    expect(within(lowCell).getByText("12%")).toHaveClass("text-warning");

    // Without the used amount the starting weight is unknown, so no share is claimed.
    const untracked = screen.getByRole("row", { name: /PLA Untracked/ });
    expect(within(untracked).getAllByRole("cell")[4]).toHaveAccessibleName("500 g");
    expect(within(untracked).queryByRole("meter")).not.toBeInTheDocument();
  });

  it("shows the supplier's cost in the installation's currency", async () => {
    renderMaterials({
      routes: {
        [`GET ${spoolPath}`]: json([aSpool({ cost_per_kg: 19.5 })]),
        "GET /api/v1/config": json(aVaultConfig({ currency: "EUR" })),
      },
    });

    const row = await screen.findByRole("row", { name: /PLA Red/ });
    await waitFor(() => expect(within(row).getAllByRole("cell")[5]).toHaveAccessibleName("€19.50"));
  });

  it("shows the bare cost while the currency cannot be read", async () => {
    renderMaterials({
      routes: {
        [`GET ${spoolPath}`]: json([aSpool({ cost_per_kg: 19.5 })]),
        "GET /api/v1/config": json({}, 503),
      },
    });

    const row = await screen.findByRole("row", { name: /PLA Red/ });
    expect(within(row).getAllByRole("cell")[5]).toHaveAccessibleName("19.50");
  });

  it("reads what Spoolman does not hold as a dash, not as a name", async () => {
    renderMaterials({
      routes: {
        [`GET ${spoolPath}`]: json([
          aSpool({ location: null, color_hex: null, vendor_name: null, cost_per_kg: null }),
        ]),
      },
    });

    const cells = within(await screen.findByRole("row", { name: /PLA Red/ })).getAllByRole("cell");
    for (const cell of [cells[1], cells[2], cells[3], cells[5]]) {
      expect(cell).toHaveTextContent("—");
      expect(cell).toHaveAccessibleName("Unknown");
    }
  });

  it("narrows the inventory to the spools running low", async () => {
    const user = userEvent.setup();
    renderMaterials({
      at: "/materials?stock=low",
      routes: {
        [`GET ${spoolPath}`]: json([
          aSpool({ id: 1, filament_name: "PLA Full", remaining_weight: 812, used_weight: 188 }),
          aSpool({ id: 2, filament_name: "PLA Low", remaining_weight: 120, used_weight: 880 }),
        ]),
      },
    });

    expect(await screen.findByRole("row", { name: /PLA Low/ })).toBeVisible();
    expect(screen.queryByRole("row", { name: /PLA Full/ })).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Running low 1" })).toBeChecked();

    await user.click(screen.getByRole("radio", { name: "All 2" }));
    expect(screen.getByRole("row", { name: /PLA Full/ })).toBeVisible();
    expect(screen.getByRole("row", { name: /PLA Low/ })).toBeVisible();
  });

  it("says so when no spool is running low", async () => {
    renderMaterials({ at: "/materials?stock=low" });

    expect(await screen.findByText("No spools are running low.")).toBeVisible();
  });

  it("keeps long stock labels complete", async () => {
    const location = "LongShelfIdentifier".repeat(15);
    renderMaterials({ routes: { [`GET ${spoolPath}`]: json([aSpool({ location })]) } });

    expect(await screen.findByRole("cell", { name: location })).toBeVisible();
  });

  it("shows an initial outage without claiming that the catalog is empty", async () => {
    renderMaterials({ routes: { [`GET ${spoolPath}`]: timeout } });

    expect(await screen.findByRole("alert")).toHaveTextContent("Spoolman didn't answer in time.");
    expect(screen.queryByText("No spools yet")).toBeNull();
    expect(screen.queryByText(/^Last read:/)).toBeNull();
  });

  it("retains the last observations during an operational outage", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    const stamp = screen.getByText(/^Last read:/).getAttribute("datetime");
    app.route({ [`GET ${spoolPath}`]: timeout });
    await userEvent.click(refreshButton());

    expect(await screen.findByText("Out of date")).toBeVisible();
    expect(screen.getByText("PLA Red")).toBeVisible();
    expect(screen.getByText(/^Last read:/)).toHaveAttribute("datetime", stamp);
    expect(refreshButton()).toHaveFocus();
  });

  it("marks an aged observation as stale", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    renderMaterials();
    await screen.findByText("PLA Red");
    expect(screen.queryByText("Out of date")).toBeNull();

    act(() => vi.advanceTimersByTime(5 * 60_000));

    expect(screen.getByText("Out of date")).toBeVisible();
  });

  it("labels malformed provider data as a failed read", async () => {
    renderMaterials({
      routes: {
        [`GET ${spoolPath}`]: json(
          {
            detail: {
              code: "spoolman_unavailable",
              reason: "malformed_inventory",
              http_status: null,
            },
          },
          503,
        ),
      },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Spoolman returned invalid inventory data.",
    );
    expect(screen.queryByText("No spools yet")).toBeNull();
  });

  it("coalesces repeated Refresh input into one confirmation cycle", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    const pending = Promise.withResolvers<Response>();
    app.route({
      [`GET ${statusPath}`]: () => pending.promise,
      [`GET ${spoolPath}`]: json([aSpool({ filament_name: "Refreshed PLA" })]),
    });

    fireEvent.click(refreshButton());
    fireEvent.click(refreshButton());
    pending.resolve(json(aSpoolmanStatus()));

    expect(await screen.findByText("Refreshed PLA")).toBeVisible();
    expect(app.requests().filter(({ url }) => url === statusPath)).toHaveLength(2);
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(2);
  });

  it("advances the observation time after a successful recovery", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-04T10:00:00Z"));
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    app.route({ [`GET ${spoolPath}`]: timeout });
    await userEvent.click(refreshButton());
    await screen.findByText("Out of date");
    app.route({ [`GET ${spoolPath}`]: json([aSpool()]) });
    vi.setSystemTime(new Date("2026-10-04T10:01:00Z"));

    await userEvent.click(refreshButton());

    await waitFor(() =>
      expect(screen.getByText(/^Last read:/)).toHaveAttribute(
        "datetime",
        "2026-10-04T10:01:00.000Z",
      ),
    );
    expect(screen.queryByText("Out of date")).toBeNull();
  });

  it("cancels the inventory request when Materials unmounts", async () => {
    const pending = Promise.withResolvers<Response>();
    const captures: AbortSignal[] = [];
    const app = renderMaterials({
      routes: {
        [`GET ${spoolPath}`]: (_url, init) => {
          if (init?.signal) captures.push(init.signal);
          return pending.promise;
        },
      },
    });
    await waitFor(() => expect(captures).toHaveLength(1));

    app.unmount();

    expect(captures[0]?.aborted).toBe(true);
    pending.resolve(json([aSpool()]));
  });

  it.each([401, 403])("drops stock when inventory access returns HTTP %i", async (status) => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    app.route({ [`GET ${spoolPath}`]: json({ detail: "access_denied" }, status) });
    await userEvent.click(refreshButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Spoolman inventory requires administrator access.",
    );
    expect(screen.queryByText("PLA Red")).toBeNull();
    expect(screen.queryByText(/^Last read:/)).toBeNull();
  });

  it.each([401, 403, 412])(
    "drops stock when settings verification returns HTTP %i",
    async (status) => {
      const app = renderMaterials();
      await screen.findByText("PLA Red");
      app.client.setQueryData(queryKeys.spools, [aSpool({ location: "Old shelf" })]);
      app.route({ [`GET ${statusPath}`]: json({ detail: "access_denied" }, status) });
      await userEvent.click(refreshButton());

      expect(await screen.findByRole("alert")).toHaveTextContent(
        status === 412
          ? "Spoolman settings changed."
          : "Spoolman inventory requires administrator access.",
      );
      expect(screen.queryByText("PLA Red")).toBeNull();
      expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1);
      expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
    },
  );

  it("keeps Prepare stock idle after settings access is refused", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    app.route({
      [`GET ${statusPath}`]: json({ detail: "access_denied" }, 403),
      [`GET ${spoolPath}`]: json([aSpool({ location: "Private shelf" })]),
    });
    await userEvent.click(refreshButton());
    await screen.findByRole("alert");

    app.rerender(<PrepareStock />);
    await waitFor(() => {
      expect(app.client.getQueryState(queryKeys.spoolmanStatus)?.fetchStatus).toBe("idle");
      expect(app.client.getQueryState(queryKeys.spools)?.fetchStatus).toBe("idle");
    });
    expect(screen.getByRole("list", { name: "Prepare stock" })).toBeEmptyDOMElement();
    expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1);
  });

  it("drops stock when its settings precondition fails", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    app.route({ [`GET ${spoolPath}`]: json({ detail: "edit_conflict" }, 412) });
    await userEvent.click(refreshButton());

    expect(await screen.findByRole("alert")).toHaveTextContent("Spoolman settings changed.");
    expect(screen.queryByText("PLA Red")).toBeNull();
  });

  it("clears the previous provider filter across a settings refusal", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    const search = screen.getByRole("searchbox", { name: "Search spools" });
    await userEvent.type(search, "#12");
    app.route({ [`GET ${spoolPath}`]: json({ detail: "edit_conflict" }, 412) });
    await userEvent.click(refreshButton());
    await screen.findByText("Spoolman settings changed. Refresh to load the current inventory.");

    app.route({
      [`GET ${statusPath}`]: json(aSpoolmanStatus({ edit_version: 2 })),
      [`GET ${spoolPath}`]: json([aSpool({ id: 21, filament_name: "New provider stock" })]),
    });
    await userEvent.click(refreshButton());

    expect(await screen.findByText("New provider stock")).toBeVisible();
    expect(search).toHaveValue("");
  });

  it("never reuses stock from a replaced settings revision", async () => {
    const app = renderMaterials();
    await screen.findByText("PLA Red");
    app.client.setQueryData(queryKeys.spools, [aSpool({ location: "Old shelf" })]);
    const second = Promise.withResolvers<Response>();
    app.route({
      [`GET ${statusPath}`]: json(aSpoolmanStatus({ edit_version: 2 })),
      [`GET ${spoolPath}`]: () => second.promise,
    });
    await userEvent.click(refreshButton());
    await waitFor(() =>
      expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(2),
    );
    expect(screen.queryByText("PLA Red")).toBeNull();

    expect(app.client.getQueryData(queryKeys.spools)).toBeUndefined();
    second.resolve(json([aSpool({ filament_name: "Different source, same ID" })]));
    expect(await screen.findByText("Different source, same ID")).toBeVisible();
  });

  it("discards a late inventory response from a replaced session", async () => {
    const first = Promise.withResolvers<Response>();
    const app = renderMaterials({ routes: { [`GET ${spoolPath}`]: () => first.promise } });
    await waitFor(() =>
      expect(app.requests().filter(({ url }) => url === spoolPath)).toHaveLength(1),
    );
    app.route({ [`GET ${spoolPath}`]: json([aSpool({ filament_name: "Current account stock" })]) });
    const admin = adminSession().user;
    if (!admin) throw new Error("Expected an administrator fixture");

    act(() => storeLogin("", admin));
    first.resolve(json([aSpool({ filament_name: "Previous session stock" })]));

    expect(await screen.findByText("Current account stock")).toBeVisible();
    expect(screen.queryByText("Previous session stock")).toBeNull();
  });
});

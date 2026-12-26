/* The authenticated guide preserves storage recovery and shows only verified Models. */
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GettingStartedPage from "@/pages/getting-started";
import { usePathname } from "@/lib/navigation";
import type { ArtifactUploadCreate, ArtifactUploadStatus } from "@/lib/api/artifact-uploads";
import { aModelListItem, anExternalLibrary, aJob, aVaultConfig } from "@/test-support/factories";
import { storageProviderCatalogue } from "@/test-support/storage-provider-catalogue";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";

import { setJobSource } from "@/lib/task-center";

function Path() {
  return <span data-testid="path">{usePathname()}</span>;
}
function renderGuide(routes: RouteTable = {}, auth = adminSession()) {
  const now = "2026-01-01T00:00:00Z";
  let uploadRequest: ArtifactUploadCreate | null = null;
  const uploadStatus = (overrides: Partial<ArtifactUploadStatus> = {}): ArtifactUploadStatus => {
    if (!uploadRequest) throw new Error("Upload session has not been created");
    return {
      id: "guide-upload",
      purpose: uploadRequest.purpose,
      target_role: uploadRequest.target_role,
      target_id: uploadRequest.target_id ?? null,
      filename: uploadRequest.filename,
      media_type: uploadRequest.media_type,
      size_bytes: uploadRequest.size_bytes,
      state: "uploading",
      mode: "simple",
      received_bytes: 0,
      verified_size: null,
      verified_sha256: null,
      job_id: null,
      retryable: false,
      error_code: null,
      created_at: now,
      updated_at: now,
      expires_at: now,
      parts: [],
      ...overrides,
    };
  };
  return renderApp(
    <>
      <GettingStartedPage />
      <Path />
    </>,
    {
      at: "/getting-started",
      auth,
      routes: {
        "POST /api/v1/setup/prepare-storage": json({
          ready: true,
          storage_provider: "local",
          checks: [],
        }),
        "GET /api/v1/models/page": json({ items: [], total: 0, next_cursor: null }),
        "GET /api/v1/libraries/locations": json([]),
        "GET /api/v1/libraries": json([]),
        "GET /api/v1/collections": json([]),
        "GET /api/v1/tags": json([]),
        "GET /api/v1/artifact-uploads/": json({
          session_id: "guide-upload",
          mode: "simple",
          chunk_size: 1024,
          max_parallel: 1,
          upload_path: "/api/v1/artifact-uploads/guide-upload/chunks/{index}",
          uploaded_parts: [],
          expires_at: now,
        }),
        "PUT /api/v1/artifact-uploads/": () =>
          json({
            session: uploadStatus({
              received_bytes: uploadRequest?.size_bytes ?? 0,
            }),
            part: {
              index: 0,
              offset: 0,
              size_bytes: uploadRequest?.size_bytes ?? 0,
              sha256: uploadRequest?.sha256 ?? "",
            },
          }),
        "POST /api/v1/artifact-uploads": (url, init) => {
          if (url.endsWith("/finalize")) {
            return json(uploadStatus({ state: "ingesting", job_id: "guide-progress" }));
          }
          // SAFETY: createArtifactUpload serializes ArtifactUploadCreate as this route's JSON body.
          uploadRequest = JSON.parse(String(init?.body)) as ArtifactUploadCreate;
          return json(uploadStatus());
        },
        ...routes,
      },
    },
  );
}
/** An owner provisioned from VAULT_SETUP_ADMIN_* who has not chosen storage yet. */
function choosingStorage(): RouteTable {
  return {
    "POST /api/v1/setup/prepare-storage": json({ detail: "setup_storage_choice_required" }, 409),
    "GET /api/v1/storage/providers": json(storageProviderCatalogue),
    "GET /api/v1/config": json(aVaultConfig()),
  };
}
beforeEach(() => {
  window.localStorage.clear();
});
afterEach(() => {
  setJobSource(async () => []);
  vi.unstubAllGlobals();
});

describe("Getting started", () => {
  it("retires preparation before starting guide reads", async () => {
    const response = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    const guide = renderGuide({
      "POST /api/v1/setup/prepare-storage": (_url, init) => {
        signal = init?.signal;
        return response.promise;
      },
    });
    await waitFor(() => expect(guide.requestsWithMethod("POST")).toHaveLength(1));
    guide.unmount();
    await act(async () =>
      response.resolve(json({ ready: true, storage_provider: "local", checks: [] })),
    );
    expect(signal?.aborted).toBe(true);
    expect(
      guide
        .requestsWithMethod("GET")
        .filter((r) => /models\/page|libraries\/locations/.test(r.url)),
    ).toHaveLength(0);
  });
  it("retires guide catalog reads on unmount", async () => {
    const models = Promise.withResolvers<Response>();
    const locations = Promise.withResolvers<Response>();
    const signals: (AbortSignal | null | undefined)[] = [];
    const guide = renderGuide({
      "GET /api/v1/models/page": (_url, init) => {
        signals.push(init?.signal);
        return models.promise;
      },
      "GET /api/v1/libraries/locations": (_url, init) => {
        signals.push(init?.signal);
        return locations.promise;
      },
    });
    await waitFor(() => expect(signals).toHaveLength(2));
    guide.unmount();
    expect(signals.every((signal) => signal?.aborted)).toBe(true);
    await act(async () => {
      models.resolve(json({ items: [], total: 0, next_cursor: null }));
      locations.resolve(json([]));
    });
  });

  it("keeps uploads unavailable while storage needs preparation", async () => {
    renderGuide({
      "POST /api/v1/setup/prepare-storage": json({ detail: "storage_root_enrollment_failed" }, 503),
    });
    expect(await screen.findByText(/Account created; storage preparation pending/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Upload my first files" })).not.toBeInTheDocument();
  });
  it("recovers preparation without creating another account", async () => {
    const guide = renderGuide({
      "POST /api/v1/setup/prepare-storage": json({ detail: "storage_root_enrollment_failed" }, 503),
    });
    const retry = await screen.findByRole("button", { name: "Retry" });
    guide.route({
      "POST /api/v1/setup/prepare-storage": json({
        ready: true,
        storage_provider: "local",
        checks: [],
      }),
    });
    await userEvent.click(retry);
    expect(await screen.findByRole("button", { name: "Upload my first files" })).toBeVisible();
    expect(guide.requests().some((request) => request.url === "/api/v1/setup")).toBe(false);
  });
  it("asks an environment-provisioned owner to choose storage", async () => {
    renderGuide(choosingStorage());
    expect(await screen.findByRole("button", { name: "Use this storage" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Upload my first files" })).not.toBeInTheDocument();
  });
  it("does not offer deferring the storage choice", async () => {
    // Every other page leads back here until storage exists.
    renderGuide(choosingStorage());
    await screen.findByRole("button", { name: "Use this storage" });
    expect(screen.queryByRole("button", { name: "I'll do this later" })).not.toBeInTheDocument();
  });
  it("reaches the first upload once the owner chooses storage", async () => {
    renderGuide({
      ...choosingStorage(),
      // Only a request carrying a choice prepares storage; the bare retry asks for one.
      "POST /api/v1/setup/prepare-storage": (_url, init) =>
        String(init?.body ?? "{}") === "{}"
          ? json({ detail: "setup_storage_choice_required" }, 409)
          : json({ ready: true, storage_provider: "local", checks: [] }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Use this storage" }));
    expect(await screen.findByRole("button", { name: "Upload my first files" })).toBeVisible();
  });
  it("opens Home when an administrator postpones the guide", async () => {
    renderGuide();
    await userEvent.click(await screen.findByRole("button", { name: "I'll do this later" }));
    expect(screen.getByTestId("path")).toHaveTextContent("/home");
  });
  it("opens Library when chosen before postponing setup", async () => {
    renderGuide({}, adminSession({ verified: true }));
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "On startup" }),
      "Library",
    );
    await userEvent.click(screen.getByRole("button", { name: "I'll do this later" }));
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/$/);
  });
  it("offers preview customization after storage is ready", async () => {
    renderGuide();
    expect(await screen.findByRole("link", { name: "Customize previews" })).toHaveAttribute(
      "href",
      "/setup-appearance",
    );
  });
  it("links to a verified Model in the library", async () => {
    renderGuide({
      "GET /api/v1/models/page": json({
        items: [aModelListItem({ id: 42, name: "First model" })],
        total: 1,
        next_cursor: null,
      }),
    });
    expect(await screen.findByRole("link", { name: "First model" })).toHaveAttribute(
      "href",
      "/models/42",
    );
  });
  it("reports a catalog failure separately from storage preparation", async () => {
    renderGuide({ "GET /api/v1/models/page": json({ detail: "unavailable" }, 503) });
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByText(/storage preparation pending/)).not.toBeInTheDocument();
  });
  it("keeps non-administrators out of the guide", async () => {
    renderGuide({}, memberSession());
    await waitFor(() => expect(screen.getByTestId("path")).toHaveTextContent(/^\/$/));
  });
  it("sends an unauthenticated visitor to sign in", async () => {
    renderGuide({}, adminSession({ user: null }));
    await waitFor(() => expect(screen.getByTestId("path")).toHaveTextContent("/login"));
  });
  it("preselects an accessible mounted folder without enabling sources", async () => {
    renderGuide({
      "GET /api/v1/libraries/locations": json(["/libraries/models"]),
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: false })),
      "GET /api/v1/libraries": json([]),
      "GET /api/v1/storage-connections": json([]),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.click(await screen.findByRole("button", { name: "/libraries/models" }));
    expect(screen.getByLabelText("Folder path on the server")).toHaveValue("/libraries/models");
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });
  it("reads the suggested folders again after a failed read", async () => {
    const guide = renderGuide({
      "GET /api/v1/libraries/locations": json({ detail: "boom" }, 500),
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: false })),
      "GET /api/v1/libraries": json([]),
      "GET /api/v1/storage-connections": json([]),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));

    expect(await screen.findByText("Couldn't load suggested folders.")).toBeVisible();
    // Typing a path still works while the suggestions are missing.
    expect(screen.getByLabelText("Folder path on the server")).toBeEnabled();

    guide.route({ "GET /api/v1/libraries/locations": json(["/libraries/models"]) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", { name: "/libraries/models" })).toBeVisible();
    expect(screen.queryByText("Couldn't load suggested folders.")).toBeNull();
  });
  it("prioritizes the first Model while keeping optional setup links available", async () => {
    renderGuide();
    expect(await screen.findByRole("button", { name: "Upload my first files" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Connect folder" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Configure a backup" })).toHaveAttribute(
      "href",
      "/settings?section=backup",
    );
    expect(screen.getByRole("link", { name: "Connect a printer" })).toHaveAttribute(
      "href",
      "/printers",
    );
  });
  it("returns from folder connection with its draft", async () => {
    const guide = renderGuide();
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.type(screen.getByLabelText("Folder name"), "Workshop");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/mounted/models");
    await userEvent.click(screen.getByRole("button", { name: "Back to your first model" }));
    expect(screen.getByRole("heading", { name: "Have a model on your computer?" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Connect folder" }));
    expect(screen.getByLabelText("Folder name")).toHaveValue("Workshop");
    expect(screen.getByLabelText("Folder path on the server")).toHaveValue("/mounted/models");
    expect(
      guide.requestsWithMethod("POST").filter((r) => r.url.includes("libraries")),
    ).toHaveLength(0);
  });
  it("retries catalog loading", async () => {
    const guide = renderGuide({ "GET /api/v1/models/page": json({ detail: "unavailable" }, 503) });
    await screen.findByRole("alert");
    guide.route({
      "GET /api/v1/models/page": json({
        items: [aModelListItem({ name: "Recovered model" })],
        total: 1,
        next_cursor: null,
      }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("link", { name: "Recovered model" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(guide.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("simplifies the first upload", async () => {
    renderGuide();
    await userEvent.click(await screen.findByRole("button", { name: "Upload my first files" }));
    expect(screen.getByRole("button", { name: "Add to my library" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "From URL" })).not.toBeInTheDocument();
    expect(screen.queryByText("Tags", { exact: true })).not.toBeInTheDocument();
    await userEvent.upload(
      screen.getByLabelText("Model or G-code file"),
      new File(["solid"], "bracket.stl"),
    );
    expect(screen.getByLabelText("Model name")).toHaveValue("bracket");
    expect(screen.getByRole("button", { name: "Add to my library" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
  it("shows a background upload failure", async () => {
    renderGuide({
      "POST /api/v1/artifact-uploads": json({ detail: "unsupported_file_type" }, 400),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Upload my first files" }));
    await userEvent.upload(
      screen.getByLabelText("Model or G-code file"),
      new File(["bad"], "bracket.stl"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add to my library" }));
    expect(await screen.findByRole("button", { name: "Choose a file to retry" })).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Choose a file to retry" }));
    expect(screen.getByRole("dialog")).toBeVisible();
  });
  it("shows background upload progress", async () => {
    let completed = false;
    setJobSource(async () => [
      aJob({ job_id: "guide-progress", state: completed ? "completed" : "running" }),
    ]);
    renderGuide();
    await userEvent.click(await screen.findByRole("button", { name: "Upload my first files" }));
    await userEvent.upload(
      screen.getByLabelText("Model or G-code file"),
      new File(["solid"], "bracket.stl"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add to my library" }));
    expect(await screen.findByText(/Adding your model. It will appear/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Upload my first files" })).toBeDisabled();
    completed = true;
    await waitFor(
      () => expect(screen.getByRole("button", { name: "Upload my first files" })).toBeEnabled(),
      { timeout: 5000 },
    );
  }, 20_000);
  it("renders verified Models as the completion state", async () => {
    renderGuide({
      "GET /api/v1/models/page": json({
        items: [aModelListItem({ name: "Workshop bracket" })],
        total: 1,
        next_cursor: null,
      }),
    });
    expect(
      await screen.findByRole("heading", { name: "Your models are ready to explore" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Open my library" })).toBeVisible();
    await userEvent.click(screen.getByText("What else can I set up?"));
    expect(screen.getByRole("link", { name: "Connect a printer" })).toBeVisible();
  });
  it("connects a mounted folder in one submission", async () => {
    setJobSource(async () => [aJob({ job_id: "guide-folder-connect" })]);
    const guide = renderGuide({
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: false })),
      "PUT /api/v1/config": json(
        aVaultConfig({ external_libraries_enabled: true, edit_version: 2 }),
      ),
      "POST /api/v1/libraries": json(anExternalLibrary()),
      "POST /api/v1/libraries/1/scan": json({ job_id: "guide-folder-connect", state: "queued" }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    expect(screen.getByRole("button", { name: "Connect and find models" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Folder name"), "My models");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/libraries/models");
    guide.route({
      "GET /api/v1/models/page": json({
        items: [aModelListItem({ name: "Indexed model" })],
        total: 1,
        next_cursor: null,
      }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Connect and find models" }));
    expect(await screen.findByRole("link", { name: "Indexed model" })).toBeVisible();
    expect(guide.requestsWithMethod("PUT")).toMatchObject([
      { url: "/api/v1/config", body: JSON.stringify({ external_libraries_enabled: true }) },
    ]);
    const create = guide.requestsWithMethod("POST").find((r) => r.url === "/api/v1/libraries");
    expect(JSON.parse(create?.body ?? "{}")).toMatchObject({
      name: "My models",
      root_path: "/libraries/models",
      collection_mode: "mirror",
      scan_schedule: "0 * * * *",
    });
    expect(guide.requestsWithMethod("POST").filter((r) => r.url.endsWith("/scan"))).toHaveLength(1);
  });
  it("retries a scan without creating another source", async () => {
    setJobSource(async () => [aJob({ job_id: "guide-scan-retry" })]);
    const guide = renderGuide({
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: true })),
      "POST /api/v1/libraries": json(anExternalLibrary()),
      "POST /api/v1/libraries/1/scan": json({ detail: "unavailable" }, 503),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.type(screen.getByLabelText("Folder name"), "My models");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/libraries/models");
    await userEvent.click(screen.getByRole("button", { name: "Connect and find models" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The folder is connected");
    expect(screen.getByLabelText("Folder path on the server")).toBeDisabled();
    guide.route({
      "POST /api/v1/libraries/1/scan": json({ job_id: "guide-scan-retry", state: "queued" }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Scan this folder again" }));
    await screen.findByText(/The scan finished, but no models/);
    expect(
      guide.requestsWithMethod("POST").filter((r) => r.url === "/api/v1/libraries"),
    ).toHaveLength(1);
    expect(guide.requestsWithMethod("POST").filter((r) => r.url.endsWith("/scan"))).toHaveLength(2);
  });
  it("retains the folder draft after connection failure", async () => {
    renderGuide({
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: true })),
      "POST /api/v1/libraries": json({ detail: "library_path_not_directory" }, 400),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.type(screen.getByLabelText("Folder name"), "My models");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/missing");
    await userEvent.click(screen.getByRole("button", { name: "Connect and find models" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("We could not connect this folder");
    expect(screen.getByLabelText("Folder path on the server")).toBeEnabled();
    expect(screen.getByLabelText("Folder path on the server")).toHaveValue("/missing");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/models");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
  it("explains an empty scan", async () => {
    setJobSource(async () => [aJob({ job_id: "guide-empty-scan", model_id: null, file_id: null })]);
    renderGuide({
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: true })),
      "POST /api/v1/libraries": json(anExternalLibrary()),
      "POST /api/v1/libraries/1/scan": json({ job_id: "guide-empty-scan", state: "queued" }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.type(screen.getByLabelText("Folder name"), "My models");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/libraries/models");
    await userEvent.click(screen.getByRole("button", { name: "Connect and find models" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The scan finished, but no models");
    expect(screen.getByRole("button", { name: "Back to your first model" })).toBeEnabled();
    expect(
      screen.queryByRole("heading", { name: "Your models are ready to explore" }),
    ).not.toBeInTheDocument();
  });
  it("keeps a partial scan visible for review", async () => {
    setJobSource(async () => [
      aJob({ job_id: "guide-partial-scan", completion: "partial", failed: 1 }),
    ]);
    const guide = renderGuide({
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: true })),
      "POST /api/v1/libraries": json(anExternalLibrary()),
      "POST /api/v1/libraries/1/scan": json({ job_id: "guide-partial-scan", state: "queued" }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.type(screen.getByLabelText("Folder name"), "My models");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/libraries/models");
    guide.route({
      "GET /api/v1/models/page": json({ items: [aModelListItem()], total: 1, next_cursor: null }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Connect and find models" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Some files could not be indexed");
    expect(screen.getByRole("button", { name: "Scan this folder again" })).toBeEnabled();
    expect(
      screen.queryByRole("heading", { name: "Your models are ready to explore" }),
    ).not.toBeInTheDocument();
  });
  it("stops connection when sources cannot be enabled", async () => {
    const guide = renderGuide({
      "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: false })),
      "PUT /api/v1/config": json({ detail: "unavailable" }, 503),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Connect folder" }));
    await userEvent.type(screen.getByLabelText("Folder name"), "My models");
    await userEvent.type(screen.getByLabelText("Folder path on the server"), "/libraries/models");
    await userEvent.click(screen.getByRole("button", { name: "Connect and find models" }));
    expect(
      await screen.findByText("We could not connect this folder. Check the path and try again."),
    ).toBeVisible();
    expect(guide.requestsWithMethod("POST").some((r) => r.url === "/api/v1/libraries")).toBe(false);
    expect(screen.getByRole("button", { name: "Connect and find models" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Review latest version" })).toBeEnabled();
  });
});

describe("sample models", () => {
  it.each([
    { job: "sample-job", says: "Sample collection queued" },
    { job: null, says: "Sample collection already exists" },
  ])("says $says", async ({ job, says }) => {
    const app = renderGuide({ "POST /api/v1/config/sample-collection": json({ job_id: job }) });

    await userEvent.click(await screen.findByRole("button", { name: "Add sample models" }));

    expect(await screen.findByText(says)).toBeVisible();
    expect(
      app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/sample-collection")),
    ).toHaveLength(1);
  });

  it("can be asked for again after a failure", async () => {
    renderGuide({
      "POST /api/v1/config/sample-collection": json({ detail: "Command unavailable" }, 503),
    });
    const add = await screen.findByRole("button", { name: "Add sample models" });

    await userEvent.click(add);

    expect(
      await screen.findByText("The server had a problem. Try again in a moment."),
    ).toBeVisible();
    expect(add).toBeEnabled();
  });
});

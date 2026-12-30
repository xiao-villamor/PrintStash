/*
 * First run: the one screen a self-hoster cannot get past by trying again.
 *
 * Everything here is about not leaving the operator stuck. Validation is inline
 * and before advancing, because a rejection after the account step means retyping
 * a password they cannot see. A recoverable failure preserves what they entered —
 * losing a filled form on a transient error is how people give up on
 * self-hosting. And duplicate submissions are blocked while the request is in
 * flight, since setup is not idempotent: two completions race to create the same
 * admin.
 *
 * The private-vault message is the one piece of real advice on the page: pointing
 * PrintStash's own storage at an existing library folder would have it index and
 * then manage somebody else's files. Explaining that is cheaper than the support
 * thread.
 */

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { queryClient } from "@/lib/query-client";
import { TestRouter } from "@/test-support/router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { I18nProvider } from "@/lib/i18n";
import { usePathname } from "@/lib/navigation";
import { createTask, listTasks } from "@/lib/task-center";
import SetupPage from "@/pages/setup";
import type { SetupEntryApi } from "@/features/setup/entry";
import { AuthContext, type AuthState } from "@/lib/auth-context";
import { adminSession } from "@/test-support/render";
import type { SetupResponse, SetupStatus, StorageProvider } from "@/types";

// The wizard uses injected endpoints and navigates through the real router.
function stubDeps(): SetupEntryApi {
  return {
    beginSetup: vi
      .fn<SetupEntryApi["beginSetup"]>()
      .mockResolvedValue({ csrf: "automatic-csrf", expires_in: 3600 }),
    checkSetupStorage: vi
      .fn<SetupEntryApi["checkSetupStorage"]>()
      .mockResolvedValue({ ready: true, storage_provider: "local", checks: [] }),
    getSetupStatus: vi.fn<SetupEntryApi["getSetupStatus"]>(),
    getStorageProviders: vi.fn<SetupEntryApi["getStorageProviders"]>(),
    completeSetup: vi.fn<SetupEntryApi["completeSetup"]>(),
  };
}

let deps = stubDeps();
const establishVerifiedSession = vi.fn<AuthState["establishVerifiedSession"]>();

const status: SetupStatus = {
  configured: false,
  setup_available: true,
  user_count: 0,
  default_data_dir: "/data/files",
  default_thumb_dir: "/data/thumbs",
  current_data_dir: "/data/files",
  current_thumb_dir: "/data/thumbs",
  current_storage_backend: "local",
  current_s3_bucket: "",
  current_s3_endpoint_url: "",
  current_s3_region: "auto",
  current_backup_retention_days: 30,
  current_backup_s3_bucket: "",
  current_backup_s3_endpoint_url: "",
  current_backup_s3_region: "auto",
  telemetry_sampling: { enabled: false, interval: "30s", available: true },
  configured_at: null,
};

const providers: StorageProvider[] = [
  {
    id: "local",
    label: "Local disk",
    category: "this_machine",
    description: "Private directories on this machine.",
    expected_tier: "verified",
    expected_tier_note: "Local storage is verified after startup probes.",
    consequences: [],
    documentation_url: "/docs/storage-providers.md#local",
    available: true,
    selectable: true,
    fields: [
      {
        name: "data_dir",
        label: "Data directory",
        help: "Private model storage.",
        input_type: "path",
        required: true,
        secret: false,
      },
      {
        name: "thumb_dir",
        label: "Thumbnail directory",
        help: "Private thumbnail storage.",
        input_type: "path",
        required: true,
        secret: false,
      },
    ],
  },
  {
    id: "s3",
    label: "Amazon S3",
    category: "s3_compatible",
    description: "Store artifacts in an S3 bucket.",
    expected_tier: "guarded",
    expected_tier_note: "Object versions guard destructive operations.",
    consequences: [],
    documentation_url: "/docs/storage-providers.md#s3",
    available: true,
    selectable: true,
    fields: [
      {
        name: "bucket",
        label: "Bucket",
        help: "Operator-provisioned bucket.",
        input_type: "text",
        required: true,
        secret: false,
      },
    ],
  },
  {
    id: "sftp",
    label: "SFTP",
    category: "nas_sftp",
    description: "NAS storage over SSH File Transfer Protocol.",
    expected_tier: "guarded",
    expected_tier_note: "SFTP cannot prove conditional ownership.",
    consequences: [],
    documentation_url: "/docs/storage-providers.md#sftp",
    available: true,
    selectable: true,
    fields: [
      {
        name: "host",
        label: "Host",
        help: "SFTP hostname.",
        input_type: "text",
        required: true,
        secret: false,
      },
      {
        name: "port",
        label: "Port",
        help: "SFTP port.",
        input_type: "number",
        required: true,
        secret: false,
        default: 22,
      },
      {
        name: "username",
        label: "Username",
        help: "SFTP account username.",
        input_type: "text",
        required: true,
        secret: false,
      },
      {
        name: "host_key",
        label: "Host key",
        help: "OpenSSH known-host entry.",
        input_type: "text",
        required: true,
        secret: false,
      },
      {
        name: "password",
        label: "Password",
        help: "Optional password.",
        input_type: "password",
        required: false,
        secret: true,
      },
      {
        name: "private_key_path",
        label: "Private key path",
        help: "Mounted private key path.",
        input_type: "path",
        required: false,
        secret: false,
      },
    ],
  },
];

const failureModel: SetupStatus["failure_model"] = {
  size_bytes: 202_223_918,
  source_url: "https://github.com/TheSpaghettiDetective/obico-server/releases/tag/weights",
};

const setupResponse: SetupResponse = {
  storage_ready: true,
  configured: true,
  user_id: 1,
  username: "admin",
  storage_backend: "local",
  storage_provider: "local",
  data_dir: "/data/files",
  thumb_dir: "/data/thumbs",
  access_token: "token",
  token_type: "bearer",
};

/** Surfaces the router's current path so navigation can be asserted on. */
function CurrentPath() {
  return <span data-testid="current-path">{usePathname()}</span>;
}

function currentPath(): string {
  return screen.getByTestId("current-path").textContent ?? "";
}

function renderSetup() {
  return render(
    <QueryClientProvider client={queryClient}>
      <TestRouter initialEntries={["/setup"]}>
        <I18nProvider>
          <AuthContext.Provider value={adminSession({ user: null, establishVerifiedSession })}>
            <SetupPage deps={deps} />
          </AuthContext.Provider>
        </I18nProvider>
        <CurrentPath />
      </TestRouter>
    </QueryClientProvider>,
  );
}

async function reachStorage() {
  const user = userEvent.setup();
  renderSetup();
  await screen.findByLabelText("Username");
  await user.type(screen.getByLabelText("Username"), "admin");
  await user.type(screen.getByLabelText("Password"), "Password123");
  await user.type(screen.getByLabelText("Confirm password"), "Password123");
  await user.click(screen.getByRole("button", { name: "Continue" }));
  return user;
}

async function continueToTelemetry(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByRole("heading", { name: "Customize previews" });
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByRole("heading", { name: "Save printer readings" });
}

async function continueToReview(user: ReturnType<typeof userEvent.setup>) {
  await continueToTelemetry(user);
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByRole("heading", { name: "Review before creating your account" });
}

function telemetryReview(heading: HTMLElement): HTMLElement {
  const section = heading.closest("section");
  if (!section) throw new Error("the Telemetry review heading is outside a section");
  return section;
}

function submittedBody() {
  return vi.mocked(deps.completeSetup).mock.calls[0]?.[0];
}

beforeEach(() => {
  queryClient.clear();
  localStorage.setItem("printstash.locale", "en");
  deps = stubDeps();
  establishVerifiedSession.mockClear();
  vi.mocked(deps.getSetupStatus).mockResolvedValue(status);
  vi.mocked(deps.getStorageProviders).mockResolvedValue(providers);
  vi.mocked(deps.completeSetup).mockResolvedValue(setupResponse);
});

describe("SetupPage", () => {
  it("presents the account setup step in reading order", async () => {
    renderSetup();
    await screen.findByLabelText("Username");

    expect(
      screen.getByRole("heading", { name: "Create your administrator account", level: 1 }),
    ).toBeVisible();
    const progress = screen.getByRole("list", { name: "Setup progress" });
    expect(within(progress).getAllByRole("listitem")).toHaveLength(5);
    expect(progress.querySelector('[aria-current="step"]')).toHaveTextContent("Account");
    const fields = screen.getAllByRole("textbox").map((field) => field.getAttribute("id"));
    expect(fields.indexOf("setup-username")).toBeLessThan(fields.indexOf("setup-email"));
  });
  it.each([
    ["unavailable", "This connection requires the full API image."],
    ["unknown", "Choose an available storage provider."],
  ])("refuses a storage check for an %s provider", async (kind, message) => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({
      ...status,
      current_storage_provider: kind === "unknown" ? "removed-provider" : "s3",
      current_storage_backend: "s3",
    });
    vi.mocked(deps.getStorageProviders).mockResolvedValue(
      providers.map((provider) =>
        provider.id === "s3"
          ? {
              ...provider,
              available: false,
              selectable: false,
              disabled_reason: "storage_dependency_missing",
            }
          : provider,
      ),
    );
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(deps.checkSetupStorage).not.toHaveBeenCalled();
    expect(deps.completeSetup).not.toHaveBeenCalled();
  });

  it("explains the administrator account before asking for it", async () => {
    renderSetup();
    await screen.findByLabelText("Username");
    expect(screen.getByText(/This account manages your PrintStash installation/)).toBeVisible();
  });
  it("reports every invalid account field at once", async () => {
    const user = userEvent.setup();
    renderSetup();
    await user.type(await screen.findByLabelText("Email (optional)"), "alex@");
    await user.type(screen.getByLabelText("Password"), "short");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    for (const field of ["Username", "Email (optional)", "Password", "Confirm password"]) {
      expect(screen.getByLabelText(field)).toHaveAttribute("aria-invalid", "true");
    }
    expect(screen.getByText("Enter a valid email or leave this empty.")).toBeVisible();
    expect(screen.getByLabelText("Username")).toHaveFocus();
  });
  it("clears a field's error once it is edited", async () => {
    const user = userEvent.setup();
    renderSetup();
    await screen.findByLabelText("Username");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.type(screen.getByLabelText("Username"), "admin");
    expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "false");
    expect(screen.getByLabelText("Password")).toHaveAttribute("aria-invalid", "true");
  });
  it("moves heading focus to the current step", async () => {
    await reachStorage();
    expect(screen.getByRole("heading", { name: "Your files", level: 1 })).toHaveFocus();
    expect(
      screen.getByRole("list", { name: "Setup progress" }).querySelector('[aria-current="step"]'),
    ).toHaveTextContent("Storage");
  });
  it("says an existing folder is connected after setup", async () => {
    await reachStorage();
    expect(screen.getByText(/You can connect it after setup/)).toBeVisible();
    expect(screen.queryByText(/in the next step/)).not.toBeInTheDocument();
  });
  it("focuses the first invalid account field", async () => {
    renderSetup();
    await screen.findByLabelText("Username");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByLabelText("Username")).toHaveFocus();
    expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "true");
  });
  it("does not ask for a manual setup credential", async () => {
    renderSetup();
    await screen.findByLabelText("Username");
    expect(screen.queryByLabelText(/setup token/i)).not.toBeInTheDocument();
  });
  it("preserves the account when going back", async () => {
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText("Password")).toHaveValue("Password123");
    expect(
      screen.getByRole("heading", { name: "Create your administrator account" }),
    ).toHaveFocus();
  });
  it("checks storage when continuing without a check", async () => {
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("heading", { name: "Customize previews" })).toBeVisible();
    expect(deps.checkSetupStorage).toHaveBeenCalledTimes(1);
  });
  it("does not recheck storage that already passed", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    await user.click(screen.getByRole("button", { name: "Edit storage" }));
    expect(await screen.findByText("Storage ready")).toBeVisible();
    await continueToReview(user);
    expect(deps.checkSetupStorage).toHaveBeenCalledTimes(1);
  });
  it("stays on storage when the check started by Continue fails", async () => {
    vi.mocked(deps.checkSetupStorage).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Check the locations above");
    expect(screen.getByRole("heading", { name: "Your files" })).toBeVisible();
    expect(deps.completeSetup).not.toHaveBeenCalled();
  });
  it("reviews the checked choices before creating an account", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    expect(
      screen.getByRole("heading", { name: "Review before creating your account" }),
    ).toBeVisible();
    expect(screen.getByText("admin")).toBeVisible();
    expect(screen.getByText(/\/data\/files/)).toBeVisible();
    expect(screen.queryByDisplayValue("Password123")).not.toBeInTheDocument();
    expect(deps.completeSetup).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Edit account" }));
    expect(screen.getByLabelText("Username")).toHaveValue("admin");
    expect(screen.getByLabelText("Password")).toHaveValue("Password123");
  });
  it("reviews each storage folder with plain labels", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    const summary = await screen.findByLabelText("Review before creating your account");
    expect(within(summary).getByText("Email")).toBeVisible();
    expect(within(summary).queryByText("Email (optional)")).not.toBeInTheDocument();
    expect(within(summary).getByText("Previews")).toBeVisible();
    expect(within(summary).getByText("/data/thumbs")).toBeVisible();
  });
  it("returns to storage from the review", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    await user.click(await screen.findByRole("button", { name: "Edit storage" }));
    expect(screen.getByLabelText("Data directory")).toHaveValue("/data/files");
  });
  it("keeps edited appearance when returning from Review", async () => {
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("radio", { name: "Sage" }));
    await user.click(screen.getByRole("switch", { name: "Floor grid" }));
    const views = screen.getByRole("combobox", { name: "Preview views" });
    expect(views).toHaveValue("single");
    expect(within(views).getByRole("option", { name: "4 angled views" })).toBeInTheDocument();
    await user.selectOptions(views, "oblique-poles");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(screen.getByRole("button", { name: "Continue" }));
    const review = within(
      screen.getByRole("group", { name: "Review before creating your account" }),
    );
    expect(review.getByText("Sage")).toBeVisible();
    expect(review.getByText("6 views · top and bottom")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Edit appearance" }));
    expect(screen.getByRole("radio", { name: "Sage" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Floor grid" })).not.toBeChecked();
    expect(screen.getByRole("combobox", { name: "Preview views" })).toHaveValue("oblique-poles");
  });
  it("offers telemetry as the fourth step, before review", async () => {
    const user = await reachStorage();
    await continueToTelemetry(user);

    const progress = screen.getByRole("list", { name: "Setup progress" });
    expect(
      within(progress)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["Account", "Storage", "Appearance", "4Telemetry", "5Review"]);
    expect(progress.querySelector('[aria-current="step"]')).toHaveTextContent("Telemetry");
    expect(screen.getByRole("switch", { name: "Save printer readings" })).not.toBeChecked();
    expect(screen.getByRole("radio", { name: /^30 seconds/ })).toBeChecked();
    expect(screen.queryByText(/nowhere to save readings/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByRole("heading", { name: "Customize previews" })).toBeVisible();
  });
  it("starts from the deployment's sampling choice", async () => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({
      ...status,
      telemetry_sampling: { enabled: true, interval: "5s", available: true },
    });
    const user = await reachStorage();
    await continueToTelemetry(user);

    expect(screen.getByRole("switch", { name: "Save printer readings" })).toBeChecked();
    expect(screen.getByRole("radio", { name: /^5 seconds/ })).toBeChecked();
  });
  it("explains a choice this deployment cannot sample yet", async () => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({
      ...status,
      telemetry_sampling: { enabled: false, interval: "30s", available: false },
    });
    const user = await reachStorage();
    await continueToTelemetry(user);

    expect(screen.getByText(/nowhere to save readings/)).toBeVisible();
    expect(screen.getByRole("switch", { name: "Save printer readings" })).toBeEnabled();
  });
  it("sends the chosen sampling with the new account", async () => {
    const user = await reachStorage();
    await continueToTelemetry(user);
    await user.click(screen.getByRole("switch", { name: "Save printer readings" }));
    await user.click(screen.getByRole("radio", { name: /^60 seconds/ }));
    await user.click(screen.getByRole("button", { name: "Continue" }));

    const telemetry = within(
      telemetryReview(await screen.findByRole("heading", { name: "Telemetry" })),
    );
    expect(telemetry.getByText("On")).toBeVisible();
    expect(telemetry.getByText("60 seconds")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Edit telemetry" }));
    expect(screen.getByRole("switch", { name: "Save printer readings" })).toBeChecked();
    expect(screen.getByRole("radio", { name: /^60 seconds/ })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("button", { name: "Create account" }));

    await waitFor(() => expect(currentPath()).toBe("/getting-started"));
    expect(submittedBody()?.telemetry_sampling).toEqual({ enabled: true, interval: "60s" });
  });
  it("leaves sampling to the deployment when the step is untouched", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    const telemetry = within(telemetryReview(screen.getByRole("heading", { name: "Telemetry" })));
    expect(telemetry.getByText("Off")).toBeVisible();
    expect(telemetry.queryByText("Save one every")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Create account" }));

    await waitFor(() => expect(currentPath()).toBe("/getting-started"));
    expect(submittedBody()).not.toHaveProperty("telemetry_sampling", expect.anything());
  });
  it("asks for the detection model only after the owner turns it on", async () => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({ ...status, failure_model: failureModel });
    const user = await reachStorage();
    await continueToTelemetry(user);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByRole("heading", { name: "Watch prints for failures" });
    const install = await screen.findByRole("switch", { name: "Install the detection model" });
    expect(install).not.toBeChecked();
    expect(screen.getByText(/AGPL-3\.0 license/)).toBeVisible();
    await user.click(install);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("button", { name: "Edit failure alerts" }));
    expect(
      await screen.findByRole("switch", { name: "Install the detection model" }),
    ).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("button", { name: "Create account" }));

    await waitFor(() => expect(currentPath()).toBe("/getting-started"));
    expect(submittedBody()?.watch_prints).toBe(true);
  });
  it("downloads nothing when the detection model step is untouched", async () => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({ ...status, failure_model: failureModel });
    const user = await reachStorage();
    await continueToTelemetry(user);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("button", { name: "Create account" }));

    await waitFor(() => expect(currentPath()).toBe("/getting-started"));
    expect(submittedBody()).not.toHaveProperty("watch_prints", expect.anything());
  });
  it("opens Getting started for the authenticated administrator", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await waitFor(() => expect(currentPath()).toBe("/getting-started"));
    expect(establishVerifiedSession).toHaveBeenCalledWith({
      id: setupResponse.user_id,
      username: "admin",
      email: null,
      is_superuser: true,
    });
  });
  it("removes tasks from an earlier installation after account creation", async () => {
    createTask({ title: "reconcile", jobId: "old-install-job", status: "running" });
    const user = await reachStorage();
    await continueToReview(user);

    await user.click(screen.getByRole("button", { name: "Create account" }));

    await waitFor(() => expect(currentPath()).toBe("/getting-started"));
    expect(listTasks()).toHaveLength(0);
  });
  it("keeps existing tasks when account creation fails", async () => {
    const taskId = createTask({ title: "Previous import", jobId: "old-install-job" });
    vi.mocked(deps.completeSetup).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await continueToReview(user);

    await user.click(screen.getByRole("button", { name: "Create account" }));

    await screen.findByRole("alert");
    expect(listTasks().map((task) => task.id)).toContain(taskId);
  });
  it("retains the form after a recoverable creation error", async () => {
    vi.mocked(deps.completeSetup).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await continueToReview(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByRole("alert");
    await user.click(screen.getByRole("button", { name: "Edit account" }));
    expect(screen.getByLabelText("Password")).toHaveValue("Password123");
  });
  it("offers login when the creation response was lost after commit", async () => {
    const user = await reachStorage();
    vi.mocked(deps.completeSetup).mockRejectedValueOnce(new Error("network lost"));
    vi.mocked(deps.getSetupStatus).mockResolvedValue({ configured: true, user_count: 0 });
    await continueToReview(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeVisible();
    expect(deps.completeSetup).toHaveBeenCalledTimes(1);
  });
  it("removes old tasks when account creation succeeded but its response was lost", async () => {
    createTask({ title: "reconcile", jobId: "old-install-job", status: "running" });
    const user = await reachStorage();
    vi.mocked(deps.completeSetup).mockRejectedValueOnce(new Error("network lost"));
    vi.mocked(deps.getSetupStatus).mockResolvedValue({ configured: true, user_count: 1 });
    await continueToReview(user);

    await user.click(screen.getByRole("button", { name: "Create account" }));

    expect(await screen.findByRole("button", { name: "Sign in" })).toBeVisible();
    expect(listTasks()).toHaveLength(0);
  });
  it("explains how to connect a populated folder", async () => {
    vi.mocked(deps.checkSetupStorage).mockRejectedValueOnce(new Error("data_dir_not_empty"));
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Library source");
  });
  it("does not call unchecked remote storage ready", async () => {
    vi.mocked(deps.checkSetupStorage).mockResolvedValue({
      ready: false,
      storage_provider: "s3",
      checks: [{ code: "remote_connection_not_checked", free_bytes: null }],
    });
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Needs attention")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(deps.checkSetupStorage).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("heading", { name: "Your files" })).toBeVisible();
  });
  it("shows disabled registration without account inputs", async () => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({
      configured: false,
      setup_available: false,
      user_count: 0,
    });
    renderSetup();
    expect(await screen.findByRole("alert")).toHaveTextContent("Initial registration is disabled");
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
  });
  it("names the untrusted host instead of offering the form", async () => {
    vi.mocked(deps.getSetupStatus).mockResolvedValue({
      configured: false,
      setup_available: false,
      unavailable_reason: "untrusted_host",
      observed_host: "printstash-web",
      user_count: 0,
    });
    renderSetup();
    expect(await screen.findByRole("alert")).toHaveTextContent("printstash-web");
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
  });
  it("finds the environment administrator when checking again", async () => {
    // The operator sets VAULT_SETUP_ADMIN_* and restarts; the page must notice.
    vi.mocked(deps.getSetupStatus).mockResolvedValueOnce({
      configured: false,
      setup_available: false,
      unavailable_reason: "untrusted_host",
      observed_host: "printstash-web",
      user_count: 0,
    });
    vi.mocked(deps.getSetupStatus).mockResolvedValueOnce({ configured: true, user_count: 1 });
    renderSetup();
    await userEvent.click(await screen.findByRole("button", { name: "Check again" }));
    expect(await screen.findByText(/An account already exists/)).toBeVisible();
  });
  it.each([
    { field: "Password", other: "Confirm password" },
    { field: "Confirm password", other: "Password" },
  ])("toggles $field independently", async ({ field, other }) => {
    const user = userEvent.setup();
    renderSetup();
    const password = await screen.findByLabelText(field);
    await user.type(password, "Password123");
    await user.click(screen.getByRole("button", { name: `Show ${field}` }));
    expect(password).toHaveAttribute("type", "text");
    expect(password).toHaveValue("Password123");
    expect(screen.getByLabelText(other)).toHaveAttribute("type", "password");
    await user.click(screen.getByRole("button", { name: `Hide ${field}` }));
    expect(password).toHaveAttribute("type", "password");
    expect(screen.getByRole("button", { name: `Show ${field}` })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });
  it("offers Spanish from the first screen", async () => {
    renderSetup();
    await screen.findByLabelText("Username");
    fireEvent.click(screen.getByRole("button", { name: /Language: English/ }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Español" }));
    expect(await screen.findByLabelText("Usuario")).toBeVisible();
  });
});

describe("Storage form recovery", () => {
  it("shows storage destinations immediately", async () => {
    await reachStorage();
    expect(screen.getByLabelText("Data directory")).toBeVisible();
    expect(screen.getByLabelText("Data directory")).toHaveValue("/data/files");
    expect(screen.getByLabelText("Thumbnail directory")).toHaveValue("/data/thumbs");
    expect(screen.queryByRole("button", { name: /Local disk/ })).not.toBeInTheDocument();
  });

  it("selects a single-provider category directly", async () => {
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "S3-compatible" }));
    expect(screen.getByLabelText("Bucket")).toBeVisible();
    expect(screen.queryByLabelText("Data directory")).not.toBeInTheDocument();
    expect(screen.getByText(/PrintStash does not delete files here automatically\./)).toBeVisible();
  });

  it("explains the required storage check", async () => {
    await reachStorage();
    expect(
      screen.getByText("PrintStash checks read and write access when you continue."),
    ).toBeVisible();
  });

  it("restores server defaults when returning from a remote provider", async () => {
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "S3-compatible" }));
    await user.click(screen.getByRole("button", { name: "Local folder" }));
    expect(screen.getByLabelText("Data directory")).toHaveValue("/data/files");
    expect(screen.getByLabelText("Thumbnail directory")).toHaveValue("/data/thumbs");
  });

  it("keeps an edited destination when reselecting its category", async () => {
    const user = await reachStorage();
    await user.clear(screen.getByLabelText("Data directory"));
    await user.type(screen.getByLabelText("Data directory"), "/custom/files");
    await user.click(screen.getByRole("button", { name: "Local folder" }));
    expect(screen.getByLabelText("Data directory")).toHaveValue("/custom/files");
  });

  it("selects an available provider when a category has several choices", async () => {
    const s3 = providers.find((provider) => provider.id === "s3")!;
    vi.mocked(deps.getStorageProviders).mockResolvedValue([
      ...providers.map((provider) =>
        provider.id === "s3" ? { ...provider, selectable: false } : provider,
      ),
      { ...s3, id: "cloudflare_r2", label: "Cloudflare R2" },
    ]);
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "S3-compatible" }));
    expect(screen.getByLabelText("Provider")).toHaveValue("cloudflare_r2");
    expect(screen.getByRole("option", { name: "Amazon S3" })).toBeDisabled();
    expect(screen.getByLabelText("Bucket")).toBeVisible();
  });

  it("shows unavailable provider reasons during setup", async () => {
    vi.mocked(deps.getStorageProviders).mockResolvedValue(
      providers.map((provider) =>
        provider.id === "s3"
          ? {
              ...provider,
              selectable: false,
              disabled_reason: "storage_dependency_missing",
            }
          : provider,
      ),
    );
    await reachStorage();
    expect(screen.getByRole("button", { name: "S3-compatible" })).toBeDisabled();
    expect(
      screen.getByText(/Amazon S3.*This connection requires the full API image/),
    ).toBeVisible();
  });

  it("reports a failed check as needing attention", async () => {
    vi.mocked(deps.checkSetupStorage).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    const status = await screen.findByRole("status");
    expect(await within(status).findByText("Needs attention")).toBeVisible();
    expect(within(status).getByRole("alert")).toHaveTextContent("Check the locations above");
  });

  it("marks the folder a failed check names", async () => {
    vi.mocked(deps.checkSetupStorage).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("Needs attention");
    expect(screen.getByLabelText("Data directory")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByLabelText("Thumbnail directory")).toHaveAttribute("aria-invalid", "false");
  });

  it("clears a folder's mark once it is edited", async () => {
    vi.mocked(deps.checkSetupStorage).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("Needs attention");
    await user.type(screen.getByLabelText("Data directory"), "x");
    expect(screen.getByLabelText("Data directory")).toHaveAttribute("aria-invalid", "false");
  });

  it("names the local choice the way it was picked", async () => {
    vi.mocked(deps.checkSetupStorage).mockResolvedValueOnce({
      ready: true,
      storage_provider: "local",
      checks: [{ code: "data_writable", free_bytes: 412_000_000_000 }],
    });
    const user = await reachStorage();
    await continueToReview(user);
    const summary = await screen.findByLabelText("Review before creating your account");
    expect(within(summary).getByText("Local folder")).toBeVisible();
    expect(within(summary).getByText("/data/files")).toBeVisible();
    expect(within(summary).queryByText(/Local disk/)).not.toBeInTheDocument();
    // The size and its unit are joined by no-break spaces so they never split.
    expect(within(summary).getByText(/GB available$/).textContent).toMatch(/GB\u00a0available$/);
  });

  it("recovers a failed storage check", async () => {
    vi.mocked(deps.checkSetupStorage).mockRejectedValueOnce(new Error("data_dir_not_writable"));
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Check the locations above");
    await user.clear(screen.getByLabelText("Data directory"));
    await user.type(screen.getByLabelText("Data directory"), "/new/files");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await continueToReview(user);
  });
  it("preserves storage locations when the language changes", async () => {
    const user = await reachStorage();
    await user.clear(screen.getByLabelText("Data directory"));
    await user.type(screen.getByLabelText("Data directory"), "/custom/files");
    await user.click(screen.getByRole("button", { name: /Language: English/ }));
    await user.click(screen.getByRole("menuitemradio", { name: "Español" }));
    expect(screen.getByDisplayValue("/custom/files")).toBeInTheDocument();
  });

  it("invalidates a check when its storage values have changed", async () => {
    let completeCheck!: (value: Awaited<ReturnType<SetupEntryApi["checkSetupStorage"]>>) => void;
    vi.mocked(deps.checkSetupStorage).mockReturnValueOnce(
      new Promise((resolve) => {
        completeCheck = resolve;
      }),
    );
    const user = await reachStorage();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.clear(screen.getByLabelText("Data directory"));
    await user.type(screen.getByLabelText("Data directory"), "/different/files");
    completeCheck({ ready: true, storage_provider: "local", checks: [] });
    await waitFor(() => expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled());
    expect(screen.queryByText("Storage ready")).not.toBeInTheDocument();
    await continueToReview(user);
    expect(deps.checkSetupStorage).toHaveBeenLastCalledWith(
      expect.objectContaining({
        storage_provider_config: expect.objectContaining({ data_dir: "/different/files" }),
      }),
      expect.anything(),
      expect.anything(),
    );
  });

  it("identifies measured capacity as available space", async () => {
    vi.mocked(deps.checkSetupStorage).mockResolvedValueOnce({
      ready: true,
      storage_provider: "local",
      checks: [{ code: "data_writable", free_bytes: 1024 }],
    });
    const user = await reachStorage();
    await continueToReview(user);
    await user.click(screen.getByRole("button", { name: "Edit storage" }));
    const status = await screen.findByRole("status");
    await within(status).findByText("Storage ready");
    expect(within(status).getByText("Your files")).toBeVisible();
    expect(within(status).getByText(/available$/)).toBeVisible();
  });

  it("announces account creation while the request is pending", async () => {
    vi.mocked(deps.completeSetup).mockReturnValueOnce(new Promise(() => {}));
    const user = await reachStorage();
    await continueToReview(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("Creating your account…")).toBeVisible();
    expect(screen.getByRole("button", { name: "Edit account" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit storage" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Back" })).toBeDisabled();
  });
});

describe("setup entry lifetime", () => {
  it("stops setup bootstrap after its session stage is disposed", async () => {
    const session = Promise.withResolvers<Awaited<ReturnType<SetupEntryApi["beginSetup"]>>>();
    vi.mocked(deps.beginSetup).mockReturnValueOnce(session.promise);
    const view = renderSetup();
    await waitFor(() => expect(deps.beginSetup).toHaveBeenCalledTimes(1));

    view.unmount();
    await act(async () => session.resolve({ csrf: "late", expires_in: 3600 }));

    expect(deps.getStorageProviders).not.toHaveBeenCalled();
  });

  it("stops a disposed storage check before sending its payload", async () => {
    const user = await reachStorage();
    const session = Promise.withResolvers<Awaited<ReturnType<SetupEntryApi["beginSetup"]>>>();
    vi.mocked(deps.beginSetup).mockReturnValueOnce(session.promise);
    await user.click(screen.getByRole("button", { name: "Continue" }));

    cleanup();
    await act(async () => session.resolve({ csrf: "late", expires_in: 3600 }));

    expect(deps.checkSetupStorage).not.toHaveBeenCalled();
  });

  it("stops a disposed setup command before account creation", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    const session = Promise.withResolvers<Awaited<ReturnType<SetupEntryApi["beginSetup"]>>>();
    vi.mocked(deps.beginSetup).mockReturnValueOnce(session.promise);
    await user.click(screen.getByRole("button", { name: "Create account" }));

    cleanup();
    await act(async () => session.resolve({ csrf: "late", expires_in: 3600 }));

    expect(deps.completeSetup).not.toHaveBeenCalled();
  });

  it("discards late setup completion after entry disposal", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    const completed = Promise.withResolvers<SetupResponse>();
    vi.mocked(deps.completeSetup).mockReturnValueOnce(completed.promise);
    const task = createTask({ title: "Earlier upload", jobId: "old-install-job" });
    await user.click(screen.getByRole("button", { name: "Create account" }));

    cleanup();
    await act(async () => completed.resolve(setupResponse));

    expect(establishVerifiedSession).not.toHaveBeenCalled();
    expect(listTasks().map((item) => item.id)).toContain(task);
  });

  it("skips lost-ack recovery for an aborted setup command", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    const completed = Promise.withResolvers<SetupResponse>();
    vi.mocked(deps.completeSetup).mockReturnValueOnce(completed.promise);
    await user.click(screen.getByRole("button", { name: "Create account" }));

    cleanup();
    await act(async () => completed.reject(new Error("late failure")));

    expect(deps.getSetupStatus).toHaveBeenCalledTimes(1);
  });

  it("fences late setup recovery after entry disposal", async () => {
    const user = await reachStorage();
    await continueToReview(user);
    const recovered = Promise.withResolvers<SetupStatus>();
    vi.mocked(deps.getSetupStatus).mockReturnValueOnce(recovered.promise);
    vi.mocked(deps.completeSetup).mockRejectedValueOnce(new Error("lost response"));
    const task = createTask({ title: "Earlier upload", jobId: "old-install-job" });
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await waitFor(() => expect(deps.getSetupStatus).toHaveBeenCalledTimes(2));

    cleanup();
    await act(async () => recovered.resolve({ configured: true, user_count: 1 }));

    expect(listTasks().map((item) => item.id)).toContain(task);
    expect(establishVerifiedSession).not.toHaveBeenCalled();
  });

  it("holds setup fields until bootstrap preparation succeeds", async () => {
    const catalog = Promise.withResolvers<StorageProvider[]>();
    vi.mocked(deps.getStorageProviders).mockReturnValueOnce(catalog.promise);
    renderSetup();
    await waitFor(() => expect(deps.getStorageProviders).toHaveBeenCalledTimes(1));

    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
    await act(async () => catalog.resolve(providers));

    expect(await screen.findByLabelText("Username")).toBeVisible();
  });

  it("recovers failed setup bootstrap", async () => {
    const user = userEvent.setup();
    vi.mocked(deps.getStorageProviders).mockRejectedValueOnce(new Error("catalog offline"));
    renderSetup();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByLabelText("Username")).toBeVisible();
    expect(screen.getByLabelText("Username")).toHaveValue("");
  });
});

describe("setup source ownership", () => {
  it("discards bootstrap from a replaced setup port", async () => {
    const old = Promise.withResolvers<StorageProvider[]>();
    vi.mocked(deps.getStorageProviders).mockReturnValueOnce(old.promise);
    const view = renderSetup();
    await waitFor(() => expect(deps.getStorageProviders).toHaveBeenCalledTimes(1));
    const replacement = stubDeps();
    vi.mocked(replacement.getSetupStatus).mockResolvedValue({ configured: true, user_count: 1 });

    view.rerender(
      <QueryClientProvider client={queryClient}>
        <TestRouter initialEntries={["/setup"]}>
          <I18nProvider>
            <SetupPage deps={replacement} />
          </I18nProvider>
          <CurrentPath />
        </TestRouter>
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: "Sign in" });
    await act(async () => old.resolve(providers));

    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeVisible();
  });

  it("keeps setup credentials outside remote caches", async () => {
    const user = await reachStorage();
    await continueToReview(user);

    await user.click(screen.getByRole("button", { name: "Create account" }));
    await waitFor(() => expect(currentPath()).toBe("/getting-started"));

    const cached = JSON.stringify(
      queryClient
        .getQueryCache()
        .findAll()
        .map((query) => query.state.data),
    );
    expect(cached).not.toContain('"access_token"');
    expect(cached).not.toContain("Password123");
    expect(queryClient.getMutationCache().getAll()).toEqual([]);
  });
});

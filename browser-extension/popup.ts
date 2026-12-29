import { setPanelVaultNetwork, vaultFetch } from "./vault-fetch.ts";
import { workerVaultNetwork } from "./vault-worker-transport.ts";
import {
  archiveNotice,
  defaultCaptureSelection,
  restoredCaptureSelection,
  type CaptureSelection,
} from "./capture-selection.ts";
import {
  canResumeCapture,
  captureAccount,
  captureProgress,
  captureRecoveryMessage,
  type ImportGrouping,
  type ImportIntent,
} from "./import-status.ts";
import {
  readSourceGalleryInMainWorld,
  readPrintablesGallery,
  sourceGallery,
  downloadSourceImage,
  type SourceGalleryImage,
} from "./source-gallery.ts";
import { galleryPicker } from "./gallery-picker.ts";
import { captureTransferFetch, progressLabel, type TransferUpdate } from "./transfer-progress.ts";
import { revealContent } from "./content-reveal.ts";
import { collectionCombobox } from "./collection-combobox.ts";
import {
  captureDestinations,
  capturePreferences,
  captureTags,
  selectedCaptureCover,
} from "./capture-preferences.ts";
import { filePicker } from "./file-picker.ts";
import {
  MARKETPLACE_ORIGINS,
  sourceFileId,
  sourcePublication,
  type SourceProviderLabel,
} from "./source-providers.ts";
import { ALL_MARKETPLACE_ACCESS_ORIGINS, marketplaceAccessOrigins } from "./marketplace-access.ts";
import { marketplaceOrigin } from "./marketplace-panel.ts";
import {
  cancelPanelRequest,
  isMarketplacePanelEnabled,
  requestPanelsOnGrant,
} from "./panel-registration.ts";
import { launcherButton, positionLauncher } from "./launcher.ts";
import {
  defaultLauncherPreferences,
  launcherPreferences,
  LAUNCHER_CORNERS,
  THEMES,
  applyTheme,
  LAUNCHER_VARIANTS,
  type LauncherStorage,
} from "./launcher-preferences.ts";
import { POPUP_TABS, popupTabs, type PopupTab } from "./popup-tabs.ts";
import { captureReviewUrl } from "./capture-result.ts";
import {
  previousCaptures,
  captureHistoryLabel,
  captureHistoryUrl,
  recentCaptures,
  rememberCapture,
  sourceUpdates,
  type PreviousCapture,
  type SourceUpdateRuntime,
} from "./source-history.ts";
import {
  CaptureOperationOwner,
  CaptureRetiredError,
  runCaptureRequest,
  type CaptureOperation,
} from "./capture-operation.ts";
import {
  BROWSER_EXTENSION_SETUP_STORAGE_KEY,
  CaptureAuthenticationError,
  CaptureResponseError,
  PairingValidationError,
  captureUrlForVault,
  captureModelPage,
  claimBrowserPairing,
  classifyModelPage,
  isLocalVault,
  modelTitleFromPageTitle,
  normalizeVault,
  isPlainHttpToPublicHost,
  vaultCandidates,
  VaultAccessError,
  parseBrowserExtensionSetup,
  verifyVaultReachability,
  verifyVaultConnection,
} from "./core.ts";
import { manualFileInstruction, type BrowserCaptureMessage } from "./capture-adapter.ts";
import { CaptureFailure, isAbort } from "./capture-failure.ts";
import { ensureOriginPermissions, RECHECK_FILES, UPLOAD_FILE } from "./capture-permissions.ts";
import {
  transferManualFile,
  transferSelection,
  type CaptureTransport,
} from "./capture-controller.ts";
import { CAPTURE_MAX_FILES, CAPTURE_MAX_IMAGES, captureDirectFile } from "./capture-transport.ts";
import {
  PAGE_REQUEST_DEADLINE_MS,
  createProviderPage,
  manualFileDraft,
  readVisiblePage,
  type ProviderAdapter,
  type ProviderPage,
} from "./provider-adapter.ts";
import { providerAdapter } from "./providers.ts";
import { cultsSourceUrl } from "./cults-routes.ts";
import { UploadTooLargeError } from "./slot-upload.ts";
import {
  createBrowserProviderAdapter,
  type BrowserExtensionApi,
  type BrowserProviderAdapter,
} from "./browser-provider-adapter.ts";
import { browserCaptureRoute } from "./capture-routing.ts";
import {
  clearConnectionDraft,
  holdPendingConnection,
  PENDING_CONNECTION_MS,
  readConnectionDraft,
  saveConnectionDraft,
  takePendingConnection,
  type PendingConnection,
} from "./connection-draft.ts";
import { buildStatusPresentation, type StatusKind } from "./status-presentation.ts";
import {
  detachedCaptureUrl,
  detachedTabId,
  holdDetachedCapture,
  popupClosesForFileDialogs,
  takeDetachedCapture,
  type DetachedCapture,
} from "./detached-capture.ts";

declare const chrome: unknown;
function requiredElement<T extends Element>(selector: string, constructor: { new (): T }): T {
  const element = document.querySelector(selector);
  if (!(element instanceof constructor)) throw new Error(`Missing ${selector}`);
  return element;
}

const extensionApi = chrome as BrowserExtensionApi & {
  storage: LauncherStorage;
  runtime: SourceUpdateRuntime;
};
const browser: BrowserProviderAdapter = createBrowserProviderAdapter(extensionApi);
const launcherStore = launcherPreferences(extensionApi.storage);
/** Memory-only storage shared by this extension's pages, never content scripts. */
const sessionStore = (
  extensionApi.storage as unknown as {
    session: Parameters<typeof holdPendingConnection>[0];
  }
).session;
const importPreferences = capturePreferences(browser.storage);
const panelMode = new URL(location.href).searchParams.get("panel") === "1";
/** A window the toolbar popup opened so a file dialog cannot close the capture. */
const windowTabId = panelMode ? null : detachedTabId(location.href);
/** Set once the platform answers; until then file inputs open in place. */
let detachFilePickers = false;
if (!panelMode && windowTabId === null) {
  const firefox = import.meta.env?.FIREFOX === true;
  const runtime = extensionApi.runtime as unknown as {
    getPlatformInfo?: () => Promise<{ os: string }>;
  };
  // An API that throws synchronously must not stop the popup from loading.
  void (async () => runtime.getPlatformInfo?.())()
    .then((info) => {
      if (info) detachFilePickers = popupClosesForFileDialogs(info.os, firefox);
    })
    .catch(() => {});
}
document.documentElement.toggleAttribute("data-panel", panelMode);
document.documentElement.toggleAttribute("data-detached", windowTabId !== null);
if (panelMode) {
  // A marketplace can upgrade all HTTP requests from its embedded documents.
  // An extension worker loaded from its own script has a separate policy.
  setPanelVaultNetwork(
    workerVaultNetwork(
      () => new Worker(new URL("./vault-network-worker.ts", import.meta.url), { type: "module" }),
    ),
  );
}

type Page = { id?: number; title?: string; url?: string; unsupportedReason?: string };
type Source = SourceProviderLabel | "Direct file" | null;
type Config = {
  vault: string;
  pairingCode?: string;
  username?: string;
  apiKey?: string;
  deviceCredential?: string;
  deviceName?: string;
};
type Profile = { username: string; is_superuser: boolean };
type ConnectionState = "checking" | "connected" | "error" | "disconnected";

const vaultInput = requiredElement("#vault", HTMLInputElement);
const pairingMethod = requiredElement("#pairing-method", HTMLInputElement);
const apiKeyMethod = requiredElement("#api-key-method", HTMLInputElement);
const pairingFields = requiredElement("#pairing-fields", HTMLElement);
const apiKeyFields = requiredElement("#api-key-fields", HTMLElement);
const pairingCodeInput = requiredElement("#pairing-code", HTMLInputElement);
const deviceNameError = requiredElement("#device-name-error", HTMLElement);
const deviceNameInput = requiredElement("#device-name", HTMLInputElement);
const usernameInput = requiredElement("#username", HTMLInputElement);
const keyInput = requiredElement("#key", HTMLInputElement);
const runtimeMarker = requiredElement("#runtime-marker", HTMLElement);
const pageLabel = requiredElement("#page", HTMLElement);
const pageHost = requiredElement("#page-host", HTMLElement);
const unsupportedPage = requiredElement("#unsupported-page", HTMLElement);
const unsupportedDescription = requiredElement("#unsupported-page p", HTMLElement);
const defaultUnsupportedDescription = unsupportedDescription.textContent;
const pageContext = requiredElement("#page-context", HTMLElement);
const sourceActions = requiredElement("#source-actions", HTMLElement);
const sourceLabel = requiredElement("#source", HTMLElement);
const statusLabel = requiredElement("#status", HTMLElement);
const statusTitle = requiredElement("#status-title", HTMLElement);
const statusTitleText = requiredElement("#status-title-text", HTMLElement);
const statusMessage = requiredElement("#status-message", HTMLElement);
const statusDetails = requiredElement("#status-details", HTMLElement);
const statusCode = requiredElement("#status-code", HTMLElement);
const transferPanel = requiredElement("#transfer-progress", HTMLElement);
const transferBar = requiredElement("#transfer-bar", HTMLElement);
const transferBytes = requiredElement("#transfer-bytes", HTMLElement);
const preferenceFields = requiredElement("#capture-preferences", HTMLFieldSetElement);
const coverPicker = requiredElement("#cover-picker", HTMLElement);
const coverInput = requiredElement("#capture-cover", HTMLInputElement);
const coverFileName = requiredElement("#capture-cover-name", HTMLElement);
const coverError = requiredElement("#cover-error", HTMLElement);
const removeCover = requiredElement("#remove-cover", HTMLButtonElement);
const tagsInput = requiredElement("#capture-tags", HTMLInputElement);
const suggestionOperations = new CaptureOperationOwner();
const collection = collectionCombobox(
  requiredElement("#capture-collection", HTMLInputElement),
  requiredElement("#collection-options", HTMLElement),
  requiredElement("#collection-feedback", HTMLElement),
  searchCollections,
  () => suggestionOperations.retire(),
);
const captureButton = requiredElement("#capture", HTMLButtonElement);
const cancelImportButton = requiredElement("#cancel-import", HTMLButtonElement);
const importProgress = requiredElement("#import-progress", HTMLElement);
const importProgressTitle = requiredElement("#import-progress-title", HTMLElement);
const openPendingButton = requiredElement("#open-pending", HTMLButtonElement);
const groupingField = requiredElement("#grouping-field", HTMLElement);
const groupParts = requiredElement("#group-parts", HTMLInputElement);
const groupingHint = requiredElement("#grouping-hint", HTMLElement);
const piecesField = requiredElement("#pieces-field", HTMLElement);
const profilePieces = requiredElement("#profile-pieces", HTMLInputElement);
const reviewBeforeImporting = requiredElement("#review-before-importing", HTMLInputElement);
const importAgainButton = requiredElement("#import-again", HTMLButtonElement);
const inboxButton = requiredElement("#open-inbox", HTMLButtonElement);
const importPanel = requiredElement("#import-panel", HTMLElement);
const importHint = requiredElement("#import-hint", HTMLElement);
const fileSummary = requiredElement("#file-summary", HTMLElement);
const fileCount = requiredElement("#file-count", HTMLElement);
const changeFiles = requiredElement("#change-files", HTMLButtonElement);
const changeImages = requiredElement("#change-images", HTMLButtonElement);
const reviewRows = requiredElement("#review-rows", HTMLElement);
const fileLabel = requiredElement("#file-label", HTMLElement);
const imageSummary = requiredElement("#image-summary", HTMLElement);
const imageCount = requiredElement("#image-count", HTMLElement);
const filesTitle = requiredElement("#files-title", HTMLElement);
const files = filePicker(
  {
    viewport: requiredElement("#capture-content", HTMLElement),
    list: requiredElement("#candidate-list", HTMLElement),
    search: requiredElement("#file-search", HTMLInputElement),
    empty: requiredElement("#no-matches", HTMLElement),
    toggle: requiredElement("#files-toggle", HTMLButtonElement),
    outside: requiredElement("#hidden-selection", HTMLElement),
    count: requiredElement("#hidden-count", HTMLElement),
    showAll: requiredElement("#show-all-files", HTMLButtonElement),
    paging: requiredElement("#file-paging", HTMLElement),
    previous: requiredElement("#files-previous", HTMLButtonElement),
    next: requiredElement("#files-next", HTMLButtonElement),
    range: requiredElement("#files-range", HTMLElement),
  },
  renderImportAvailability,
);
const filesBack = requiredElement("#files-back", HTMLButtonElement);
const pageDone = requiredElement("#page-done", HTMLButtonElement);
const pageThumb = requiredElement("#page-thumb", HTMLImageElement);
const captureLoading = requiredElement("#capture-loading", HTMLElement);
const selectionMessage = requiredElement("#selection-message", HTMLElement);
const candidatePanel = requiredElement("#candidate-panel", HTMLFieldSetElement);
const candidateLegend = requiredElement("#candidate-panel legend", HTMLElement);
const manualFilePanel = requiredElement("#manual-file-panel", HTMLFieldSetElement);
const receipt = requiredElement("#receipt", HTMLElement);
const receiptOutcome = requiredElement("#receipt-outcome", HTMLElement);
const receiptDate = requiredElement("#receipt-date", HTMLElement);
const receiptCollectionRow = requiredElement("#receipt-collection-row", HTMLElement);
const receiptCollection = requiredElement("#receipt-collection", HTMLElement);
const receiptContentsRow = requiredElement("#receipt-contents-row", HTMLElement);
const receiptContents = requiredElement("#receipt-contents", HTMLElement);
const captureContent = requiredElement("#capture-content", HTMLElement);
const captureLoadingModel = requiredElement(".capture-loading-model", HTMLElement);
const captureLoadingNote = requiredElement("#capture-loading-note", HTMLElement);
const offlinePanel = requiredElement("#offline", HTMLElement);
const offlineTitle = requiredElement("#offline-title", HTMLElement);
const offlineDetail = requiredElement("#offline-detail", HTMLElement);
const offlineOpen = requiredElement("#offline-open", HTMLButtonElement);
const manualFileInput = requiredElement("#manual-file", HTMLInputElement);
const attachDownload = requiredElement("#attach-download", HTMLButtonElement);
const manualFileName = requiredElement("#manual-file-name", HTMLElement);
const connectionStatus = requiredElement("#connection-status", HTMLElement);
const connectionTitle = requiredElement("#connection-title", HTMLElement);
const connectionDetail = requiredElement("#connection-detail", HTMLElement);
const connectionHostLabel = requiredElement("#connection-host", HTMLElement);
const connectionFeedback = requiredElement("#connection-feedback", HTMLElement);
const connectionPanel = requiredElement("#connection-panel", HTMLElement);
const connectionForm = requiredElement("#connection-form", HTMLFormElement);
const connectButton = requiredElement("#connect", HTMLButtonElement);
const openServerButton = requiredElement("#open-server", HTMLButtonElement);
const plainHttp = requiredElement("#plain-http", HTMLElement);
const plainHttpDetail = requiredElement("#plain-http-detail", HTMLElement);
const plainHttpConfirm = requiredElement("#plain-http-confirm", HTMLInputElement);
const marketplaceAccessRow = requiredElement("#marketplace-access-row", HTMLElement);
const marketplaceAccess = requiredElement("#marketplace-access", HTMLInputElement);
const editButton = requiredElement("#edit-connection", HTMLButtonElement);
const cancelButton = requiredElement("#cancel-edit", HTMLButtonElement);
const disconnectButton = requiredElement("#disconnect", HTMLButtonElement);
const captureSetup = requiredElement("#capture-setup", HTMLElement);
const captureEditorHint = requiredElement("#capture-editor-hint", HTMLElement);
const settingsConnection = requiredElement("#settings-connection", HTMLElement);
const connectionOverview = requiredElement("#connection-overview", HTMLElement);
const settingsServer = requiredElement("#settings-server", HTMLElement);
const settingsDevice = requiredElement("#settings-device", HTMLElement);
const settingsEdit = requiredElement("#settings-edit-connection", HTMLButtonElement);
const historyMessage = requiredElement("#history-message", HTMLElement);
const historyList = requiredElement("#history-list", HTMLElement);
const launcherEnabled = requiredElement("#launcher-enabled", HTMLInputElement);
const launcherOptions = requiredElement("#launcher-options", HTMLFieldSetElement);
const launcherPreview = requiredElement("#launcher-preview", HTMLElement);
const launcherSite = requiredElement("#launcher-site", HTMLButtonElement);
const launcherError = requiredElement("#launcher-settings-error", HTMLElement);
const apiSettingsButton = requiredElement("#open-api-settings", HTMLButtonElement);

runtimeMarker.textContent = `Version ${browser.runtime.getManifest().version}`;

const captureView = requiredElement("#view-capture", HTMLElement);
const tabPanels: Record<PopupTab, HTMLElement> = {
  capture: captureView,
  history: requiredElement("#view-history", HTMLElement),
  settings: requiredElement("#view-settings", HTMLElement),
};
const tabs = popupTabs(
  {
    capture: requiredElement("#tab-capture", HTMLButtonElement),
    history: requiredElement("#tab-history", HTMLButtonElement),
    settings: requiredElement("#tab-settings", HTMLButtonElement),
  },
  tabPanels,
  (tab, persist) => {
    activeTab = tab;
    if (persist) {
      revealContent(tabPanels[tab]);
      tabTouched = true;
      void browser.storage.set({ popupTab: tab }).catch(() => {});
    }
    renderTabContent();
    if (tab === "history") void refreshCaptureHistory();
  },
);

let activeTab: PopupTab = "capture";
let tabTouched = false;
let tabBeforeEdit: PopupTab = "capture";
let historyRequest = 0;
let historyOwner: string | null = null;
let historyTimer: ReturnType<typeof setTimeout> | undefined;
let launcher = defaultLauncherPreferences();
let permittedSite: string | null = null;
let activePage: Page | null = null;
let activeSource: Source = null;
let connectionState = "checking";
let connectedConfig: Config | null = null;
let offline: { config: Config; error: VaultAccessError } | null = null;
let connectedProfile: Profile | null = null;
let accessToken: string | null = null;
let editingConnection = false;
// Only one connection transition owns permission cleanup or storage publication.
// Cancel retires verification; the lock remains until its cleanup finishes.
type ConnectionAttempt = { controller: AbortController; phase: "verifying" | "publishing" };
let connectionAttempt: ConnectionAttempt | null = null;
let connectionLocked = false;

function lockConnection(locked: boolean) {
  connectionLocked = locked;
  setConnectionFormBusy(locked);
  editButton.disabled = locked;
  disconnectButton.disabled = locked;
  cancelButton.disabled = locked;
}
let importAccount: number | null = null;
let groupingSupported = false;
let importIntentSupported = false;
let importAgain = false;
let resumingImport = false;
let keyboardInUse = false;
document.addEventListener("keydown", () => (keyboardInUse = true), true);
document.addEventListener("click", (event) => (keyboardInUse = event.detail === 0), true);
let checkingImportContext = false;
let openingCheck = false;
let importContext: AbortController | null = null;
let importBusy = false;
/** Files are on their way, as opposed to still being looked up. */
let transferring = false;
/** Set while only PrintStash is working: where the user can watch it. */
let confirmingUrl: string | null = null;
let reportedBusy = false;
const captureOperations = new CaptureOperationOwner();
/** The confirmed publication and the adapter that discovered it. */
let pendingSelection: {
  draft: BrowserCaptureMessage;
  adapter: ProviderAdapter;
  prompt?: string;
} | null = null;
let gallerySelection: ReturnType<typeof galleryPicker> | null = null;
let coverPreviewUrl: string | undefined;
type ManualCapture =
  | { kind: "publication"; draft: BrowserCaptureMessage }
  | { kind: "direct"; url: string };
let pendingManualCapture: ManualCapture | null = null;
/** The popup's capture, restored once the window's connection is checked. */
let restoredCapture: DetachedCapture<ManualCapture> | null = null;

function isManualCapture(value: unknown): value is ManualCapture {
  if (typeof value !== "object" || value === null || !("kind" in value)) return false;
  if (value.kind === "direct") return "url" in value && typeof value.url === "string";
  return (
    value.kind === "publication" &&
    "draft" in value &&
    typeof value.draft === "object" &&
    value.draft !== null
  );
}

declare global {
  var __PRINTSTASH_CAPTURE_TIMEOUT_MS__: number | undefined;
}

const PERMISSION_CHECK_DEADLINE_MS = 10_000;
const CAPTURE_SETTINGS_DEADLINE_MS = 10_000;
const HISTORY_DEADLINE_MS = 10_000;
const HISTORY_REFRESH_MS = 3_000;
/** A server that is down may never refuse the connection; stop waiting for it. */
const VAULT_DEADLINE_MS = 10_000;

function captureTimeoutMs(defaultMs: number) {
  const configured = globalThis.__PRINTSTASH_CAPTURE_TIMEOUT_MS__;
  return typeof configured === "number" && Number.isFinite(configured) && configured > 0
    ? configured
    : defaultMs;
}

function diagnosticStatus(error: unknown, fallbackMessage = "Capture could not be completed.") {
  if (error instanceof CaptureFailure) {
    return {
      message: error.message,
      diagnosticCode: error.diagnosticCode,
      providerCode: error.providerCode,
    };
  }
  return { message: fallbackMessage, diagnosticCode: "capture_failed" as const };
}

function safeCaptureMessage(error: unknown) {
  if (
    error instanceof CaptureResponseError ||
    error instanceof CaptureFailure ||
    error instanceof UploadTooLargeError
  )
    return error.message;
  return "Capture could not be completed.";
}

function messageFrom(error: unknown) {
  return error instanceof Error ? error.message : "Something went wrong.";
}

function showStatus(
  message = "",
  kind: StatusKind = "",
  diagnosticCode?: string,
  providerCode?: string,
) {
  if (!message) {
    statusLabel.hidden = true;
    statusTitleText.textContent = "";
    statusMessage.textContent = "";
    statusDetails.hidden = true;
    statusCode.textContent = "";
    delete statusLabel.dataset.kind;
    return;
  }
  const presentation = buildStatusPresentation({
    message,
    kind,
    diagnosticCode,
    providerCode,
  });
  const entering = statusLabel.hidden === true;
  statusLabel.hidden = false;
  statusTitleText.textContent = presentation.title ?? "";
  statusTitle.hidden = kind !== "success";
  statusMessage.textContent = kind === "success" ? "" : presentation.message;
  statusMessage.hidden = kind === "success";
  statusDetails.hidden = !presentation.technicalCode;
  statusCode.textContent = presentation.technicalCode ?? "";
  if (kind) statusLabel.dataset.kind = kind;
  else delete statusLabel.dataset.kind;
  if (entering) revealContent(statusLabel);
}

/**
 * The bar and byte count sit outside the live status, so a screen reader hears
 * each step once rather than every byte update.
 */
function showTransfer(update: TransferUpdate | null) {
  transferPanel.hidden = update === null;
  if (update === null) {
    transferBar.style.removeProperty("--transfer-fraction");
    transferBar.setAttribute("aria-valuenow", "0");
    transferBytes.textContent = "";
    return;
  }
  transferBar.style.setProperty("--transfer-fraction", String(update.fraction));
  transferBar.setAttribute("aria-valuenow", String(Math.round(update.fraction * 100)));
  const { phase, loaded, total } = update;
  transferBytes.textContent =
    loaded === 0 && total === null
      ? ""
      : `${phase === "download" ? "Downloading" : "Sending"} ${progressLabel(loaded, total)}${
          phase === "upload" && total !== null && loaded === total ? " · awaiting confirmation" : ""
        }`;
}

function showLibraryProgress(added: number | undefined, total: number) {
  if (added === undefined || total < 2) return;
  const done = Math.min(added, total);
  transferPanel.hidden = false;
  transferBar.style.setProperty("--transfer-fraction", String(done / total));
  transferBar.setAttribute("aria-valuenow", String(Math.round((done / total) * 100)));
  transferBytes.textContent =
    done === total
      ? `${done} of ${total} files added · finishing`
      : `${done} of ${total} files added`;
}

function showDiagnosticStatus(error: unknown, fallbackMessage?: string) {
  const diagnostic = diagnosticStatus(error, fallbackMessage);
  showStatus(diagnostic.message, "error", diagnostic.diagnosticCode, diagnostic.providerCode);
}

function renderFileName(input: HTMLInputElement, display: HTMLElement) {
  const file = input.files?.[0];
  display.textContent = file ? file.name : "No file selected";
  display.title = file ? file.name : "";
}

function renderCover() {
  if (coverPreviewUrl) URL.revokeObjectURL(coverPreviewUrl);
  coverPreviewUrl = undefined;
  coverError.hidden = true;
  coverInput.removeAttribute("aria-invalid");
  try {
    const cover = selectedCaptureCover(coverInput.files?.[0]);
    if (cover) coverPreviewUrl = URL.createObjectURL(cover.file);
  } catch (error) {
    coverError.textContent = messageFrom(error);
    coverError.hidden = false;
    coverInput.setAttribute("aria-invalid", "true");
  }
  renderFileName(coverInput, coverFileName);
  const hasCover = Boolean(coverInput.files?.length);
  coverFileName.hidden = !hasCover;
  removeCover.hidden = !hasCover;
  gallerySelection?.setLocalCover?.(Boolean(coverPreviewUrl));
  renderImportAvailability();
}

function retireCapture() {
  captureOperations.retire();
  importContext?.abort();
  checkingImportContext = false;
  openingCheck = false;
  importAccount = null;
  groupingSupported = false;
  profilePieces.checked = false;
  importAgain = false;
  collection.reset();
  tagsInput.value = "";
  importBusy = false;
  transferring = false;
  confirmingUrl = null;
  setButtonBusy(captureButton, false);
  showTransfer(null);
  clearReview();
}

function clearReview() {
  coverInput.value = "";
  renderCover();
  clearCandidateSelection();
  clearManualFileSelection();
}

function recoverCaptureConnection() {
  retireCapture();
  clearInboxAction();
  accessToken = null;
  editingConnection = false;
  connectionPanel.hidden = false;
  cancelButton.hidden = true;
  renderConnection("error", { detail: "Reconnect PrintStash to continue importing." });
  showStatus();
}

function clearInboxAction() {
  inboxButton.hidden = true;
  importAgainButton.hidden = true;
  delete inboxButton.dataset.url;
  renderReceipt(null);
}

function clearGallery() {
  gallerySelection?.element.remove();
  gallerySelection = null;
  renderPageThumb();
}

function clearCandidateSelection() {
  clearGallery();
  clearFileSelection();
}

function clearFileSelection() {
  fileCount.textContent = "";
  showReviewPage(null);
  selectionMessage.hidden = true;
  pendingSelection = null;
  candidatePanel.hidden = true;
  files.clear();
  captureButton.textContent = "Send to PrintStash";
}

function clearManualFileSelection() {
  if (pendingManualCapture) clearGallery();
  pendingManualCapture = null;
  manualFileInput.value = "";
  renderFileName(manualFileInput, manualFileName);
  manualFilePanel.hidden = true;
  captureButton.textContent = "Send to PrintStash";
}

type ReceiptDetails = {
  date?: string;
  collection?: string | null;
  models?: number;
  grouped?: boolean;
};

function renderReceipt(outcome: string | null, details: ReceiptDetails = {}) {
  receipt.hidden = outcome === null;
  receipt.toggleAttribute("data-entering", outcome !== null);
  const { date, collection: name, models, grouped } = details;
  receiptOutcome.textContent = outcome ?? "";
  receiptDate.textContent = date ?? "";
  receiptCollectionRow.hidden = !name;
  receiptCollection.textContent = name ?? "";
  receiptCollection.title = name ?? "";
  receiptContentsRow.hidden = !models;
  receiptContents.textContent = models
    ? `${models} model${models === 1 ? "" : "s"}${grouped ? ", grouped" : ""}`
    : "";
}

receipt.addEventListener("animationend", () => receipt.removeAttribute("data-entering"));

function receiptDay(timestamp: string | undefined): string | undefined {
  if (!timestamp) return undefined;
  const day = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(timestamp) ? timestamp : `${timestamp}Z`);
  return Number.isNaN(day.getTime())
    ? undefined
    : day.toLocaleDateString(undefined, { dateStyle: "medium" });
}

function showCaptureOutcome(
  message: string,
  url: string,
  action: string,
  kind: StatusKind = "success",
  details: ReceiptDetails = {},
) {
  inboxButton.textContent = action;
  inboxButton.dataset.url = url;
  inboxButton.hidden = false;
  showStatus(message, kind);
  if (kind === "success") statusTitleText.textContent = message;
  if (activeSource && sourceLabel.textContent === `${activeSource} · Supported`)
    sourceLabel.textContent = activeSource;
  renderReceipt(kind === "success" ? message : null, details);
  renderImportAvailability();
  revealContent(captureView);
  if (keyboardInUse) inboxButton.focus();
}

function refreshOpenCapture(mode: "refresh" | "return") {
  const authorization = accessToken || connectedConfig?.deviceCredential;
  if (
    !connectedConfig ||
    !authorization ||
    !importIntentSupported ||
    importBusy ||
    editingConnection
  )
    return;
  void primeImportContext(connectedConfig, authorization, mode);
}

const announceCapture = sourceUpdates(
  extensionApi.runtime,
  () => activePage?.url,
  () => refreshOpenCapture("refresh"),
);

// A review completed in PrintStash itself sends no extension message. Check
// the receipt when the source tab returns, leaving an unsent selection alone.
document.addEventListener("visibilitychange", () => {
  if (document.hidden || !captureView.isConnected) return;
  if (activeTab === "history") void refreshCaptureHistory();
  if (
    !checkingImportContext &&
    importAgainButton.hidden &&
    connectedConfig &&
    inboxButton.dataset.url?.startsWith(connectedConfig.vault + "/inbox/")
  )
    refreshOpenCapture("return");
});

async function confirmCapture(
  url: string,
  capture: CaptureOperation<Config>,
  onReady: ImportIntent | undefined,
  expectedFiles = 0,
) {
  // The bytes have arrived; a full bar would read as finished while PrintStash imports.
  showTransfer(null);
  await rememberCapture(
    browser.storage,
    {
      vault: capture.config.vault,
      itemId: Number(new URL(url).pathname.split("/").at(-1)),
      title: (pageLabel.textContent ?? "").slice(0, 200),
    },
    capture.signal,
  ).catch(() => {});
  capture.assertCurrent();
  announceCapture();
  if (onReady === "import") {
    const itemId = Number(new URL(url).pathname.split("/").at(-1));
    confirmingUrl = url;
    showStatus("Importing into PrintStash…");
    renderImportAvailability();
    revealContent(captureContent);
    const deadline = Date.now() + 90_000;
    while (Date.now() < deadline) {
      let item;
      try {
        item = await capture.run((signal) =>
          captureProgress(capture.config.vault, capture.authorization, itemId, signal),
        );
      } catch (error) {
        // A cancelled status read has nothing left to report.
        capture.assertCurrent();
        if (error instanceof CaptureRetiredError || error instanceof CaptureAuthenticationError)
          throw error;
        break;
      }
      if (item.state === "completed" && item.completion !== "partial") {
        announceCapture();
        showCaptureOutcome(
          "Imported",
          captureHistoryUrl(capture.config.vault, { ...item, id: itemId }),
          "Open in PrintStash",
          "success",
          {
            date: "Just now",
            collection: item.collection_name,
            models: item.imported_models,
            grouped: Boolean(item.resulting_multipart_model_id),
          },
        );
        return;
      }
      if (
        item.state === "review" ||
        item.state === "failed" ||
        item.state === "completed" ||
        item.state === "dismissed"
      ) {
        announceCapture();
        const reason = captureRecoveryMessage(
          item.review_reason ?? item.error_code,
          "Check this capture in Pending Imports.",
        );
        showCaptureOutcome(reason, url, "Review in PrintStash", "error");
        return;
      }
      showLibraryProgress(item.imported_files, expectedFiles);
      await capture.run(() => new Promise((resolve) => setTimeout(resolve, 650)));
    }
    showCaptureOutcome(
      "Import started. Open PrintStash to check its progress.",
      url,
      "Open in PrintStash",
      "",
    );
    return;
  }
  showCaptureOutcome("Sent to Pending Imports", url, "Review in PrintStash");
}

async function primeImportContext(
  config: Config,
  authorization: string,
  mode: "initial" | "refresh" | "return" = "initial",
) {
  const controller = new AbortController();
  importContext?.abort();
  importContext = controller;
  checkingImportContext = true;
  openingCheck = mode === "initial" && !importBusy;
  resumingImport = false;
  renderImportAvailability();
  try {
    // Older servers can still restore a review from the toolbar without account defaults.
    if (!importIntentSupported) return;
    if (mode === "initial" || importAccount === null) {
      const account = await captureAccount(
        config.vault,
        authorization,
        controller.signal,
        captureTimeoutMs(CAPTURE_SETTINGS_DEADLINE_MS),
      );
      const defaults = await importPreferences.defaults(config.vault, account.id);
      if (controller.signal.aborted) return;
      importAccount = account.id;
      groupingSupported = account.grouping;
      groupParts.checked = defaults.grouped;
      collection.choose(defaults.collection);
      tagsInput.value = defaults.tags.join(", ");
    }
    if (!activePage?.url || !activeSource) return;
    const items = await previousCaptures(config.vault, authorization, activePage.url);
    if (controller.signal.aborted) return;
    if (mode === "return" && items.length === 0) {
      // Dismissed items disappear from source status. An unavailable server
      // throws instead, so a failed read leaves the existing link intact.
      clearInboxAction();
      clearReview();
      showStatus();
      return;
    }
    const previous = items.find((item) => item.state !== "failed" && item.state !== "dismissed");
    if (previous) {
      if (
        previous.state === "captured" &&
        (await canResumeCapture(config.vault, authorization, previous.id, controller.signal))
      ) {
        if (!controller.signal.aborted) resumingImport = true;
        return;
      }
      if (controller.signal.aborted) return;
      const url = captureHistoryUrl(config.vault, previous);
      if (
        mode === "return" &&
        previous.state === "review" &&
        url === inboxButton.dataset.url &&
        statusLabel.dataset.kind === "error"
      )
        return;
      if (mode !== "initial") {
        // Repeating a completed capture must open a new review. A hidden
        // panel can still hold an older, broader selection for the same model.
        clearInboxAction();
        clearReview();
        importAgain = false;
      }
      // Only a completed import can be repeated. The server rejects a second
      // submission while the first one is pending, including during review.
      if (previous.completion === "partial") {
        showCaptureOutcome(
          "Partially imported. Review the remaining files.",
          url,
          "Review in PrintStash",
          "error",
        );
      } else if (previous.state === "completed") {
        showCaptureOutcome("Already in PrintStash", url, "Open in PrintStash", "success", {
          date: receiptDay(previous.updated_at),
          collection: previous.collection_name,
          models: previous.imported_models,
          grouped: Boolean(previous.resulting_multipart_model_id),
        });
        importAgainButton.hidden = false;
      } else if (previous.state === "resolving" || previous.state === "importing") {
        showCaptureOutcome(
          "PrintStash is still processing this model.",
          url,
          "Open in PrintStash",
          "",
        );
      } else {
        showCaptureOutcome("This model is in Pending Imports.", url, "Review in PrintStash", "");
      }
    }
  } catch (error) {
    if (error instanceof CaptureAuthenticationError && !controller.signal.aborted) {
      // A reset or reinstalled server: ask to pair now, before a review that
      // could only fail on Import.
      recoverCaptureConnection();
    }
    // Otherwise the server still checks for an existing Pending Import at creation.
  } finally {
    if (openingCheck && importContext === controller && !controller.signal.aborted) {
      openingCheck = false;
      renderImportAvailability();
      revealContent(captureView);
    }
    if (restoredCapture && !controller.signal.aborted)
      await restoreDetachedCapture(controller.signal);
    if (importContext === controller && !controller.signal.aborted) {
      checkingImportContext = false;
      renderImportAvailability();
    }
  }
}

/** Continue where the toolbar popup stopped: same options, same attach step. */
async function restoreDetachedCapture(signal: AbortSignal) {
  const restored = restoredCapture;
  restoredCapture = null;
  if (!restored) return;
  if (inboxButton.dataset.url && !(restored.importAgain && !importAgainButton.hidden)) return;
  clearInboxAction();
  if (restored.collection) collection.choose(restored.collection);
  tagsInput.value = restored.tags;
  groupParts.checked = restored.grouped;
  profilePieces.checked = restored.pieces;
  importAgain = restored.importAgain;
  const deadlines = [signal, AbortSignal.timeout(captureTimeoutMs(PAGE_REQUEST_DEADLINE_MS))];
  if (restored.fileIds && isRichProvider(activeSource)) {
    // Adapters own transient download links. Rediscover them in the bound tab
    // and restore only the visitor's choices. Never start a transfer on open.
    const adapter = providerAdapter(activeSource);
    const draft = await runCaptureRequest(deadlines, (request) =>
      discoverPublication(adapter, request),
    ).catch(() => null);
    if (signal.aborted) return;
    if (!draft || browserCaptureRoute(draft) !== "candidate_confirmation") {
      showStatus("The listing could not be restored. Review the files again.", "error");
      return;
    }
    const images = importIntentSupported
      ? await runCaptureRequest(deadlines, (request) =>
          readGallery(draft, restored.tabId, request),
        ).catch(() => null)
      : [];
    if (signal.aborted) return;
    const choices = restoredCaptureSelection(draft, restored.fileIds);
    renderCandidateSelection(
      draft,
      adapter,
      choices,
      images,
      !importIntentSupported,
      restored.imageIds ?? [],
    );
    return;
  }
  if (restored.manual) {
    offerManualFile(restored.manual);
    showStatus("Choose the downloaded file to attach.");
    if (
      restored.manual.kind === "publication" &&
      restored.imageIds &&
      activePage?.id &&
      importIntentSupported
    ) {
      const { draft } = restored.manual;
      const tabId = activePage.id;
      const images = await runCaptureRequest(deadlines, (request) =>
        readGallery(draft, tabId, request),
      ).catch(() => null);
      if (signal.aborted || pendingManualCapture !== restored.manual) return;
      renderGallery(images, restored.imageIds);
    }
  }
}

/** Open the capture in its own window before a file dialog would close the toolbar popup. */
async function detachForFileDialog(input: HTMLInputElement): Promise<void> {
  const tabId = activePage?.id;
  const pageUrl = activePage?.url;
  if (tabId === undefined || !pageUrl) return;
  // Choosing a local file replaces the online selection. A cover keeps it.
  const manual: ManualCapture | null =
    input === manualFileInput && pendingSelection
      ? { kind: "publication", draft: pendingSelection.draft }
      : pendingManualCapture;
  await holdDetachedCapture(sessionStore, {
    tabId,
    pageUrl,
    manual:
      manual?.kind === "publication"
        ? { ...manual, draft: { ...manual.draft, candidates: [] } }
        : manual,
    ...(!manual && pendingSelection
      ? { fileIds: files.selectedFiles().map((file) => file.id) }
      : {}),
    ...(gallerySelection
      ? { imageIds: gallerySelection.selectedImages().map((image) => image.id) }
      : {}),
    importAgain,
    collection: collection.destination ?? null,
    tags: tagsInput.value,
    grouped: groupParts.checked,
    pieces: profilePieces.checked,
    savedAt: Date.now(),
  });
  const windows = (
    chrome as unknown as {
      windows: { create(details: object): Promise<unknown> };
    }
  ).windows;
  await windows.create({
    url: detachedCaptureUrl(location.href, tabId),
    type: "popup",
    width: 440,
    height: 760,
    focused: true,
  });
  window.close();
}

for (const input of [manualFileInput, coverInput]) {
  input.addEventListener("click", (event) => {
    if (!detachFilePickers || panelMode || windowTabId !== null || !activePage?.id) return;
    event.preventDefault();
    void detachForFileDialog(input).catch((error) =>
      showStatus(messageFrom(error), "error", "capture_file_window_failed"),
    );
  });
}

importAgainButton.addEventListener("click", () => {
  importAgain = true;
  clearInboxAction();
  showStatus();
  renderImportAvailability();
  captureButton.focus();
  captureButton.click();
});

reviewBeforeImporting.addEventListener("change", () => {
  void importPreferences.setReviewBeforeImporting(reviewBeforeImporting.checked);
  renderImportAvailability();
});

function renderManualFileSelection(draft: BrowserCaptureMessage) {
  offerManualFile({ kind: "publication", draft });
}

function offerManualFile(capture: ManualCapture) {
  // A refused download replaces the file, not the photos the user reviewed.
  if (capture.kind === "publication" && pendingSelection?.draft === capture.draft)
    clearFileSelection();
  else clearCandidateSelection();
  pendingManualCapture = capture;
  if (capture.kind === "publication") renderPublicationFacts(capture.draft);
  manualFilePanel.hidden = false;
  captureButton.textContent = manualActionLabel();
}

/**
 * Without a chosen file, a publication's import button tries the automatic
 * import again: the user may have signed in or passed the provider's check.
 */
function manualActionLabel() {
  return pendingManualCapture?.kind === "publication" && !manualFileInput.files?.length
    ? RECHECK_FILES
    : UPLOAD_FILE;
}

function selectedManualFile(): File {
  const file = manualFileInput.files?.item(0);
  if (!file)
    throw new CaptureFailure(
      "capture_manual_file_missing",
      "Choose a downloaded model file before uploading.",
      "attach_file",
    );
  return file;
}

type ReviewPage = "files" | "images";

/** The review is a summary; files and images each get a page of their own. */
function showReviewPage(page: ReviewPage | null) {
  const turned = (importPanel.dataset.page ?? null) !== page;
  if (page) importPanel.dataset.page = page;
  else delete importPanel.dataset.page;
  candidatePanel.hidden = page !== "files";
  changeFiles.setAttribute("aria-expanded", String(page === "files"));
  changeImages.setAttribute("aria-expanded", String(page === "images"));
  renderImportAvailability();
  if (turned) revealContent(captureContent);
}

function closeReviewPage() {
  const from = importPanel.dataset.page;
  if (!from) return;
  showReviewPage(null);
  (from === "files" ? changeFiles : changeImages).focus();
}

let knownCover: string | undefined;
let brokenCover: string | null = null;
pageThumb.addEventListener("error", () => {
  brokenCover = pageThumb.getAttribute("src");
  renderPageThumb();
});

function awaitingReview() {
  return (
    importIntentSupported &&
    isRichProvider(activeSource) &&
    !pendingSelection &&
    !pendingManualCapture &&
    !inboxButton.dataset.url &&
    !(importBusy && transferring)
  );
}

/** The cover chosen for the Model, so the summary shows what will be saved. */
function renderPageThumb() {
  const cover = gallerySelection?.selectedImages()[0];
  const chosen = coverPreviewUrl ?? cover?.previewUrl ?? cover?.url;
  if (chosen) knownCover = chosen;
  const wanted = chosen ?? (gallerySelection ? undefined : knownCover);
  const src = wanted === brokenCover ? undefined : wanted;
  pageThumb.hidden = !src && !awaitingReview();
  if (!src) pageThumb.removeAttribute("src");
  else if (pageThumb.getAttribute("src") !== src) pageThumb.src = src;
}

async function readGallery(draft: BrowserCaptureMessage, tabId: number, signal: AbortSignal) {
  const { provider, canonical_url: url } = draft.source;
  if (provider === "printables") return readPrintablesGallery(url, signal);
  const results = await browser.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: readSourceGalleryInMainWorld,
    args: [provider],
  });
  signal.throwIfAborted();
  return sourceGallery(url, results[0]?.result ?? []);
}

function renderGallery(images: SourceGalleryImage[] | null, restoredIds?: string[]) {
  clearGallery();
  if (images?.length === 0) return;
  gallerySelection = galleryPicker(images, restoredIds);
  if (coverPreviewUrl) gallerySelection.setLocalCover?.(true);
  candidatePanel.after(gallerySelection.element);
  gallerySelection.element.addEventListener("change", () => renderImportAvailability());
  gallerySelection.element.addEventListener("click", () => renderImportAvailability());
}

function renderCandidateSelection(
  capture: BrowserCaptureMessage,
  adapter: ProviderAdapter,
  defaults: CaptureSelection,
  images: SourceGalleryImage[] | null,
  showPicker: boolean,
  imageIds?: string[],
) {
  pendingSelection = {
    draft: capture,
    adapter,
    prompt: defaults.kind === "ambiguous" ? defaults.message : undefined,
  };
  candidateLegend.textContent = `Select ${activeSource} ${isPackageSource(activeSource) ? "packages" : "files"}`;
  files.setFiles(capture.candidates, defaults);
  renderGallery(images, imageIds);
  showReviewPage(showPicker || defaults.kind !== "selected" ? "files" : null);
  renderPublicationFacts(capture);
  captureButton.textContent = "Confirm and upload selected files";
  renderImportAvailability();
  revealContent(importPanel);
}

/** Use the publication's own title and creator, including in the file window. */
function renderPublicationFacts(capture: BrowserCaptureMessage) {
  const { title, creator_name: creator } = capture.source.fields;
  if (title) {
    pageLabel.textContent = title.value;
    pageLabel.title = title.value;
  }
  if (creator) sourceLabel.textContent = `${creator.value} · ${activeSource}`;
}

function setButtonBusy(button: HTMLButtonElement, busy: boolean, busyLabel = "Working…") {
  if (busy) {
    button.dataset.label = button.textContent;
    button.textContent = busyLabel;
    button.setAttribute("aria-busy", "true");
  } else {
    button.textContent = button.dataset.label || button.textContent;
    button.removeAttribute("aria-busy");
    delete button.dataset.label;
  }
  button.disabled = busy;
}

function setConnectionFormBusy(busy: boolean) {
  connectionForm.toggleAttribute("aria-busy", busy);
  for (const control of connectionForm.elements)
    if (control instanceof HTMLInputElement || control instanceof HTMLButtonElement)
      control.disabled = busy;
  setButtonBusy(connectButton, busy, "Connecting…");
}

function configFromForm() {
  const vault = normalizeVault(vaultInput.value);
  if (pairingMethod.checked) {
    const pairingCode = pairingCodeInput.value.trim();
    if (!pairingCode) throw new Error("Enter a pairing code.");
    if (!deviceNameInput.value.trim()) throw new Error("Enter a name for this browser.");
    return { vault, pairingCode, deviceName: deviceNameInput.value.trim() };
  }
  const username = usernameInput.value.trim();
  const apiKey = keyInput.value.trim();
  if (!username || !apiKey) throw new Error("Enter your username and named API key.");
  return { vault, username, apiKey };
}

function defaultBrowserName({ userAgent, platform }: Navigator) {
  const browserName = /Edg(?:A|iOS)?\//.test(userAgent)
    ? "Edge"
    : /Firefox|FxiOS/.test(userAgent)
      ? "Firefox"
      : /Chromium/.test(userAgent)
        ? "Chromium"
        : /Chrome|CriOS/.test(userAgent)
          ? "Chrome"
          : "Browser";
  const platformName = [
    [/CrOS/, "ChromeOS"],
    [/Android/, "Android"],
    [/iPhone|iPad|iPod/, "iOS"],
    [/Win/, "Windows"],
    [/Mac/, "macOS"],
    [/Linux/, "Linux"],
  ] as const;
  const os = platformName.find(([pattern]) => pattern.test(`${userAgent} ${platform}`))?.[1];
  return os ? `${browserName} on ${os}` : browserName;
}

const preferredBrowserName = defaultBrowserName(navigator);
deviceNameInput.value = preferredBrowserName;

function clearPairingError() {
  deviceNameError.hidden = true;
  deviceNameInput.removeAttribute("aria-invalid");
  pairingCodeInput.removeAttribute("aria-invalid");
}

function renderCredentialFields() {
  clearPairingError();
  pairingFields.hidden = apiKeyMethod.checked;
  apiKeyFields.hidden = pairingMethod.checked;
  connectButton.textContent = connectionActionLabel();
}

function connectionActionLabel() {
  if (editingConnection) return "Update connection";
  return pairingMethod.checked ? "Pair browser" : "Connect with API key";
}

function fillConnectionForm(config: Config | null) {
  vaultInput.value = config?.vault || "";
  deviceNameInput.value = config?.deviceName ?? preferredBrowserName;
  pairingCodeInput.value = "";
  usernameInput.value = config?.username || "";
  keyInput.value = config?.apiKey || "";
  const method = config?.username && config.apiKey ? apiKeyMethod : pairingMethod;
  method.checked = true;
  renderCredentialFields();
}

function permissionOrigin(config: Config) {
  const vault = new URL(config.vault);
  return isLocalVault(config.vault)
    ? `${vault.protocol}//${vault.hostname}/*`
    : `${vault.origin}/*`;
}

function hasBuiltInVaultPermission(config: Config) {
  const vault = new URL(config.vault);
  // These exact HTTP hosts are required by the extension manifest. Other
  // local addresses still use optional grants that Disconnect must remove.
  return vault.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(vault.hostname);
}

function connectionHost(config: Config) {
  try {
    return new URL(config.vault).host;
  } catch {
    return config.vault;
  }
}

function isPackageSource(source: Source) {
  return (
    source === "MakerWorld" ||
    source === "MakerWorld China" ||
    source === "Creality Cloud" ||
    source === "MakerOnline"
  );
}

function notifyLauncher(
  message:
    | { type: "printstash-hide-panel" | "printstash-panel-reset" }
    | { type: "printstash-panel-busy"; busy: boolean },
) {
  if (panelMode && activePage?.url)
    window.parent.postMessage(message, new URL(activePage.url).origin);
}

function renderImportAvailability() {
  const opening = openingCheck && activeSource !== null && !inboxButton.dataset.url;
  captureLoading.hidden = connectionState !== "checking" && !opening;
  captureLoadingModel.hidden = opening;
  captureLoadingNote.hidden = opening;
  const connected = connectionState === "connected" && connectedConfig;
  const readyConnection = connected && !editingConnection;
  const hasReceipt = Boolean(inboxButton.dataset.url);
  const canCapture = Boolean(readyConnection && activeSource && !hasReceipt);
  const needsDirectFile = pendingManualCapture?.kind === "direct";
  importPanel.hidden = !readyConnection || hasReceipt || opening;
  pageContext.hidden = !readyConnection || !activeSource || Boolean(importPanel.dataset.page);
  unsupportedPage.hidden = !readyConnection || Boolean(activeSource);
  preferenceFields.hidden = !canCapture || needsDirectFile;
  preferenceFields.disabled = (importBusy && transferring) || !canCapture;
  coverInput.disabled = importBusy;
  coverPicker.hidden = activeSource === "Direct file";
  const draft = pendingSelection?.draft;
  attachDownload.hidden = !canCapture || !draft;
  attachDownload.disabled = importBusy || checkingImportContext;
  const selected = draft ? files.selectedFiles() : [];
  const count = selected.length;
  const packageSource = isPackageSource(activeSource);
  const unit = packageSource ? "package" : "file";
  const awaiting = canCapture && awaitingReview();
  const unread = importBusy ? "Reading…" : "Not read yet";
  fileSummary.hidden = !canCapture || !(draft || awaiting);
  const total = draft?.candidates.length ?? 0;
  fileLabel.textContent = packageSource ? "Packages" : "Files";
  fileCount.textContent = draft ? `${count} of ${total}` : awaiting ? unread : "";
  filesTitle.textContent = draft ? `${count} of ${total} ${unit}${total === 1 ? "" : "s"}` : "";
  const pictures = gallerySelection?.element.querySelectorAll(".gallery-option input").length ?? 0;
  imageSummary.hidden = !canCapture || !(gallerySelection || awaiting);
  const selectedPhotos = gallerySelection?.selectedImages().length ?? 0;
  imageCount.textContent = awaiting
    ? unread
    : pictures
      ? `${selectedPhotos} of ${pictures}`
      : "Unavailable";
  changeImages.disabled = importBusy || checkingImportContext || !pictures;
  reviewRows.hidden = fileSummary.hidden && imageSummary.hidden;
  renderPageThumb();
  changeFiles.disabled = importBusy || checkingImportContext || !draft;
  candidatePanel.disabled = importBusy;
  if (gallerySelection) gallerySelection.element.disabled = importBusy;
  const grouped = groupingSupported && canCapture ? groupingDescription(selected) : null;
  groupingField.hidden = !grouped;
  piecesField.hidden =
    !grouped || !groupParts.checked || selected.filter((file) => file.profile).length < 2;
  groupingHint.textContent = grouped ?? "";
  const tooMany = count > CAPTURE_MAX_FILES;
  const tooManyImages = selectedPhotos + (coverPreviewUrl ? 1 : 0) > CAPTURE_MAX_IMAGES;
  let prompt: string | undefined;
  if (tooMany) prompt = `Choose up to ${CAPTURE_MAX_FILES} files.`;
  else if (tooManyImages)
    prompt = `Choose up to ${CAPTURE_MAX_IMAGES - 1} photos with a local cover, or remove the cover.`;
  else if (count === 0) prompt = pendingSelection?.prompt;
  else if (draft && selected.some((file) => file.fileType === "pack"))
    prompt = archiveNotice(draft);
  selectionMessage.hidden = !prompt;
  selectionMessage.textContent = prompt ?? "";
  captureButton.disabled =
    importBusy ||
    checkingImportContext ||
    !canCapture ||
    tooMany ||
    tooManyImages ||
    Boolean(draft && !count && importIntentSupported);
  if (!importBusy && importIntentSupported) {
    const legend = preferenceFields.querySelector("legend");
    if (legend) {
      legend.textContent = reviewBeforeImporting.checked
        ? "Suggestions for review"
        : "Import options";
    }
    captureButton.textContent = pendingManualCapture
      ? manualActionLabel()
      : resumingImport
        ? "Resume import"
        : !draft && isRichProvider(activeSource)
          ? "Review files and images"
          : reviewBeforeImporting.checked
            ? "Send to Pending Imports"
            : count > 1
              ? `Import ${count} files`
              : "Import";
  }
  cancelImportButton.hidden = !importBusy;
  const discovering = importBusy && !transferring;
  importHint.hidden =
    discovering ||
    (!importBusy &&
      (!pendingManualCapture ||
        needsDirectFile ||
        windowTabId !== null ||
        Boolean(manualFileInput.files?.length)));
  if (importBusy) {
    importHint.textContent = panelMode
      ? "You can hide this panel. Keep the source tab open."
      : "Keep this popup open until it finishes.";
  } else if (pendingManualCapture) {
    importHint.textContent = "Automatic download was unavailable.";
  }
  renderImportProgress(canCapture);
  const onPage = Boolean(importPanel.dataset.page) && canCapture && !importBusy;
  pageDone.hidden = !onPage;
  if (onPage) captureButton.hidden = true;
}

function groupingDescription(selected: { fileType: string; profile?: unknown }[]): string | null {
  const manual =
    pendingManualCapture?.kind === "publication" ? manualFileInput.files?.item(0) : null;
  const archive = manual
    ? /\.zip$/i.test(manual.name)
    : selected.some((file) => file.fileType === "pack");
  if (archive)
    return activeSource === "Printables"
      ? "STL files in this ZIP share one model. Each other file becomes a part."
      : "Each model in the ZIP becomes a part.";
  if (selected.length < 2) return null;
  const profiles = selected.filter((file) => file.profile).length;
  if (profiles > 1 && profilePieces.checked) return "Each file becomes a part.";
  if (profiles === selected.length) return "Print profiles become options of the same part.";
  return profiles > 1
    ? "Each file becomes a part. Print profiles become options of one part."
    : "Each file becomes a part.";
}

function chosenGrouping(): ImportGrouping | undefined {
  if (groupingField.hidden) return undefined;
  if (!groupParts.checked) return "separate";
  return !piecesField.hidden && profilePieces.checked ? "parts" : "multipart";
}

/** Once files are moving, the form gives way to what is happening to them. */
function renderImportProgress(canCapture: boolean) {
  const importing = importBusy && transferring;
  const started = importing && importPanel.dataset.importing === undefined;
  if (importing) importPanel.dataset.importing = confirmingUrl ? "confirming" : "sending";
  else delete importPanel.dataset.importing;
  importProgress.hidden = !importing;
  importProgressTitle.textContent = confirmingUrl
    ? "Adding to your library"
    : "Sending to PrintStash";
  captureButton.hidden = !canCapture || importing || openingCheck;
  openPendingButton.hidden = !(importing && confirmingUrl);
  cancelImportButton.textContent = confirmingUrl ? "Stop waiting" : "Cancel import";
  if (importing && confirmingUrl)
    importHint.textContent =
      "PrintStash has your files. Large models and many images can take a minute.";
  // The page panel keeps a running import's frame when the tab moves on.
  if (panelMode && importing !== reportedBusy && activePage?.url) {
    reportedBusy = importing;
    notifyLauncher({ type: "printstash-panel-busy", busy: importing });
  }
  if (started) {
    transferShownAt = performance.now();
    transferPanel.hidden = false;
    revealContent(captureView);
  }
}

function renderTabContent() {
  const showOverview = connectionState === "connected" && !editingConnection;
  const showSetupInCapture =
    activeTab === "capture" && connectionState !== "connected" && !editingConnection;
  const target = showSetupInCapture ? captureSetup : settingsConnection;
  if (connectionPanel.parentElement !== target) target.append(connectionPanel);
  const showOffline =
    offline !== null && activeTab === "capture" && connectionState !== "connected";
  offlinePanel.hidden = !showOffline;
  captureSetup.hidden = showOffline;
  connectionOverview.hidden = !showOverview;
  editButton.hidden = panelMode || !showOverview || activeTab === "settings";
  captureEditorHint.hidden = !editingConnection;
  if (showOverview && connectedConfig) {
    settingsServer.textContent = connectedConfig.vault;
    settingsDevice.textContent = connectedConfig.deviceName ?? preferredBrowserName;
  }
  renderImportAvailability();
}

function renderConnection(
  state: ConnectionState,
  { config, profile, detail }: { config?: Config; profile?: Profile | null; detail?: string } = {},
) {
  connectionState = state;
  connectionStatus.dataset.state = state;

  if (state === "connected") {
    if (!config) throw new Error("Connected state requires a configuration.");
    connectionTitle.textContent = "Connected";
    const identity =
      profile?.username || (config.deviceCredential ? "Paired browser" : config.username);
    const role = profile ? ` · ${profile.is_superuser ? "Admin" : "Member"}` : "";
    connectionDetail.textContent = `${identity} · ${connectionHost(config)}${role}`;
  } else if (state === "checking") {
    captureLoadingNote.textContent = config
      ? `Connecting to ${connectionHost(config)}…`
      : "Reading saved settings…";
    connectionTitle.textContent = "Checking…";
    connectionDetail.textContent =
      detail || (config ? connectionHost(config) : "Reading saved settings");
  } else if (state === "error") {
    connectionTitle.textContent = "Connection problem";
    connectionDetail.textContent = detail || "Review the URL and credentials below.";
  } else {
    connectionTitle.textContent = "Not connected";
    connectionDetail.textContent = detail || "Connect a PrintStash server to start importing.";
  }
  connectionStatus.title = connectionDetail.textContent;
  connectionHostLabel.hidden = !config;
  connectionHostLabel.textContent = config ? connectionHost(config) : "";
  connectionHostLabel.title = connectionHostLabel.textContent;
  connectionFeedback.hidden = state !== "error";
  connectionFeedback.textContent = state === "error" ? connectionDetail.textContent : "";

  const showConnectedActions = state === "connected";
  disconnectButton.hidden = !showConnectedActions || !editingConnection;
  renderTabContent();
  if (activeTab === "history") void refreshCaptureHistory();
}

function renderActivePage() {
  unsupportedDescription.textContent =
    activePage?.unsupportedReason ?? defaultUnsupportedDescription;
  const classified = activePage?.url ? classifyModelPage(activePage.url) : null;
  activeSource =
    classified === "Printables" ||
    classified === "MakerWorld" ||
    classified === "MakerWorld China" ||
    classified === "Thingiverse" ||
    classified === "Cults" ||
    classified === "MyMiniFactory" ||
    classified === "Thangs" ||
    classified === "Creality Cloud" ||
    classified === "MakerOnline" ||
    classified === "Direct file"
      ? classified
      : null;
  pageHost.hidden = true;
  if (activeSource === "Direct file" && activePage?.url) {
    const url = new URL(activePage.url);
    const filename = url.pathname.split("/").at(-1) ?? "";
    try {
      pageLabel.textContent = decodeURIComponent(filename);
    } catch {
      pageLabel.textContent = filename;
    }
    pageHost.textContent = url.host;
    pageHost.hidden = false;
  } else {
    pageLabel.textContent = activePage?.title
      ? modelTitleFromPageTitle(activePage.title, activeSource ?? "")
      : activePage?.url || "No active page";
  }
  pageLabel.title = pageLabel.textContent;
  sourceLabel.textContent = activeSource ? `${activeSource} · Supported` : "Unsupported source";
  sourceLabel.dataset.supported = activeSource ? "true" : "false";
  renderImportAvailability();
}

async function ensureVaultPermission(origins: string[], requestPermission: boolean) {
  const granted = requestPermission
    ? await browser.permissions.request({ origins })
    : await browser.permissions.contains({ origins });
  if (!granted) {
    throw new Error(
      requestPermission
        ? "Permission to contact this PrintStash server was not granted."
        : "Reconnect this server to restore its browser permission.",
    );
  }
}

/** The first address where the server answers; a pairing code is claimed only there. */
async function answeringCandidate(candidates: string[], fetchImpl: typeof fetch) {
  let failure: unknown = null;
  for (const vault of candidates) {
    try {
      return (await verifyVaultReachability({ vault, fetchImpl })).base;
    } catch (error) {
      if (!(error instanceof VaultAccessError && error.problem === "unreachable")) throw error;
      failure = error;
    }
  }
  throw failure;
}

/** Ask the background to add the page button once marketplace access arrives. */
function requestMarketplacePanels() {
  void requestPanelsOnGrant(sessionStore, MARKETPLACE_ORIGINS).catch(() => {});
}

async function establishConnection(
  config: Config,
  {
    requestPermission,
    persist,
    candidates = [config.vault],
    marketplaces = false,
    resumed = false,
  }: {
    requestPermission: boolean;
    persist: boolean;
    /** Addresses to try in order for what the user typed. */
    candidates?: string[];
    /** Grant every supported marketplace in the same browser prompt. */
    marketplaces?: boolean;
    /** Finishing an attempt whose popup Chrome closed for the prompt. */
    resumed?: boolean;
  },
) {
  if (connectionLocked) return false;
  const attempt: ConnectionAttempt = { controller: new AbortController(), phase: "verifying" };
  connectionAttempt = attempt;
  const signal = attempt.controller.signal;
  const fetchImpl: typeof fetch = async (input, options) => {
    signal.throwIfAborted();
    const deadline = AbortSignal.timeout(captureTimeoutMs(VAULT_DEADLINE_MS));
    const result = await vaultFetch(input, {
      ...options,
      signal: AbortSignal.any([signal, deadline]),
    });
    signal.throwIfAborted();
    return result;
  };
  const previous = connectedConfig
    ? { config: connectedConfig, profile: connectedProfile, token: accessToken }
    : null;
  const preservePrevious = Boolean(previous && editingConnection);
  retireCapture();
  offline = null;
  renderConnection("checking", { config });
  lockConnection(true);
  cancelButton.disabled = !preservePrevious;
  showStatus();
  renderOpenServer(null);
  const candidateOrigins = [...new Set(candidates.map((vault) => permissionOrigin({ vault })))];
  const ownsPermissions = requestPermission || resumed;
  let held: Promise<void> = Promise.resolve();
  try {
    if (requestPermission) {
      if (marketplaces) requestMarketplacePanels();
      // Not awaited yet: the prompt must open within this click's activation.
      held = holdPendingConnection(sessionStore, {
        ...config,
        candidates,
        expiresAt: Date.now() + PENDING_CONNECTION_MS,
      }).catch(() => {});
    }
    // One prompt: every address to try, plus the marketplaces when chosen.
    try {
      await ensureVaultPermission(
        requestPermission && marketplaces
          ? [...candidateOrigins, ...ALL_MARKETPLACE_ACCESS_ORIGINS]
          : candidateOrigins,
        requestPermission,
      );
    } finally {
      // The popup survived the prompt, so nothing needs finishing later.
      if (requestPermission) {
        await held;
        await takePendingConnection(sessionStore).catch(() => null);
      }
    }
    signal.throwIfAborted();
    if (candidates.length > 1) {
      config = { ...config, vault: await answeringCandidate(candidates, fetchImpl) };
      signal.throwIfAborted();
    }
    let verified;
    let normalized;
    if (config.pairingCode) {
      verified = await claimBrowserPairing({
        fetchImpl,
        vault: config.vault,
        code: config.pairingCode,
        name: config.deviceName,
      });
      normalized = {
        vault: verified.base,
        deviceCredential: verified.deviceCredential,
        deviceName: config.deviceName,
      };
    } else if (config.deviceCredential) {
      verified = await verifyVaultReachability({ vault: config.vault, fetchImpl });
      normalized = { ...config, vault: verified.base };
    } else {
      verified = await verifyVaultConnection({
        fetchImpl,
        vault: config.vault,
        username: config.username || "",
        apiKey: config.apiKey || "",
      });
      normalized = {
        vault: verified.base,
        username: config.username || "",
        apiKey: config.apiKey || "",
      };
    }

    // Parsing the response body is asynchronous too; retirement is checked
    // again at the publication boundary, after every verification response.
    signal.throwIfAborted();
    attempt.phase = "publishing";
    cancelButton.disabled = true;
    if (persist) {
      const credentials: Config = normalized;
      await clearConnectionDraft(browser.storage).catch(() => {});
      // One set publishes the vault and its credential kind together. Nulls
      // erase inactive secrets; initialization only accepts string credentials.
      await browser.storage.set({
        vault: credentials.vault,
        // A new pairing can belong to another account on the same server.
        // Drop its predecessor's titles in the same write as the credentials.
        recentCaptures: [],
        username: credentials.username ?? null,
        apiKey: credentials.apiKey ?? null,
        deviceCredential: credentials.deviceCredential ?? null,
        ...(credentials.deviceName || previous?.config.deviceName
          ? { deviceName: credentials.deviceName ?? null }
          : {}),
      });
    }

    if (previous && permissionOrigin(previous.config) !== permissionOrigin(normalized)) {
      await browser.permissions
        .remove({ origins: [permissionOrigin(previous.config)] })
        .catch(() => false);
    }
    // The other address was asked only to find where the server answers.
    const unused = candidateOrigins.filter(
      (origin) =>
        origin !== permissionOrigin(normalized) &&
        (!previous || origin !== permissionOrigin(previous.config)),
    );
    if (ownsPermissions && unused.length)
      await browser.permissions.remove({ origins: unused }).catch(() => false);

    connectedConfig = normalized;
    const verifiedConnection = verified as {
      user?: Profile;
      accessToken?: string;
      importIntent?: true;
    };
    importIntentSupported = verifiedConnection.importIntent === true;
    collection.setDefaultLabel(
      importIntentSupported ? "New collection from title" : "Choose in Pending Imports",
    );
    connectedProfile = verifiedConnection.user || null;
    accessToken = verifiedConnection.accessToken || null;
    if (persist) clearInboxAction();
    const wasEditing = editingConnection;
    editingConnection = false;
    connectionPanel.hidden = true;
    cancelButton.hidden = true;
    disconnectButton.hidden = true;
    fillConnectionForm(normalized);
    renderConnection("connected", { config: normalized, profile: verifiedConnection.user });
    if (wasEditing) tabs.select(tabBeforeEdit);
    const captureAuthorization = accessToken ?? normalized.deviceCredential;
    if ((importIntentSupported || restoredCapture) && captureAuthorization)
      void primeImportContext(normalized, captureAuthorization);
    return true;
  } catch (error) {
    let previousOrigin = null;
    try {
      previousOrigin = previous ? permissionOrigin(previous.config) : null;
    } catch {
      // Invalid legacy settings have no origin permission to clean up.
    }
    const failedOrigins = candidateOrigins.filter((origin) => origin !== previousOrigin);
    // A sign-in page or an unaccepted certificate is fixed in a tab and then
    // retried; keep that server's grant so the retry needs no second prompt.
    if (ownsPermissions && failedOrigins.length && !(error instanceof VaultAccessError)) {
      await browser.permissions.remove({ origins: failedOrigins }).catch(() => false);
    }
    if (signal.aborted) return false;
    if (preservePrevious && previous) {
      connectedConfig = previous.config;
      connectedProfile = previous.profile;
      accessToken = previous.token;
      renderConnection("connected", { config: previous.config, profile: previous.profile });
    } else {
      connectedConfig = null;
      connectedProfile = null;
      accessToken = null;
      renderConnection(error instanceof PairingValidationError ? "disconnected" : "error", {
        detail: messageFrom(error),
      });
      renderOpenServer(error);
    }
    connectionPanel.hidden = false;
    throw error;
  } finally {
    connectionAttempt = null;
    lockConnection(false);
    connectButton.textContent = connectionActionLabel();
  }
}

function isRichProvider(source: Source): source is Exclude<Source, "Direct file" | null> {
  return (
    source === "Printables" ||
    source === "MakerWorld" ||
    source === "MakerWorld China" ||
    source === "Thingiverse" ||
    source === "Cults" ||
    source === "MyMiniFactory" ||
    source === "Thangs" ||
    source === "Creality Cloud" ||
    source === "MakerOnline"
  );
}
function providerPage(signal: AbortSignal, tab = activePage): ProviderPage | null {
  if (!tab?.id || !tab.url) return null;
  return createProviderPage({
    browser,
    tabId: tab.id,
    url: tab.url,
    title: tab.title ?? "",
    signal,
    defaultDeadlineMs: captureTimeoutMs(PAGE_REQUEST_DEADLINE_MS),
    notify: (message) => showStatus(message),
  });
}

/** Read the publication through its adapter; an unexpected failure offers a manual file. */
async function discoverPublication(
  adapter: ProviderAdapter,
  signal: AbortSignal,
): Promise<BrowserCaptureMessage | null> {
  const page = providerPage(signal);
  if (!page) return null;
  try {
    return await adapter.discover(page, await readVisiblePage(page));
  } catch (error) {
    if (error instanceof CaptureFailure || error instanceof CaptureRetiredError || isAbort(error))
      throw error;
    return manualDraftFor();
  }
}

/** A draft for the active publication that asks for a downloaded file. */
function manualDraftFor(failure?: CaptureFailure): BrowserCaptureMessage | null {
  if (!activePage?.url || !isRichProvider(activeSource)) return null;
  return manualFileDraft(
    activeSource,
    { url: activePage.url, title: activePage.title ?? "" },
    failure?.message ?? manualFileInstruction(activeSource),
    failure?.jsonLd ?? [],
  );
}

async function takePreparedSetup(page: Page) {
  if (
    page.id === undefined ||
    !page.url ||
    !Number.isInteger(page.id) ||
    !/^https?:/i.test(page.url)
  )
    return null;
  const tabId = page.id;
  const pageUrl = page.url;
  try {
    const results = await browser.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: (storageKey) => {
        const value = window.sessionStorage.getItem(storageKey);
        if (value) window.sessionStorage.removeItem(storageKey);
        return value;
      },
      args: [BROWSER_EXTENSION_SETUP_STORAGE_KEY],
    });
    return parseBrowserExtensionSetup(results[0]?.result, pageUrl);
  } catch {
    return null;
  }
}

pairingMethod.addEventListener("change", renderCredentialFields);
apiKeyMethod.addEventListener("change", renderCredentialFields);
attachDownload.addEventListener("click", () => manualFileInput.click());
groupParts.addEventListener("change", renderImportAvailability);
profilePieces.addEventListener("change", renderImportAvailability);
manualFileInput.addEventListener("change", () => {
  // Keep the reviewed file selection until the native dialog returns a file.
  if (pendingSelection && !importBusy && manualFileInput.files?.length) {
    renderManualFileSelection(pendingSelection.draft);
    manualFileInput.focus();
  }
  renderFileName(manualFileInput, manualFileName);
  if (pendingManualCapture && !importBusy) {
    captureButton.textContent = manualActionLabel();
    if (manualFileInput.files?.length) showStatus();
  }
  renderImportAvailability();
});
coverInput.addEventListener("change", renderCover);
removeCover.addEventListener("click", () => {
  coverInput.value = "";
  renderCover();
  coverInput.focus();
});
deviceNameInput.addEventListener("input", clearPairingError);
// The popup closes while the user copies a pairing code; keep what they typed.
function rememberConnectionDraft() {
  if (connectionState === "connected" && !editingConnection) return;
  void saveConnectionDraft(browser.storage, {
    vault: vaultInput.value,
    method: apiKeyMethod.checked ? "api-key" : "pairing",
    deviceName: deviceNameInput.value,
    username: usernameInput.value,
  }).catch(() => {});
}
for (const control of [vaultInput, deviceNameInput, usernameInput, pairingMethod, apiKeyMethod])
  control.addEventListener(
    control instanceof HTMLInputElement && control.type === "radio" ? "change" : "input",
    rememberConnectionDraft,
  );
pairingCodeInput.addEventListener("input", clearPairingError);
vaultInput.addEventListener("input", () => {
  plainHttp.hidden = true;
  plainHttpConfirm.checked = false;
});

let openServerUrl: string | null = null;
/** Offer the page the user must open: a sign-in page or a certificate to accept. */
function renderOpenServer(error: unknown) {
  openServerUrl = error instanceof VaultAccessError ? error.url : null;
  openServerButton.hidden = openServerUrl === null;
  openServerButton.textContent =
    error instanceof VaultAccessError && error.problem === "sign_in"
      ? "Open sign-in page"
      : "Open server in a tab";
}
openServerButton.addEventListener("click", () => {
  if (openServerUrl) void browser.tabs.create({ url: openServerUrl });
});
requiredElement("#retry-connection", HTMLButtonElement).addEventListener("click", () => {
  if (offline) void connectSaved(offline.config);
});
offlineOpen.addEventListener("click", () => {
  if (offline) void browser.tabs.create({ url: offline.error.url });
});
requiredElement("#offline-change", HTMLButtonElement).addEventListener("click", () => {
  offline = null;
  renderTabContent();
  vaultInput.focus();
});

/** Finish a connection whose popup Chrome closed while asking for access. */
async function resumePendingConnection(pending: PendingConnection) {
  const { candidates, expiresAt: _expiresAt, ...config } = pending;
  const origins = [...new Set(candidates.map((vault) => permissionOrigin({ vault })))];
  if (!(await browser.permissions.contains({ origins }).catch(() => false))) return false;
  vaultInput.value = config.vault;
  if (config.deviceName) deviceNameInput.value = config.deviceName;
  connectionPanel.hidden = false;
  lockConnection(false);
  try {
    if (
      await establishConnection(config, {
        requestPermission: false,
        persist: true,
        candidates,
        resumed: true,
      })
    )
      showStatus("Access allowed. This browser is connected and ready to import.");
  } catch {
    // establishConnection shows why the connection failed.
  }
  return true;
}

/** The marketplace switch disappears once every marketplace is granted. */
async function renderMarketplaceAccess() {
  const granted = await browser.permissions
    .contains({ origins: [...ALL_MARKETPLACE_ACCESS_ORIGINS] })
    .catch(() => false);
  marketplaceAccessRow.hidden = granted;
}

function showConnectionFeedback(message: string) {
  connectionFeedback.textContent = message;
  connectionFeedback.hidden = false;
}

connectionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (connectionLocked) return;
  clearPairingError();
  connectionFeedback.hidden = true;
  let config: Config;
  let candidates: string[];
  try {
    config = configFromForm();
    candidates = vaultCandidates(vaultInput.value);
  } catch (error) {
    showConnectionFeedback(messageFrom(error));
    return;
  }
  if (isPlainHttpToPublicHost(config.vault) && !plainHttpConfirm.checked) {
    plainHttpDetail.textContent = `${new URL(config.vault).host} is not on your local network, and HTTP sends the pairing code and this browser's key unencrypted. Use https:// if the server has a certificate.`;
    plainHttp.hidden = false;
    plainHttpConfirm.focus();
    return;
  }
  try {
    if (
      await establishConnection(config, {
        requestPermission: true,
        persist: true,
        candidates,
        marketplaces: !marketplaceAccessRow.hidden && marketplaceAccess.checked,
      })
    ) {
      showStatus("Connection verified. This browser is ready to import.");
    }
  } catch (error) {
    if (error instanceof PairingValidationError) {
      const field = error.field === "name" ? deviceNameInput : pairingCodeInput;
      field.setAttribute("aria-invalid", "true");
      if (error.field === "name") {
        deviceNameError.textContent = error.message;
        deviceNameError.hidden = false;
      } else {
        showConnectionFeedback(error.message);
      }
      field.focus();
    } else if (connectionState === "connected") {
      showStatus(`Connection was not updated. ${messageFrom(error)}`, "error");
    }
  }
});

function openConnectionEditor() {
  if (connectionLocked) return;
  tabBeforeEdit = activeTab;
  editingConnection = true;
  collection.close();
  clearInboxAction();
  connectionPanel.hidden = false;
  editButton.hidden = true;
  cancelButton.hidden = false;
  disconnectButton.hidden = false;
  connectButton.textContent = connectionActionLabel();
  tabs.select("settings");
  showStatus();
  vaultInput.focus();
}

editButton.addEventListener("click", openConnectionEditor);
settingsEdit.addEventListener("click", openConnectionEditor);
// Editing asks the browser for a server grant, which a frame inside a page cannot.
settingsEdit.hidden = panelMode;

cancelButton.addEventListener("click", () => {
  if (connectionLocked && connectionAttempt?.phase !== "verifying") return;
  connectionAttempt?.controller.abort();
  editingConnection = false;
  fillConnectionForm(connectedConfig);
  connectionPanel.hidden = Boolean(connectedConfig);
  cancelButton.hidden = true;
  disconnectButton.hidden = true;
  renderConnection("connected", {
    config: connectedConfig ?? undefined,
    profile: connectedProfile,
  });
  tabs.select(tabBeforeEdit);
  showStatus();
});

disconnectButton.addEventListener("click", async () => {
  if (connectionLocked) return;
  lockConnection(true);
  const previous = connectedConfig;
  retireCapture();
  const builtInPermission = previous ? hasBuiltInVaultPermission(previous) : false;
  try {
    await browser.storage.remove([
      "apiKey",
      "username",
      "deviceCredential",
      "deviceName",
      "recentCaptures",
    ]);
  } catch (error) {
    showStatus(`Couldn't remove the stored browser credential. ${messageFrom(error)}`, "error");
    lockConnection(false);
    return;
  }

  let permissionStillGranted = false;
  if (previous && !builtInPermission) {
    const origins = [permissionOrigin(previous)];
    try {
      await browser.permissions.remove({ origins });
      permissionStillGranted = await browser.permissions.contains({ origins });
    } catch {
      permissionStillGranted = true;
    }
  }
  connectedConfig = null;
  connectedProfile = null;
  accessToken = null;
  editingConnection = false;
  fillConnectionForm({ vault: vaultInput.value });
  clearInboxAction();
  clearCandidateSelection();
  clearManualFileSelection();
  connectionPanel.hidden = false;
  cancelButton.hidden = true;
  disconnectButton.hidden = true;
  renderConnection("disconnected");
  lockConnection(false);
  showStatus(
    permissionStillGranted
      ? "Disconnected and removed the stored browser credential, but Chrome kept the server permission. Remove it from the extension's site access settings."
      : builtInPermission
        ? "Disconnected. The stored browser credential was removed; built-in loopback access contains no credentials."
        : "Disconnected. The stored browser credential and server permission were removed from this browser.",
    permissionStillGranted ? "error" : "",
  );
});

apiSettingsButton.addEventListener("click", () => {
  try {
    const base = normalizeVault(vaultInput.value);
    browser.tabs.create({ url: `${base}/settings?section=imports` });
  } catch (error) {
    showStatus(messageFrom(error), "error");
  }
});

async function searchCollections(query: string) {
  const authorization = accessToken || connectedConfig?.deviceCredential;
  if (importBusy || !connectedConfig || !authorization) throw new CaptureRetiredError();
  const operation = suggestionOperations.begin(connectedConfig, authorization);
  try {
    return await operation.run((signal) =>
      captureDestinations({ vault: operation.config.vault, authorization, query, signal }),
    );
  } catch (error) {
    if (!suggestionOperations.isCurrent(operation)) throw new CaptureRetiredError();
    if (error instanceof CaptureAuthenticationError) {
      recoverCaptureConnection();
      throw new CaptureRetiredError();
    }
    throw error;
  } finally {
    suggestionOperations.finish(operation);
  }
}

async function rememberCaptureDefaults(config: Config, tags: string[]) {
  if (importAccount === null) return;
  await importPreferences
    .saveDefaults(config.vault, importAccount, {
      collection: collection.destination,
      tags,
      grouped: groupParts.checked,
    })
    .catch(() => {});
}

const CANCEL_SETTLE_MS = 800;
let transferShownAt = 0;

function repeatsPreviousPress(event: MouseEvent) {
  return event.detail > 1;
}

captureButton.addEventListener("click", (event) => {
  if (!repeatsPreviousPress(event)) void runCapture();
});
changeFiles.addEventListener("click", () => {
  const open = candidatePanel.hidden === true;
  showReviewPage(open ? "files" : null);
  if (open) files.focus();
});
changeImages.addEventListener("click", () => {
  const open = importPanel.dataset.page !== "images";
  showReviewPage(open ? "images" : null);
  if (open) gallerySelection?.element.querySelector("input")?.focus();
});
filesBack.addEventListener("click", closeReviewPage);
pageDone.addEventListener("click", closeReviewPage);

async function runCapture() {
  if (!connectedConfig || connectionState !== "connected") {
    showStatus("Connect PrintStash before importing.", "error");
    return;
  }
  if (importBusy || checkingImportContext || captureButton.disabled) return;
  if (!coverError.hidden) {
    coverInput.focus();
    return;
  }
  const config = { ...connectedConfig };
  const authorization = accessToken || config.deviceCredential;
  if (!authorization) {
    showStatus("The browser connection expired. Connect PrintStash again.", "error");
    return;
  }
  collection.close();
  if (pendingManualCapture?.kind === "publication" && !manualFileInput.files?.length)
    clearManualFileSelection();
  const capture = captureOperations.begin(config, authorization);
  let focusReview = false;
  importBusy = true;
  const discovering = isRichProvider(activeSource) && !pendingSelection && !pendingManualCapture;
  transferring = !discovering;
  setButtonBusy(captureButton, true, discovering ? "Finding files and images…" : "Sending…");
  renderImportAvailability();
  showStatus();
  try {
    const onReady: ImportIntent | undefined = importIntentSupported
      ? reviewBeforeImporting.checked
        ? "review"
        : "import"
      : undefined;
    const preferences = {
      onReady,
      importAgain,
      collectionId: collection.id,
      tags: captureTags(tagsInput.value),
      grouping: chosenGrouping(),
      cover: selectedCaptureCover(coverInput.files?.[0]),
    };
    const selectedImages = gallerySelection?.selectedImages() ?? [];
    const transport: CaptureTransport = {
      ...preferences,
      legacyServer: !importIntentSupported,
      vault: capture.config.vault,
      authorization: capture.authorization,
      storage: browser.storage,
      gallery: selectedImages.map((image) => ({
        id: image.id,
        filename: image.filename,
        download: (signal) => downloadSourceImage(image, signal),
      })),
      signal: capture.signal,
      transferProgress: (update) => {
        capture.assertCurrent();
        showTransfer(update);
      },
      progress: (message) => {
        capture.assertCurrent();
        showStatus(message);
      },
    };
    // Ask for every host this marketplace can use while the import click can
    // still open Chrome's prompt. A prompt shown after a lookup can retire the
    // toolbar popup or arrive after the click's activation has expired.
    const provider = activePage?.url ? sourcePublication(activePage.url)?.code : undefined;
    const permissionDeadline = captureTimeoutMs(PERMISSION_CHECK_DEADLINE_MS);
    if (provider && !pendingManualCapture)
      await ensureOriginPermissions(
        browser.permissions,
        marketplaceAccessOrigins(provider),
        "publication",
        permissionDeadline,
      );
    const imageOrigins = [
      ...new Set(selectedImages.map((image) => `${new URL(image.url).origin}/*`)),
    ];
    if (imageOrigins.length)
      await ensureOriginPermissions(
        browser.permissions,
        imageOrigins,
        pendingManualCapture ? "local_file_photos" : "publication",
        permissionDeadline,
      );
    capture.assertCurrent();
    // After the permission prompt, which needs the click's activation.
    if (await followMovedTab()) return;
    capture.assertCurrent();
    if (pendingManualCapture) {
      const manual = pendingManualCapture;
      const title = pageLabel.textContent;
      const file = selectedManualFile();
      const receipt =
        manual.kind === "direct"
          ? await capture.run((signal) =>
              captureDirectFile({
                vault: capture.config.vault,
                authorization,
                sourceUrl: manual.url,
                title,
                file: {
                  id: "direct",
                  file,
                  filename: file.name,
                  mediaType: file.type || "application/octet-stream",
                },
                // One file: its bytes are the whole transfer.
                fetchImpl: captureTransferFetch((loaded, total) => {
                  capture.assertCurrent();
                  showTransfer({
                    fraction: total ? Math.min(1, loaded / total) : 0,
                    phase: "upload",
                    loaded,
                    total,
                  });
                }),
                signal,
              }),
            )
          : await capture.run(() =>
              transferManualFile({ draft: manual.draft, file, transport: { ...transport, title } }),
            );
      clearManualFileSelection();
      await rememberCaptureDefaults(capture.config, preferences.tags);
      await confirmCapture(
        captureReviewUrl(capture.config.vault, receipt),
        capture,
        manual.kind === "direct" ? undefined : onReady,
      );
      return;
    }
    const selection = pendingSelection;
    if (selection) {
      const selected = files.selectedFiles();
      if (selected.length === 0) {
        showStatus("Select at least one file to upload.", "error");
        return;
      }
      const page = providerPage(capture.signal);
      if (!page)
        throw new CaptureFailure(
          "capture_tab_unavailable",
          "The source tab is no longer available. Reopen the publication and import again.",
          "retry",
        );
      const expectedFiles = selected.some((file) => file.fileType === "pack") ? 0 : selected.length;
      const receipt = await capture.run(() =>
        transferSelection({
          adapter: selection.adapter,
          page,
          draft: selection.draft,
          selected,
          transport: {
            ...transport,
            title: selection.draft.source.fields.title?.value.slice(0, 255) || activePage?.title,
          },
        }),
      );
      clearCandidateSelection();
      await rememberCaptureDefaults(capture.config, preferences.tags);
      await confirmCapture(
        captureReviewUrl(capture.config.vault, receipt),
        capture,
        onReady,
        expectedFiles,
      );
      return;
    }
    const adapter = isRichProvider(activeSource) ? providerAdapter(activeSource) : null;
    const visibleCapture = adapter
      ? await capture.run((signal) => discoverPublication(adapter, signal))
      : null;
    capture.assertCurrent();
    const captureRoute = browserCaptureRoute(visibleCapture);
    let images: SourceGalleryImage[] | null = [];
    if (
      visibleCapture &&
      importIntentSupported &&
      activePage?.id &&
      (captureRoute === "candidate_confirmation" ||
        visibleCapture.manual_file?.gallery === "opt_in")
    ) {
      const tabId = activePage.id;
      try {
        images = await capture.run((signal) => readGallery(visibleCapture, tabId, signal));
      } catch {
        capture.assertCurrent();
        images = null;
      }
      capture.assertCurrent();
    }
    if (captureRoute === "manual_file") {
      if (!visibleCapture) throw new Error("The active tab has no normalized capture source.");
      renderManualFileSelection(visibleCapture);
      renderGallery(images, []);
      showStatus(visibleCapture.message || manualFileInstruction());
      return;
    }
    if (captureRoute === "candidate_confirmation") {
      if (!visibleCapture || !adapter)
        throw new Error("The active tab has no normalized capture source.");
      if (!activePage?.url) throw new Error("The active tab has no capture URL.");
      const defaults = defaultCaptureSelection(visibleCapture, activePage.url);
      try {
        renderCandidateSelection(visibleCapture, adapter, defaults, images, !onReady);
      } catch (error) {
        throw new CaptureFailure(
          "capture_candidate_render_failed",
          "The provider files could not be shown. Choose a downloaded file to attach it in Pending Imports.",
          "attach_file",
          { cause: error },
        );
      }
      focusReview = true;
      return;
    }
    const pageUrl = activePage?.url;
    if (!pageUrl) throw new Error("The active tab has no capture URL.");
    transferring = true;
    renderImportAvailability();
    const result = await capture.run((signal) =>
      captureModelPage({
        ...capture.config,
        accessToken: capture.authorization,
        signal,
        pageUrl,
        title: pageLabel.textContent,
        collectionId: preferences.collectionId,
        tags: preferences.tags,
        onReady,
        importAgain,
        captureSource: visibleCapture?.source,
      }),
    );
    await rememberCaptureDefaults(capture.config, preferences.tags);
    await confirmCapture(result.inboxUrl, capture, onReady);
  } catch (error) {
    if (!captureOperations.isCurrent(capture) || error instanceof CaptureRetiredError) return;
    if (
      error instanceof CaptureAuthenticationError ||
      error instanceof VaultAccessError ||
      (error instanceof CaptureFailure && error.recovery === "reconnect")
    ) {
      recoverCaptureConnection();
      return;
    }
    if (error instanceof CaptureFailure) {
      // Automatic download is unavailable: keep the publication's provenance
      // and let the user attach the file they download themselves.
      if (error.recovery === "attach_file" || error.recovery === "sign_in") {
        const draft =
          pendingSelection?.draft ??
          (pendingManualCapture?.kind === "publication" ? pendingManualCapture.draft : null) ??
          manualDraftFor(error);
        if (draft) renderManualFileSelection(draft);
      }
      showDiagnosticStatus(error);
      return;
    }
    if (error instanceof CaptureResponseError) {
      if (error.diagnosticCode === "capture_already_pending") {
        await primeImportContext(capture.config, capture.authorization);
        if (inboxButton.dataset.url) return;
      }
      if (error.diagnosticCode === "url_target_not_public" && !pendingManualCapture) {
        const fallback = manualDraftFor();
        if (fallback) {
          renderManualFileSelection(fallback);
        } else if (activeSource === "Direct file" && activePage?.url) {
          offerManualFile({ kind: "direct", url: captureUrlForVault(activePage.url) });
        }
        showStatus(
          "PrintStash can't download from local or private addresses. Download the file and attach it instead.",
          "error",
          error.diagnosticCode,
        );
      } else {
        showStatus(
          captureRecoveryMessage(error.diagnosticCode, safeCaptureMessage(error)),
          "error",
          error.diagnosticCode ?? "capture_failed",
        );
      }
      return;
    }
    showStatus(safeCaptureMessage(error), "error", "capture_failed");
  } finally {
    if (captureOperations.finish(capture)) {
      importBusy = false;
      transferring = false;
      confirmingUrl = null;
      setButtonBusy(captureButton, false);
      showTransfer(null);
      if (pendingSelection) {
        captureButton.textContent = "Confirm and upload selected files";
      } else if (pendingManualCapture) {
        captureButton.textContent = manualActionLabel();
      }
      renderImportAvailability();
      if (focusReview) {
        const typing = preferenceFields.contains(document.activeElement);
        if (!candidatePanel.hidden) files.focus();
        else if (!typing) captureButton.focus();
      }
    }
  }
}

/**
 * Stop the running capture. Its transfer aborts; a Pending Import that received
 * no bytes is released, and one with confirmed files stays for recovery.
 */
cancelImportButton.addEventListener("click", (event) => {
  if (!importBusy || repeatsPreviousPress(event)) return;
  const pointer = event.detail > 0;
  if (pointer && performance.now() - transferShownAt < CANCEL_SETTLE_MS) return;
  const accepted = confirmingUrl;
  captureOperations.retire();
  importBusy = false;
  transferring = false;
  confirmingUrl = null;
  setButtonBusy(captureButton, false);
  showTransfer(null);
  renderImportAvailability();
  // Once PrintStash has the files, it finishes the import whatever happens here.
  if (accepted) {
    showCaptureOutcome("Import continues in PrintStash.", accepted, "Open in PrintStash", "");
    return;
  }
  showStatus("Import cancelled.");
  captureButton.focus();
});

// A hidden page panel can outlive changes made in the toolbar or another tab.
extensionApi.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return;
  const review = importPreferences.reviewChange(changes);
  if (review !== undefined && review !== reviewBeforeImporting.checked) {
    // A transfer already owns the intent chosen at its click.
    reviewBeforeImporting.checked = review;
    renderImportAvailability();
  }
  const mine = connectedConfig;
  if (connectionLocked || (!mine && !panelMode)) return;
  const replaced = (["vault", "deviceCredential", "apiKey", "username"] as const).some((key) => {
    const change = changes[key] as { newValue?: unknown } | undefined;
    // A removed value has no new one.
    return change !== undefined && (change.newValue ?? undefined) !== mine?.[key];
  });
  if (!replaced) return;
  retireCapture();
  clearInboxAction();
  connectedConfig = null;
  connectedProfile = null;
  accessToken = null;
  editingConnection = false;
  connectionPanel.hidden = false;
  cancelButton.hidden = true;
  disconnectButton.hidden = true;
  offline = null;
  renderConnection("disconnected");
  showStatus("The PrintStash connection changed in another window. Reopen this panel to use it.");
  notifyLauncher({ type: "printstash-panel-reset" });
});

openPendingButton.addEventListener("click", () => {
  if (confirmingUrl) browser.tabs.create({ url: confirmingUrl });
});

/**
 * Marketplaces change publication without loading a document, so the tab may no
 * longer show what this view read. Nothing may be saved to the one left behind.
 */
async function followMovedTab(): Promise<boolean> {
  const shownUrl = activePage?.url;
  if (!shownUrl) return false;
  const shown = sourcePublication(shownUrl);
  if (!shown) return false;
  const page = await capturePage();
  const current = page?.url ? sourcePublication(page.url) : null;
  const sameModel = current?.code === shown.code && current.itemId === shown.itemId;
  if (sameModel && page?.url && sourceFileId(page.url) === sourceFileId(shownUrl)) return false;
  retireCapture();
  clearInboxAction();
  activePage = current || page?.unsupportedReason ? page : null;
  knownCover = undefined;
  renderActivePage();
  if (activePage) void resolvePageCover(activePage);
  if (!current) {
    showStatus("The model page is no longer available. Reopen it to import.", "error");
    return true;
  }
  showStatus(
    sameModel
      ? "This tab now shows another file. Check your selection before importing."
      : "This tab now shows another model. Check the title, then import.",
  );
  const authorization = accessToken || connectedConfig?.deviceCredential;
  if (importIntentSupported && connectedConfig && authorization)
    void primeImportContext(connectedConfig, authorization);
  return true;
}

inboxButton.addEventListener("click", () => {
  if (inboxButton.dataset.url) browser.tabs.create({ url: inboxButton.dataset.url });
});

const enablePanel = document.createElement("button");
enablePanel.type = "button";
enablePanel.textContent = "Enable panel on this site";
enablePanel.className = "text-button text-action";
enablePanel.hidden = true;
sourceActions.append(enablePanel);
interface HistoryRow {
  id: number;
  title: string;
  /** Null when its state could not be read. */
  status: Pick<PreviousCapture, "state" | "completion"> | null;
  url: string;
}

/** The recent captures that PrintStash still has, with where each one stands. */
async function recentRows(vault: string, authorization: string): Promise<HistoryRow[]> {
  const recent = await recentCaptures(browser.storage, vault);
  const rows = await Promise.all(
    recent.map(async ({ itemId, title }): Promise<HistoryRow | null> => {
      const url = captureReviewUrl(vault, { id: itemId });
      try {
        const item = await captureProgress(
          vault,
          authorization,
          itemId,
          AbortSignal.timeout(HISTORY_DEADLINE_MS),
        );
        return {
          id: itemId,
          title,
          status: item,
          url: captureHistoryUrl(vault, { ...item, id: itemId }),
        };
      } catch (error) {
        const gone =
          error instanceof CaptureResponseError &&
          error.diagnosticCode === "pending_import_not_found";
        return gone ? null : { id: itemId, title, status: null, url };
      }
    }),
  );
  return rows.filter((row) => row !== null);
}

/** What the server knows about the page in front of the user, whoever sent it. */
async function pageRows(vault: string, authorization: string): Promise<HistoryRow[]> {
  const url = activePage?.url;
  if (!url || !activeSource || !marketplaceOrigin(url)) return [];
  const items = await previousCaptures(vault, authorization, url);
  return items.map((item) => ({
    id: item.id,
    title: pageLabel.textContent || `#${item.id}`,
    status: item,
    url: captureHistoryUrl(vault, item),
  }));
}

function historyTone(status: HistoryRow["status"]) {
  if (!status) return "muted";
  if (status.completion === "partial" || status.state === "failed" || status.state === "review")
    return "attention";
  if (status.state === "completed") return "done";
  return status.state === "dismissed" ? "muted" : "running";
}

function historyRow(row: HistoryRow) {
  const element = document.createElement("li");
  const open = document.createElement("button");
  open.type = "button";
  open.className = "history-open";
  open.addEventListener("click", () => browser.tabs.create({ url: row.url }));
  const title = document.createElement("strong");
  title.textContent = row.title;
  title.title = row.title;
  const state = document.createElement("span");
  state.className = "history-state";
  state.dataset.tone = historyTone(row.status);
  state.textContent = row.status ? captureHistoryLabel(row.status) : "Status unavailable";
  open.append(title, state);
  element.append(open);
  return element;
}

const SETTLED_CAPTURES = ["completed", "failed", "review", "dismissed"];

async function refreshCaptureHistory() {
  const request = ++historyRequest;
  const config = connectedConfig;
  const authorization = accessToken || config?.deviceCredential;
  clearTimeout(historyTimer);
  const owner = config && authorization ? `${config.vault} ${authorization}` : null;
  const first = owner === null || historyOwner !== owner;
  if (first) {
    historyOwner = null;
    historyList.replaceChildren();
    historyList.hidden = true;
    historyMessage.hidden = false;
    historyMessage.textContent = "Loading captures…";
  }
  if (!config || !authorization) {
    historyMessage.textContent = offline
      ? "Your captures appear here once PrintStash answers."
      : "Connect to PrintStash to see your captures.";
    return;
  }
  try {
    const [page, recent] = await Promise.all([
      pageRows(config.vault, authorization),
      recentRows(config.vault, authorization),
    ]);
    if (historyRequest !== request) return;
    const titles = new Map(recent.map((row) => [row.id, row.title]));
    const rows = [
      ...page.map((row) => ({ ...row, title: titles.get(row.id) ?? row.title })),
      ...recent.filter((row) => !page.some((listed) => listed.id === row.id)),
    ];
    historyOwner = owner;
    historyList.replaceChildren(...rows.map(historyRow));
    historyList.hidden = rows.length === 0;
    if (first) revealContent(historyList);
    historyMessage.hidden = rows.length > 0;
    historyMessage.textContent = rows.length
      ? ""
      : "Nothing captured yet. Captures you send from this browser appear here.";
    // Follow imports that are still running for as long as History is open.
    if (
      activeTab === "history" &&
      rows.some((row) => row.status && !SETTLED_CAPTURES.includes(row.status.state))
    )
      historyTimer = setTimeout(
        () => void refreshCaptureHistory(),
        captureTimeoutMs(HISTORY_REFRESH_MS),
      );
  } catch {
    if (historyRequest !== request) return;
    historyOwner = null;
    historyList.hidden = true;
    historyMessage.hidden = false;
    historyMessage.textContent = "Capture history is unavailable.";
  }
}

function pageMarketplace() {
  return activeSource && activePage?.url ? marketplaceOrigin(activePage.url) : null;
}

const preview = launcherButton("/icon.svg");
launcherPreview.append(preview);
const variantFields = LAUNCHER_VARIANTS.map((value) =>
  requiredElement(`[name="launcher-variant"][value="${value}"]`, HTMLInputElement),
);
const cornerFields = LAUNCHER_CORNERS.map((value) =>
  requiredElement(`[name="launcher-corner"][value="${value}"]`, HTMLInputElement),
);

const themeFields = THEMES.map((value) =>
  requiredElement(`[name="theme"][value="${value}"]`, HTMLInputElement),
);

function renderLauncherPreferences() {
  applyTheme(document.documentElement, launcher.theme);
  themeFields.forEach((input) => (input.checked = input.value === launcher.theme));
  launcherEnabled.checked = launcher.enabled;
  // Style and corner apply only to a shown button.
  launcherOptions.disabled = !launcher.enabled;
  variantFields.forEach((input) => (input.checked = input.value === launcher.variant));
  cornerFields.forEach((input) => (input.checked = input.value === launcher.corner));
  positionLauncher(launcherPreview, launcher.corner, launcher.variant);

  const origin = pageMarketplace();
  const siteHidden = Boolean(origin && launcher.hiddenSites.has(origin));
  launcherSite.hidden = !origin || (!siteHidden && permittedSite !== origin);
  launcherSite.textContent = siteHidden ? "Show on this site" : "Hide on this site";
  enablePanel.hidden = panelMode || !origin || permittedSite === origin;
}

function showLauncherError() {
  launcherError.textContent = "Launcher settings could not be saved. Try again.";
  launcherError.hidden = false;
  renderLauncherPreferences();
}

function updateLauncher(write: Promise<void>) {
  launcherError.hidden = true;
  void write.catch(showLauncherError);
}

variantFields.forEach((input, index) =>
  input.addEventListener("change", () =>
    updateLauncher(launcherStore.setVariant(LAUNCHER_VARIANTS[index])),
  ),
);
cornerFields.forEach((input, index) =>
  input.addEventListener("change", () =>
    updateLauncher(launcherStore.setCorner(LAUNCHER_CORNERS[index])),
  ),
);
themeFields.forEach((input, index) =>
  input.addEventListener("change", () => updateLauncher(launcherStore.setTheme(THEMES[index]))),
);
launcherEnabled.addEventListener("change", () =>
  updateLauncher(launcherStore.setEnabled(launcherEnabled.checked)),
);
launcherSite.addEventListener("click", () => {
  const origin = pageMarketplace();
  if (origin)
    updateLauncher(launcherStore.setSiteHidden(origin, !launcher.hiddenSites.has(origin)));
});

const stopLauncherUpdates = launcherStore.subscribe((value) => {
  launcher = value;
  renderLauncherPreferences();
}, showLauncherError);
window.addEventListener(
  "pagehide",
  (event) => {
    if (!event.persisted) stopLauncherUpdates();
  },
  { once: true },
);

enablePanel.addEventListener("click", async () => {
  const origin = activePage?.url ? marketplaceOrigin(activePage.url) : null;
  if (!origin) return;
  const message = { type: "printstash-enable-panel", origin };
  const requested = { origins: [origin] };
  const allowed = await browser.permissions.contains(requested).catch(() => false);
  if (!allowed) {
    // Chrome can close this popup before a sleeping worker receives a message.
    // Send the session write before the prompt, within the click's activation.
    const pending = requestPanelsOnGrant(sessionStore, [origin]).catch(() => {});
    const granted = await browser.permissions.request(requested).catch(() => false);
    await pending;
    if (!granted) {
      await cancelPanelRequest(sessionStore, origin).catch(() => {});
      return;
    }
  }
  const enabled = await browser.runtime.sendMessage(message).catch(() => false);
  if (enabled) {
    permittedSite = origin;
    renderLauncherPreferences();
  }
  showStatus(
    enabled
      ? "Panel enabled. Open PrintStash on the page; hiding it keeps transfers running. Reloading the tab requires recovery."
      : "The panel could not be enabled.",
    enabled ? "" : "error",
  );
});

function pageTitleIsUrl(title: string | undefined, url: string) {
  return !title?.trim() || title === url || title === url.replace(/^https?:\/\/(?:www\.)?/, "");
}

async function resolvePageTitle(page: Page) {
  const { id, url, title } = page;
  if (id === undefined || !url || !marketplaceOrigin(url) || !pageTitleIsUrl(title, url)) return;
  try {
    const [{ result } = {}] = await browser.scripting.executeScript({
      target: { tabId: id },
      func: () =>
        document.querySelector<HTMLMetaElement>('meta[property="og:title"]')?.content.trim() ||
        document.querySelector("main h1")?.textContent?.trim() ||
        document.title.trim(),
    });
    if (typeof result === "string" && !pageTitleIsUrl(result, url)) {
      page.title = result;
      renderActivePage();
    }
  } catch {
    // Tab permissions or the source document may have changed while opening PrintStash.
  }
}

async function resolvePageCover(page: Page) {
  const { id, url } = page;
  if (id === undefined || !url || !marketplaceOrigin(url) || !sourcePublication(url)) return;
  try {
    const [{ result } = {}] = await browser.scripting.executeScript({
      target: { tabId: id },
      func: () => {
        const meta = (property: string) =>
          document.querySelector<HTMLMetaElement>(`meta[property="${property}"]`)?.content;
        return { picture: meta("og:image"), describes: meta("og:url") };
      },
    });
    const { picture, describes } = (result ?? {}) as { picture?: string; describes?: string };
    if (activePage !== page || knownCover || !picture) return;
    const described = describes ? sourcePublication(describes) : null;
    const leftBehind = described && described.itemId !== sourcePublication(url)?.itemId;
    if (leftBehind || !URL.canParse(picture) || new URL(picture).protocol !== "https:") return;
    knownCover = picture;
    renderPageThumb();
  } catch {}
}

async function captureTabs(): Promise<Page[]> {
  if (windowTabId !== null) {
    const tab = await browser.tabs.get(windowTabId).catch(() => null);
    if (!tab?.url || tab.id !== windowTabId) return [];
    return [{ id: tab.id, url: tab.url, title: tab.title }];
  }
  if (!panelMode) return browser.tabs.query({ active: true, currentWindow: true });
  const tab = await browser.runtime.sendMessage({ type: "printstash-panel-context" });
  if (
    typeof tab !== "object" ||
    tab === null ||
    !("id" in tab) ||
    typeof tab.id !== "number" ||
    !("url" in tab) ||
    typeof tab.url !== "string" ||
    !marketplaceOrigin(tab.url)
  )
    return [];
  return [
    {
      id: tab.id,
      url: tab.url,
      title: "title" in tab && typeof tab.title === "string" ? tab.title : undefined,
    },
  ];
}

async function capturePage(): Promise<Page | null> {
  const [tab] = await captureTabs();
  const publication = tab?.url ? sourcePublication(tab.url) : null;
  if (publication?.code !== "cults") return tab ?? null;
  const page = providerPage(AbortSignal.timeout(captureTimeoutMs(PAGE_REQUEST_DEADLINE_MS)), tab);
  const url = page && (await cultsSourceUrl(page, publication.itemId).catch(() => null));
  if (url) return { ...tab, url };
  return {
    unsupportedReason:
      "PrintStash could not verify the link to this model. Reload the page or open this design in English on Cults.",
  };
}

async function initialize() {
  lockConnection(true);
  const [stored, page] = await Promise.all([
    browser.storage.get([
      "vault",
      "username",
      "apiKey",
      "deviceCredential",
      "deviceName",
      "popupTab",
    ]),
    capturePage(),
  ]);
  reviewBeforeImporting.checked = await importPreferences
    .reviewBeforeImporting()
    .catch(() => false);
  activePage = page;
  if (windowTabId !== null && activePage?.url) {
    restoredCapture = await takeDetachedCapture(
      sessionStore,
      { tabId: windowTabId, url: activePage.url },
      isManualCapture,
    ).catch(() => null);
  }
  renderActivePage();
  if (activePage) {
    void resolvePageTitle(activePage);
    void resolvePageCover(activePage);
  }
  if (!tabTouched) {
    const saved = POPUP_TABS.find((tab) => tab === stored.popupTab);
    tabs.select(activeSource ? "capture" : (saved ?? "capture"));
  }
  const origin = pageMarketplace();
  if (
    origin &&
    (panelMode || (await isMarketplacePanelEnabled(browser.storage, origin).catch(() => false)))
  ) {
    permittedSite = origin;
  }
  renderLauncherPreferences();
  await renderMarketplaceAccess();
  const pending = await takePendingConnection(sessionStore).catch(() => null);
  if (pending && (await resumePendingConnection(pending))) return;
  const prepared = activePage && (await takePreparedSetup(activePage));
  if (prepared) {
    fillConnectionForm(prepared);
    connectionPanel.hidden = false;
    renderConnection("disconnected", {
      detail: "Setup received from this PrintStash tab.",
    });
    const origins = [permissionOrigin(prepared)];
    const alreadyAllowed = await browser.permissions.contains({ origins }).catch(() => false);
    lockConnection(false);
    connectButton.textContent = "Finish setup";
    if (alreadyAllowed) {
      try {
        await establishConnection(prepared, { requestPermission: false, persist: true });
        showStatus("Extension setup completed and connection verified.");
      } catch {
        showStatus();
      }
    } else {
      showStatus("Setup received. Choose Finish setup to approve access to this server.");
    }
    return;
  }
  const storedConfig: Config = {
    vault: typeof stored.vault === "string" ? stored.vault : "",
    ...(typeof stored.deviceName === "string" ? { deviceName: stored.deviceName } : {}),
    ...(typeof stored.username === "string" ? { username: stored.username } : {}),
    ...(typeof stored.apiKey === "string" ? { apiKey: stored.apiKey } : {}),
    ...(typeof stored.deviceCredential === "string"
      ? { deviceCredential: stored.deviceCredential }
      : {}),
  };
  fillConnectionForm(storedConfig);
  if (!storedConfig.deviceCredential && !storedConfig.apiKey) {
    const draft = await readConnectionDraft(browser.storage).catch(() => null);
    if (draft) {
      vaultInput.value = draft.vault;
      if (draft.deviceName) deviceNameInput.value = draft.deviceName;
      usernameInput.value = draft.username;
      (draft.method === "api-key" ? apiKeyMethod : pairingMethod).checked = true;
      renderCredentialFields();
    }
  }
  lockConnection(false);

  if (
    !storedConfig.vault ||
    (!storedConfig.deviceCredential && (!storedConfig.username || !storedConfig.apiKey))
  ) {
    connectionPanel.hidden = false;
    renderConnection("disconnected");
    return;
  }

  connectionPanel.hidden = true;
  await connectSaved(storedConfig);
}

/** Check the saved server. When it cannot be reached, say so instead of asking to pair again. */
async function connectSaved(config: Config) {
  try {
    await establishConnection(config, { requestPermission: false, persist: false });
  } catch (error) {
    if (!(error instanceof VaultAccessError)) return;
    offline = { config, error };
    offlineTitle.textContent =
      error.problem === "sign_in" ? "Sign in to PrintStash" : "Can’t reach PrintStash";
    offlineDetail.textContent = error.message;
    offlineOpen.textContent =
      error.problem === "sign_in" ? "Open sign-in page" : "Open server in a tab";
    renderTabContent();
    if (activeTab === "history") void refreshCaptureHistory();
  }
}

initialize().catch((error) => {
  lockConnection(false);
  connectionPanel.hidden = false;
  renderConnection("error", { detail: messageFrom(error) });
});

// Escape hides the embedded panel; the transfer owner remains mounted.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented) return;
  if (activeTab === "capture" && importPanel.dataset.page) {
    event.preventDefault();
    closeReviewPage();
    return;
  }
  notifyLauncher({ type: "printstash-hide-panel" });
});

import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Camera, Plus } from "lucide-react";

import { Button } from "@/components/ui/button";
import { SettingsSwitch } from "@/components/settings-card";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { PasswordToggle } from "@/components/ui/password-toggle";
import { RadioOption } from "@/components/ui/radio-option";
import {
  addCamera,
  editCamera,
  listAdvertisedCameras,
  removeCamera,
  setFinishPhoto,
  testDraftCamera,
  testSavedCamera,
  type CameraCatalog,
  type CameraCredential,
  type CameraFrame,
  type CameraHardware,
  type CameraKind,
  type CameraSource,
  type CameraTranscode,
  type CameraUpdate,
  type PrinterCamera,
} from "@/lib/api/printer-cameras";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { cameraKeys, refreshCameras } from "./queries";
import { CameraFrameView } from "./viewer";

function kindName(kind: CameraKind) {
  switch (kind) {
    case "http_snapshot":
      return uiText("HTTP snapshot");
    case "mjpeg":
      return uiText("MJPEG");
    case "moonraker_webcam":
      return uiText("Moonraker webcam");
    case "bambu_chamber":
      return uiText("Bambu chamber camera");
    case "gateway":
      return uiText("go2rtc gateway");
  }
}

export function CameraSettings({
  printer,
  provider,
  catalog,
}: {
  printer: number;
  provider?: string;
  catalog: CameraCatalog;
}) {
  const client = useQueryClient();
  const [editor, setEditor] = useState<PrinterCamera | "new" | null>(null);
  const [removing, setRemoving] = useState<PrinterCamera | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  async function remove() {
    if (!removing) return;
    setError(undefined);
    setBusy(true);
    try {
      await removeCamera(printer, removing.id);
      await refreshCameras(client, printer);
      setRemoving(null);
    } catch (failure) {
      setError(userMessage(failure));
      setRemoving(null);
    } finally {
      setBusy(false);
    }
  }

  async function photographFinish(enabled: boolean) {
    setError(undefined);
    setBusy(true);
    try {
      await setFinishPhoto(printer, enabled);
      await refreshCameras(client, printer);
    } catch (failure) {
      setError(userMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      aria-label={uiText("Camera settings")}
      className="space-y-4 rounded-md border border-border bg-card p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">{uiText("Cameras")}</h2>
        {catalog.can_configure_source && catalog.sources_enabled && (
          <Button size="sm" onClick={() => setEditor("new")}>
            <Plus className="size-4" aria-hidden />
            {uiText("Add camera")}
          </Button>
        )}
      </div>
      {!catalog.sources_enabled && (
        <p className="text-sm text-muted-foreground">
          {uiText("Camera sources are disabled on this installation.")}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {catalog.cameras.length === 0 ? (
        <p className="text-sm text-muted-foreground">{uiText("No cameras configured")}</p>
      ) : (
        <ul className="divide-y divide-border border-y border-border">
          {catalog.cameras.map((camera) => (
            <li key={camera.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div className="flex min-w-0 items-center gap-3">
                <Camera className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <div className="min-w-0">
                  <p className="break-words text-sm font-medium">{camera.name}</p>
                  <p className="text-xs text-muted-foreground">
                    {[
                      kindName(camera.kind),
                      camera.is_primary && uiText("Primary"),
                      !camera.enabled && uiText("Disabled"),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                </div>
              </div>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" onClick={() => setEditor(camera)}>
                  {uiText("Edit")}
                </Button>
                <Button variant="danger" size="sm" onClick={() => setRemoving(camera)}>
                  {uiText("Remove")}
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {catalog.cameras.length > 0 && (
        <div className="flex items-center justify-between gap-3 text-sm">
          <span>{uiText("Photo when a print ends")}</span>
          <SettingsSwitch
            label={uiText("Photo when a print ends")}
            checked={catalog.photo_on_finish}
            disabled={busy}
            onChange={(enabled) => void photographFinish(enabled)}
          />
        </div>
      )}
      {editor && (
        <CameraEditor
          key={editor === "new" ? editor : editor.id}
          printer={printer}
          provider={provider}
          catalog={catalog}
          camera={editor === "new" ? undefined : editor}
          close={() => setEditor(null)}
        />
      )}
      {removing && (
        <ConfirmModal
          open
          title={uiText("Remove camera?")}
          description={uiText("Remove {value1} from this printer.", { value1: removing.name })}
          confirmLabel={uiText("Remove")}
          busy={busy}
          onClose={() => setRemoving(null)}
          onConfirm={() => void remove()}
        />
      )}
    </section>
  );
}

const TRANSCODES: CameraTranscode[] = ["none", "mjpeg", "h264"];

function transcodeName(transcode: CameraTranscode) {
  switch (transcode) {
    case "none":
      return uiText("None");
    case "mjpeg":
      return uiText("MJPEG");
    case "h264":
      return uiText("H.264");
  }
}
const HARDWARE: CameraHardware[] = ["none", "auto", "vaapi", "cuda", "v4l2m2m", "qsv"];
type AuthMode = "keep" | "none" | CameraCredential["mode"];

function authName(mode: AuthMode) {
  switch (mode) {
    case "keep":
      return uiText("Keep saved credentials");
    case "none":
      return uiText("None");
    case "basic":
      return uiText("HTTP Basic");
    case "digest":
      return uiText("HTTP Digest");
  }
}

function CameraEditor({
  printer,
  provider,
  catalog,
  camera,
  close,
}: {
  printer: number;
  provider?: string;
  catalog: CameraCatalog;
  camera?: PrinterCamera;
  close: () => void;
}) {
  const client = useQueryClient();
  const formId = useId();
  const [kind, setKind] = useState<CameraKind>(camera?.kind ?? "http_snapshot");
  const [name, setName] = useState(camera?.name ?? "");
  const [url, setUrl] = useState("");
  const [webcam, setWebcam] = useState("");
  const [auth, setAuth] = useState<AuthMode>(camera?.has_credential ? "keep" : "none");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [transcode, setTranscode] = useState<CameraTranscode>(camera?.transcode ?? "none");
  const [hardware, setHardware] = useState<CameraHardware>(camera?.hardware ?? "none");
  const [enabled, setEnabled] = useState(camera?.enabled ?? true);
  const [primary, setPrimary] = useState(camera?.is_primary ?? catalog.cameras.length === 0);
  const [pending, setPending] = useState<"save" | "test" | null>(null);
  const [error, setError] = useState<string>();
  const [frame, setFrame] = useState<CameraFrame | null>(null);
  const activeTest = useRef<AbortController | null>(null);
  const mayConfigure = catalog.can_configure_source;
  const needsUrl = kind === "http_snapshot" || kind === "mjpeg" || kind === "gateway";
  const mayEditCredential = mayConfigure && kind !== "bambu_chamber";
  const canTest =
    Boolean(camera) ||
    ((!needsUrl || Boolean(url.trim())) &&
      (kind !== "moonraker_webcam" || Boolean(webcam)) &&
      (auth === "none" || auth === "keep" || Boolean(username)));
  const [showPassword, setShowPassword] = useState(false);
  const authModes: AuthMode[] = [
    ...(camera?.has_credential ? ["keep" as const] : []),
    "none",
    "basic",
    ...(kind === "gateway" ? [] : ["digest" as const]),
  ];
  const kinds: CameraKind[] = ["http_snapshot", "mjpeg"];
  if (provider === "moonraker") kinds.push("moonraker_webcam");
  if (catalog.chamber_available || kind === "bambu_chamber") kinds.push("bambu_chamber");
  if (catalog.gateway_configured) kinds.push("gateway");

  const advertised = useQuery({
    queryKey: cameraKeys.advertised(printer),
    queryFn: ({ signal }) => listAdvertisedCameras(printer, signal),
    enabled: !camera && kind === "moonraker_webcam",
  });

  useEffect(() => () => activeTest.current?.abort(), []);

  function source(): CameraSource {
    const credential =
      auth === "none" ? null : auth === "keep" ? undefined : { mode: auth, username, password };
    const options: CameraSource = { kind };
    if (needsUrl && url.trim()) options.url = url.trim();
    if (mayEditCredential && credential !== undefined) options.credential = credential;
    if (!camera && kind === "moonraker_webcam") options.webcam_id = webcam;
    if (kind === "gateway") {
      options.transcode = transcode;
      options.hardware = hardware;
    }
    return options;
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(undefined);
    setPending("save");
    try {
      const metadata = { name: name.trim(), enabled, is_primary: enabled && primary };
      if (camera) {
        const {
          url: nextUrl,
          credential,
          transcode: nextTranscode,
          hardware: nextHardware,
        } = source();
        const changes: CameraUpdate = { ...metadata };
        if (mayConfigure && nextUrl) changes.url = nextUrl;
        if (mayEditCredential && (credential || (camera.has_credential && credential === null))) {
          changes.credential = credential;
        }
        if (mayConfigure && nextTranscode !== undefined && nextTranscode !== camera.transcode) {
          changes.transcode = nextTranscode;
        }
        if (mayConfigure && nextHardware !== undefined && nextHardware !== camera.hardware) {
          changes.hardware = nextHardware;
        }
        await editCamera(printer, camera.id, changes);
      } else {
        await addCamera(printer, { ...source(), ...metadata });
      }
      await refreshCameras(client, printer);
      close();
    } catch (failure) {
      setError(userMessage(failure));
    } finally {
      setPending(null);
    }
  }

  async function test() {
    const controller = new AbortController();
    activeTest.current = controller;
    setError(undefined);
    setFrame(null);
    setPending("test");
    try {
      const result = camera
        ? await testSavedCamera(printer, camera.id, controller.signal)
        : await testDraftCamera(printer, source(), controller.signal);
      if (!controller.signal.aborted) setFrame(result);
    } catch (failure) {
      if (!controller.signal.aborted) setError(userMessage(failure));
    } finally {
      if (!controller.signal.aborted) setPending(null);
    }
  }

  return (
    <Modal
      open
      title={camera ? uiText("Edit camera") : uiText("Add camera")}
      onClose={close}
      footer={
        <>
          <Button variant="outline" onClick={close}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="submit"
            form={formId}
            disabled={pending !== null || !name.trim() || !canTest}
          >
            {pending === "save" ? uiText("Saving…") : uiText("Save")}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={(event) => void save(event)} className="space-y-4">
        <FormField label={uiText("Camera name")}>
          <Input
            autoFocus
            required
            maxLength={128}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </FormField>
        {!camera && (
          <fieldset className="space-y-1">
            <legend className="mb-1 text-sm font-medium">{uiText("Camera source")}</legend>
            <div className="grid gap-1 sm:grid-cols-2">
              {kinds.map((option) => (
                <RadioOption
                  key={option}
                  name={`${formId}-kind`}
                  checked={kind === option}
                  onChange={() => {
                    setKind(option);
                    setAuth("none");
                    setFrame(null);
                  }}
                >
                  {kindName(option)}
                </RadioOption>
              ))}
            </div>
          </fieldset>
        )}
        {kind === "bambu_chamber" && (
          <p className="text-sm text-muted-foreground">
            {uiText("Close Bambu Studio live view if the chamber camera is busy.")}
          </p>
        )}
        {!camera && kind === "moonraker_webcam" && (
          <FormField
            label={uiText("Advertised webcam")}
            hint={advertised.isError ? userMessage(advertised.error) : undefined}
          >
            <select
              className={inputClasses}
              value={webcam}
              onChange={(event) => setWebcam(event.target.value)}
              required
            >
              <option value="">
                {advertised.isPending ? uiText("Loading…") : uiText("Choose a webcam")}
              </option>
              {advertised.data?.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.name}
                </option>
              ))}
            </select>
          </FormField>
        )}
        {mayConfigure && needsUrl && (
          <FormField
            label={uiText("Camera URL")}
            hint={camera ? uiText("Leave blank to keep the saved URL.") : undefined}
          >
            <Input
              required={!camera}
              type="text"
              inputMode="url"
              spellCheck={false}
              autoComplete="off"
              maxLength={4096}
              value={url}
              onChange={(event) => setUrl(event.target.value)}
            />
          </FormField>
        )}
        {mayEditCredential && (
          <div className="space-y-3">
            <fieldset className="space-y-1">
              <legend className="mb-1 text-sm font-medium">
                {uiText("Camera authentication")}
              </legend>
              <div className="grid gap-1 sm:grid-cols-2">
                {authModes.map((mode) => (
                  <RadioOption
                    key={mode}
                    name={`${formId}-auth`}
                    checked={auth === mode}
                    onChange={() => setAuth(mode)}
                  >
                    {authName(mode)}
                  </RadioOption>
                ))}
              </div>
            </fieldset>
            {(auth === "basic" || auth === "digest") && (
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField label={uiText("Username")}>
                  <Input
                    required
                    maxLength={256}
                    autoComplete="off"
                    value={username}
                    onChange={(event) => setUsername(event.target.value)}
                  />
                </FormField>
                <FormField label={uiText("Password")} htmlFor={`${formId}-password`}>
                  <div className="relative">
                    <Input
                      id={`${formId}-password`}
                      className="pe-10"
                      type={showPassword ? "text" : "password"}
                      maxLength={1024}
                      autoComplete="new-password"
                      value={password}
                      onChange={(event) => setPassword(event.target.value)}
                    />
                    <PasswordToggle
                      visible={showPassword}
                      onToggle={() => setShowPassword((visible) => !visible)}
                      controls={`${formId}-password`}
                      label={showPassword ? uiText("Hide password") : uiText("Show password")}
                    />
                  </div>
                </FormField>
              </div>
            )}
          </div>
        )}
        {mayConfigure && kind === "gateway" && catalog.gateway_configured && (
          <div className="grid gap-3 sm:grid-cols-2">
            <fieldset className="space-y-1 sm:col-span-2">
              <legend className="mb-1 text-sm font-medium">{uiText("Transcode video")}</legend>
              <div className="grid gap-1 sm:grid-cols-3">
                {TRANSCODES.map((option) => (
                  <RadioOption
                    key={option}
                    name={`${formId}-transcode`}
                    checked={transcode === option}
                    onChange={() => {
                      setTranscode(option);
                      if (option === "none") setHardware("none");
                    }}
                  >
                    {transcodeName(option)}
                  </RadioOption>
                ))}
              </div>
            </fieldset>
            <FormField label={uiText("Hardware acceleration")}>
              <select
                className={inputClasses}
                disabled={transcode === "none"}
                value={hardware}
                onChange={(event) => {
                  const next = HARDWARE.find((option) => option === event.target.value);
                  if (next) setHardware(next);
                }}
              >
                <option value="none">{uiText("None")}</option>
                <option value="auto">{uiText("Auto")}</option>
                <option value="vaapi">{uiText("VA-API")}</option>
                <option value="cuda">{uiText("CUDA")}</option>
                <option value="v4l2m2m">{uiText("V4L2 M2M")}</option>
                <option value="qsv">{uiText("Intel Quick Sync")}</option>
              </select>
            </FormField>
          </div>
        )}
        <div className="flex flex-wrap gap-4 text-sm">
          <label className="flex items-center gap-2">
            <Checkbox checked={enabled} onChange={setEnabled} ariaLabel={uiText("Enabled")} />
            {uiText("Enabled")}
          </label>
          <label className="flex items-center gap-2">
            <Checkbox
              checked={enabled && primary}
              disabled={!enabled}
              onChange={setPrimary}
              ariaLabel={uiText("Primary camera")}
            />
            {uiText("Primary camera")}
          </label>
        </div>
        <div className="space-y-3 border-t border-border pt-3">
          <Button
            variant="outline"
            onClick={() => void test()}
            disabled={pending !== null || !canTest}
          >
            {pending === "test"
              ? uiText("Testing…")
              : camera
                ? uiText("Test saved camera")
                : uiText("Test camera")}
          </Button>
          {frame && <CameraFrameView frame={frame} name={name || kindName(kind)} />}
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
        </div>
      </form>
    </Modal>
  );
}

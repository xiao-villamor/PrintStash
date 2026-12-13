import { useEffect, useRef, useState } from "react";
import { Camera } from "lucide-react";

import { TabBar } from "@/components/ui/tabs";
import { inputClasses } from "@/components/ui/input";
import {
  snapshotCamera,
  streamCamera,
  type CameraFrame,
  type PrinterCamera,
} from "@/lib/api/printer-cameras";
import { currentLocale, uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import { cameraAccessDenied } from "./queries";
import "./viewer.css";

const POLL_INTERVAL = 5_000;
const STALE_AFTER = 10_000;

function usePageVisible() {
  const [visible, setVisible] = useState(() => !document.hidden);
  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);
  return visible;
}

export function CameraViewer({ printer, cameras }: { printer: number; cameras: PrinterCamera[] }) {
  const [cameraId, setCameraId] = useState<string>();
  const [live, setLive] = useState(false);
  const available = cameras.filter((camera) => camera.enabled);
  const selected =
    available.find(({ id }) => id === cameraId) ??
    available.find(({ is_primary }) => is_primary) ??
    available[0];
  if (!selected) {
    return <p className="text-sm text-muted-foreground">{uiText("No enabled cameras")}</p>;
  }
  return (
    <section aria-label={uiText("Camera viewer")} className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <label className="space-y-1">
          <span className="block text-xs text-muted-foreground">{uiText("Camera")}</span>
          <select
            className={cn(inputClasses, "min-w-48")}
            value={selected.id}
            onChange={(event) => {
              setCameraId(event.target.value);
              setLive(false);
            }}
          >
            {available.map((camera) => (
              <option key={camera.id} value={camera.id}>
                {camera.name}
              </option>
            ))}
          </select>
        </label>
        {selected.can_live && (
          <TabBar
            variant="framed"
            tabs={[
              { key: "snapshot", label: uiText("Snapshot") },
              { key: "live", label: uiText("Live") },
            ]}
            active={live ? "live" : "snapshot"}
            onChange={(mode) => setLive(mode === "live")}
          />
        )}
      </div>
      <Feed
        key={`${selected.id}:${selected.updated_at}`}
        printer={printer}
        camera={selected}
        live={live && selected.can_live}
      />
    </section>
  );
}

function Feed({
  printer,
  camera,
  live,
}: {
  printer: number;
  camera: PrinterCamera;
  live: boolean;
}) {
  const visible = usePageVisible();
  const [frame, setFrame] = useState<CameraFrame | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [denied, setDenied] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    let lastDisplay = 0;
    const receive = (next: CameraFrame) => {
      if (signal.aborted) return;
      const timestamp = Date.now();
      if (live && timestamp - lastDisplay < 125) return;
      lastDisplay = timestamp;
      setFrame(next);
      setNow(timestamp);
      setUnavailable(false);
    };
    async function read() {
      const started = Date.now();
      let delay = POLL_INTERVAL;
      try {
        if (live) {
          await streamCamera(printer, camera.id, signal, receive);
          if (!signal.aborted && Date.now() - started < 28_000) {
            setNow(Date.now());
            setUnavailable(true);
          } else delay = 0;
        } else {
          receive(await snapshotCamera(printer, camera.id, signal));
        }
      } catch (error) {
        if (signal.aborted) return;
        setNow(Date.now());
        if (cameraAccessDenied(error instanceof Error ? error : null)) {
          setFrame(null);
          setDenied(true);
          return;
        }
        setUnavailable(true);
      }
      if (!signal.aborted) timer = setTimeout(() => void read(), delay);
    }
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [printer, camera.id, live, visible]);

  const stale = frame !== null && now - Date.parse(frame.capturedAt) > STALE_AFTER;
  return (
    <CameraFrameView
      frame={frame}
      name={camera.name}
      unavailable={unavailable}
      denied={denied}
      stale={stale}
    />
  );
}

export function CameraFrameView({
  frame,
  name,
  unavailable = false,
  denied = false,
  stale = false,
}: {
  frame: CameraFrame | null;
  name: string;
  unavailable?: boolean;
  denied?: boolean;
  stale?: boolean;
}) {
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!frame || !image.current) return;
    const url = URL.createObjectURL(frame.blob);
    image.current.src = url;
    return () => URL.revokeObjectURL(url);
  }, [frame]);
  const timestamp = frame
    ? new Intl.DateTimeFormat(currentLocale(), { timeStyle: "medium" }).format(
        new Date(frame.capturedAt),
      )
    : null;
  return (
    <figure className="overflow-hidden rounded-md border border-border">
      <div className="grid aspect-video max-h-128 place-items-center bg-preview-image-matte">
        {frame ? (
          <img
            className="printer-camera-frame h-full min-h-0 w-full object-contain"
            data-outdated={unavailable || stale}
            ref={image}
            alt={uiText("{value1} camera frame", { value1: name })}
          />
        ) : (
          <div
            role={unavailable || denied ? "status" : undefined}
            className="grid max-w-sm justify-items-center gap-2 p-4 text-center text-sm text-muted-foreground"
          >
            <Camera className="size-5" aria-hidden />
            {denied
              ? uiText("You no longer have access to this camera.")
              : unavailable
                ? uiText("The camera isn’t responding. Retrying every few seconds.")
                : uiText("Waiting for camera…")}
          </div>
        )}
      </div>
      {timestamp && (
        <figcaption className="flex flex-wrap gap-3 border-t border-border bg-card px-3 py-2 text-xs text-muted-foreground">
          <time dateTime={frame?.capturedAt}>
            {uiText("Captured at {value1}", { value1: timestamp })}
          </time>
          {stale && <span className="text-warning">{uiText("Stale")}</span>}
          {unavailable && (
            <span role="status" className="text-destructive">
              {uiText("Camera unavailable")}
            </span>
          )}
        </figcaption>
      )}
    </figure>
  );
}

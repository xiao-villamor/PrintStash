"use client";

import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useState } from "react";
import { ChevronDown, ExternalLink } from "lucide-react";

import { useAuth } from "@/lib/auth-context";
import { getSessionVersion } from "@/lib/session-transport";
import { downloadAuthenticatedFile, getJson } from "@/lib/api/request";
import { toast } from "@/lib/toast";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { orcaProjectHref, type OrcaProjectTarget } from "@/lib/orca-project";

type Slicer = {
  name: string;
  scheme: string;
  // File extensions this slicer can actually open from a URL.
  types: ReadonlySet<string>;
};

// Which file types each slicer opens from a URL. Bambu Studio only loads 3MF
// via URL (other formats error with "unknown format"); OrcaSlicer is broad.
// PrusaSlicer doesn't reliably open arbitrary self-hosted URLs yet
// (prusa3d/PrusaSlicer#13752) but is kept listed as best-effort.
const ORCA_TYPES = new Set(["stl", "3mf", "obj", "step", "gcode"]);
const SLICERS: Slicer[] = [
  { name: "OrcaSlicer", scheme: "orcaslicer", types: ORCA_TYPES },
  { name: "Bambu Studio", scheme: "bambustudio", types: new Set(["3mf"]) },
  { name: "PrusaSlicer", scheme: "prusaslicer", types: ORCA_TYPES },
];

function isMacOS() {
  if (!("navigator" in globalThis)) return false;
  // navigator.platform is deprecated but still the most reliable signal here;
  // fall back to the user-agent string.
  const platform = navigator.platform ?? "";
  return /Mac/i.test(platform) || /Mac OS X/i.test(navigator.userAgent ?? "");
}

function slicerHref(scheme: string, fileUrl: string) {
  // Bambu Studio uses a different URL scheme on macOS: the file URL is
  // appended directly to the `bambustudioopen://` host instead of being passed
  // as an `open?file=` query parameter (issue #27).
  if (scheme === "bambustudio" && isMacOS()) {
    return `bambustudioopen://${encodeURIComponent(fileUrl)}`;
  }
  return `${scheme}://open?file=${encodeURIComponent(fileUrl)}`;
}

export function SlicerOpenButton({
  fileId,
  fileType,
  size = "md",
  showLabel = false,
  primary = false,
  outline = false,
  orcaProject,
}: {
  fileId: number;
  fileType: string;
  size?: "sm" | "md";
  showLabel?: boolean;
  primary?: boolean;
  /** A bordered secondary button, for the action hierarchy's second tier. */
  outline?: boolean;
  orcaProject?: OrcaProjectTarget;
}) {
  useUiLocale();
  const [open, setOpen] = useState(false);
  const { user } = useAuth();
  const preferenceKey = user ? `printstash.slicer.${window.location.origin}.${user.id}` : null;
  const [preference, setPreference] = useState<{ key: string | null; scheme: string } | null>(null);
  const storedPreference = preferenceKey ? localStorage.getItem(preferenceKey) : null;
  const preferred = preference?.key === preferenceKey ? preference.scheme : storedPreference;

  const iconSize = size === "sm" ? "h-3.5 w-3.5" : "h-4 w-4";
  const chevronSize = size === "sm" ? "h-2.5 w-2.5" : "h-3 w-3";

  const slicers = SLICERS.filter((s) => s.types.has(fileType));
  slicers.sort((a, b) => Number(b.scheme === preferred) - Number(a.scheme === preferred));

  async function download() {
    setOpen(false);
    try {
      await downloadAuthenticatedFile(`/api/v1/files/${fileId}/download`);
    } catch {
      toast.error(uiText("The file could not be downloaded. Try again from this Artifact."));
    }
  }

  async function openInSlicer(scheme: string) {
    setOpen(false);
    const session = getSessionVersion();
    let fileUrl: string;
    try {
      // The slicer is a separate process with no login session, so it can't
      // send our bearer token. The backend returns a short-lived, filename-
      // bearing download URL (the path carries the extension so the slicer can
      // detect the format) with a file-scoped token embedded.
      const { url } = await getJson<{ url: string }>(`/api/v1/files/${fileId}/slicer-url`, {});
      fileUrl = `${window.location.origin}${url}`;
    } catch {
      if (getSessionVersion() === session)
        toast.error(
          uiText("Could not prepare the slicer download. You can still download this Artifact."),
        );
      return;
    }
    if (getSessionVersion() !== session) return;
    if (preferenceKey) localStorage.setItem(preferenceKey, scheme);
    setPreference({ key: preferenceKey, scheme });
    try {
      window.location.assign(slicerHref(scheme, fileUrl));
      toast.info(
        uiText("Slicer launch requested. If it does not open, download the file instead."),
      );
    } catch {
      toast.error(uiText("The slicer protocol could not be launched. Download the file instead."));
    }
  }

  function openEditableProject(target: OrcaProjectTarget) {
    setOpen(false);
    try {
      window.location.assign(orcaProjectHref(window.location.origin, target));
      toast.info(
        uiText("OrcaSlicer project launch requested. The PrintStash plugin must be enabled."),
      );
    } catch {
      toast.error(uiText("The slicer protocol could not be launched. Download the file instead."));
    }
  }

  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      portal
      align="end"
      role="menu"
      aria-label={uiText("Open in slicer")}
      trigger={
        primary || outline ? (
          <Button
            type="button"
            variant={outline ? "outline" : "default"}
            size={outline && size === "sm" ? "sm" : undefined}
            aria-haspopup="menu"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
          >
            {uiText("Open in slicer")}
            <ChevronDown className={chevronSize} aria-hidden />
          </Button>
        ) : (
          <button
            type="button"
            data-menu-trigger
            onClick={() => setOpen((o) => !o)}
            title={uiText("Open in slicer")}
            aria-label={uiText("Open in slicer")}
            aria-haspopup="menu"
            aria-expanded={open}
            className="inline-flex items-center gap-0.5 text-on-surface-variant hover:text-primary p-2 rounded hover:bg-surface-container-high transition-colors"
          >
            <ExternalLink className={iconSize} />
            {showLabel && <span className="px-1 text-xs">{uiText("Open in slicer")}</span>}
            <ChevronDown className={chevronSize} />
          </button>
        )
      }
      contentClassName="w-48 border border-border bg-popover p-1 text-popover-foreground shadow-lg"
    >
      <p className="px-3 py-2 text-xs text-muted-foreground">
        {slicers.length === 0
          ? uiText("No supported slicer handoff for this format. Download the original file.")
          : uiText(
              "Opening requires a registered slicer protocol and an address and certificate the slicer accepts.",
            )}
        {fileType === "3mf" && ` ${uiText("Opens the whole project, including all plates.")}`}
      </p>
      {orcaProject && (
        <button
          type="button"
          role="menuitem"
          onClick={() => openEditableProject(orcaProject)}
          className="block w-full rounded px-3 py-2 text-left text-sm hover:bg-popover-hover focus-visible:bg-popover-hover outline-none transition-colors"
        >
          {uiText("Open project in OrcaSlicer")}
        </button>
      )}
      {slicers.map(({ name, scheme }) => (
        <button
          key={scheme}
          type="button"
          role="menuitem"
          onClick={() => openInSlicer(scheme)}
          className="block w-full rounded px-3 py-2 text-left text-sm hover:bg-popover-hover focus-visible:bg-popover-hover outline-none transition-colors"
        >
          {name}
          {scheme === preferred && <span className="sr-only">{uiText(" (preferred)")}</span>}
        </button>
      ))}
      <button
        type="button"
        role="menuitem"
        onClick={() => void download()}
        className="block w-full rounded px-3 py-2 text-left text-sm hover:bg-popover-hover focus-visible:bg-popover-hover outline-none transition-colors"
      >
        {uiText("Download original file")}
      </button>
    </DropdownMenu>
  );
}

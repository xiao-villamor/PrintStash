import { copyText } from "@/lib/clipboard";

export function shareUrl(path: string): string {
  // Server-side rendering has no origin to prefix; the relative path is still usable.
  if (!("window" in globalThis)) return path;
  return `${window.location.origin}${path}`;
}

/** Whether the share link reached the clipboard; the dialog reports either outcome. */
export function copyReached(text: string): Promise<boolean> {
  return copyText(text).then(
    () => true,
    () => false,
  );
}

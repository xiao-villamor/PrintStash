import { shareUrl } from "@/lib/share-link";

export interface LabelAddress {
  url: string;
  onlyThisComputer: boolean;
}

function isLoopback(hostname: string): boolean {
  return (
    hostname === "localhost" ||
    hostname.endsWith(".localhost") ||
    hostname === "[::1]" ||
    hostname === "0.0.0.0" ||
    /^127(?:\.\d{1,3}){3}$/.test(hostname)
  );
}

/** The address a label opens, on the host this browser reaches PrintStash at. */
export function bedLabelAddress(path: string): LabelAddress {
  const url = shareUrl(path);
  return { url, onlyThisComputer: isLoopback(new URL(url).hostname) };
}

import { useEffect } from "react";

/** Names the browser tab while the page is open. */
export function useDocumentTitle(title: string): void {
  useEffect(() => {
    document.title = title;
  }, [title]);
}

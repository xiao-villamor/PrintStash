import { useLayoutEffect } from "react";

/** Opens the page at `top`, before it is painted. */
export function usePageScroll(top: number): void {
  useLayoutEffect(() => {
    window.scrollTo(0, top);
  }, [top]);
}

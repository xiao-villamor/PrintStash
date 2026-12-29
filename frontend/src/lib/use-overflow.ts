import { useLayoutEffect, useState, type RefObject } from "react";

/** Whether the content is taller than `height`, measured again as it changes size. */
export function useOverflow(content: RefObject<HTMLElement | null>, height: number): boolean {
  const [overflows, setOverflows] = useState(false);
  useLayoutEffect(() => {
    const element = content.current;
    if (!element) return;
    const measure = () => setOverflows(element.scrollHeight > height);
    measure();
    if (!("ResizeObserver" in window)) return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [content, height]);
  return overflows;
}

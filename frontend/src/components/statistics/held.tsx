import { memo, useState, type ReactNode } from "react";

import { cn } from "@/lib/utils";

const Freeze = memo(
  function Freeze({ children }: { held: boolean; children: ReactNode }) {
    return children;
  },
  (_, next) => next.held,
);

/**
 * A reading that stays on screen, dimmed, while the next range loads, so its
 * chart can move to it instead of starting over. Only the first read shows
 * `placeholder`. Give each scope its own `key`: one printer's reading never
 * stands in for another's.
 */
export function Held({
  waiting,
  placeholder,
  className,
  children,
}: {
  waiting: boolean;
  placeholder: ReactNode;
  className?: string;
  children: () => ReactNode;
}) {
  const [drawn, setDrawn] = useState(!waiting);
  if (!waiting && !drawn) setDrawn(true);
  if (waiting && !drawn) return placeholder;
  return (
    <div
      aria-busy={waiting || undefined}
      className={cn(
        "transition-opacity duration-fast ease-out motion-reduce:transition-none",
        waiting && "opacity-60 delay-200",
        className,
      )}
    >
      <Freeze held={waiting}>{waiting ? null : children()}</Freeze>
    </div>
  );
}

/* eslint-disable react-refresh/only-export-components */
import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "../lib/utils";

/**
 * A state word on a row or card: a hairline outline, a 6px dot in the state's
 * colour and the word in body text, the same dot-and-word the printer headings
 * use. The dot carries the meaning, so a list of states stays calm and the
 * word stays readable in both themes. `neutral` has a grey dot and no meaning.
 */
const chipVariants = cva(
  "inline-flex h-[22px] max-w-full items-center gap-1.5 whitespace-nowrap rounded-md border border-border bg-card px-2 text-xs font-medium leading-none text-foreground/80",
  {
    variants: {
      tone: {
        neutral: "",
        success: "",
        active: "",
        warning: "",
        destructive: "",
      },
      hasIcon: {
        true: "pl-1.5",
        false: "",
      },
    },
    defaultVariants: {
      tone: "neutral",
      hasIcon: false,
    },
  },
);

/** The state colour, drawn only on the dot or the icon. */
const MARK = {
  neutral: { dot: "bg-muted-foreground/60", icon: "text-muted-foreground" },
  success: { dot: "bg-success", icon: "text-success" },
  active: { dot: "bg-chart-1", icon: "text-chart-1" },
  warning: { dot: "bg-warning", icon: "text-warning" },
  destructive: { dot: "bg-destructive", icon: "text-destructive" },
} as const;

export interface ChipProps
  extends React.HTMLAttributes<HTMLSpanElement>, Pick<VariantProps<typeof chipVariants>, "tone"> {
  /** A 12px outline icon shown before the label; the chip hides it from assistive tech. */
  icon?: React.ReactNode;
}

function Chip({ className, tone, icon, children, ...props }: ChipProps) {
  const mark = MARK[tone ?? "neutral"];
  return (
    <span
      data-slot="chip"
      data-tone={tone ?? "neutral"}
      className={cn(chipVariants({ tone, hasIcon: icon != null }), className)}
      {...props}
    >
      {icon != null ? (
        <span
          aria-hidden
          className={cn("flex shrink-0 [&>svg]:size-3 [&>svg]:shrink-0", mark.icon)}
        >
          {icon}
        </span>
      ) : (
        <span aria-hidden className={cn("size-1.5 shrink-0 rounded-full", mark.dot)} />
      )}
      {children}
    </span>
  );
}

export { Chip, chipVariants };

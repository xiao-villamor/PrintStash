import {
  Children,
  cloneElement,
  isValidElement,
  useId,
  type ReactElement,
  type ReactNode,
} from "react";

import { useFieldError } from "@/lib/form-validation";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

/**
 * One field: label, control, optional hint and an error under the control.
 * Required fields carry no mark; a field that may stay empty says "(optional)"
 * in the muted token. Wire the control with `aria-invalid` and
 * `aria-describedby` set to `errorId` when `error` is present.
 */
export function FormField({
  label,
  htmlFor,
  children,
  hint,
  hintId,
  error,
  errorId,
  optional,
  className,
}: {
  label: ReactNode;
  htmlFor?: string;
  children: ReactNode;
  hint?: ReactNode;
  hintId?: string;
  error?: ReactNode;
  errorId?: string;
  optional?: boolean;
  className?: string;
}) {
  const contextError = useFieldError(htmlFor);
  const shownError = error ?? contextError;
  const generatedErrorId = useId();
  const describedBy = errorId ?? `${generatedErrorId}-error`;
  // An error shown under a control is tied to it: aria-invalid and aria-describedby
  // are added to a lone control child, keeping whatever it already declares.
  const control = (() => {
    if (!shownError || Children.count(children) !== 1 || !isValidElement(children)) return children;
    // SAFETY: the child is a lone control element; only its two aria props are read.
    const props = children.props as { "aria-invalid"?: boolean; "aria-describedby"?: string };
    const described = new Set([...(props["aria-describedby"]?.split(" ") ?? []), describedBy]);
    // SAFETY: same element, props typed to the two aria attributes written here.
    return cloneElement(children as ReactElement<typeof props>, {
      "aria-invalid": props["aria-invalid"] ?? true,
      "aria-describedby": [...described].filter(Boolean).join(" "),
    });
  })();
  const title = (
    <span className="mb-1.5 block text-field font-medium text-foreground">
      {label}
      {optional && (
        <>
          {" "}
          <span className="font-normal text-muted-foreground">{uiText("(optional)")}</span>
        </>
      )}
    </span>
  );

  return (
    <div className={cn("min-w-0", className)}>
      {htmlFor ? (
        <>
          <label className="block" htmlFor={htmlFor}>
            {title}
          </label>
          {control}
        </>
      ) : (
        <label className="block">
          {title}
          {control}
        </label>
      )}
      {hint && (
        <p id={hintId} className="mt-1 text-xs text-muted-foreground">
          {hint}
        </p>
      )}
      {shownError && (
        <p id={describedBy} role="alert" className="mt-1 text-xs text-destructive">
          {shownError}
        </p>
      )}
    </div>
  );
}

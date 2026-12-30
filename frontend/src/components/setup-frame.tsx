import type { ReactNode } from "react";
import { Check } from "lucide-react";
import { AuthFrame } from "@/components/auth-frame";
import { useI18n } from "@/lib/i18n";
import type { MessageKey } from "@/lib/locale";
import { cn } from "@/lib/utils";

const STEP_LABEL = {
  account: "setup.stepAccount",
  storage: "setup.stepStorage",
  appearance: "setup.stepAppearance",
  telemetry: "setup.stepTelemetry",
  failures: "setup.stepFailures",
  review: "setup.stepReview",
} as const satisfies Record<string, MessageKey>;

export type SetupStep = keyof typeof STEP_LABEL;

export interface SetupProgress {
  steps: readonly SetupStep[];
  current: SetupStep;
}

export function SetupFrame({
  progress,
  actions,
  children,
}: {
  progress?: SetupProgress;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const reached = progress ? progress.steps.indexOf(progress.current) : 0;

  return (
    <AuthFrame
      layout="setup"
      cardClassName="@container/setup max-w-2xl overflow-hidden rounded-lg"
      label={t("setup.welcome")}
    >
      {progress && (
        <ol
          aria-label={t("setup.progress")}
          className="flex flex-wrap gap-1 border-b border-border p-3 @min-[39rem]/setup:px-5"
        >
          {progress.steps.map((step, index) => {
            const current = index === reached;
            const done = index < reached;
            return (
              <li
                key={step}
                aria-current={current ? "step" : undefined}
                className={cn(
                  // Wrap whole steps together with their numbers when the sign-in art shares the row.
                  "flex min-w-0 flex-auto items-center gap-1.5 rounded-md p-1.5 text-sm @min-[29rem]/setup:@max-[36rem]/setup:gap-1 @min-[29rem]/setup:@max-[36rem]/setup:text-xs",
                  progress.steps.length > 5
                    ? "@min-[36rem]/setup:gap-1 @min-[36rem]/setup:text-xs"
                    : "@min-[39rem]/setup:gap-2 @min-[39rem]/setup:p-2",
                  current && "bg-accent font-semibold text-accent-foreground",
                  done && "text-foreground",
                  !current && !done && "text-muted-foreground",
                )}
              >
                <span
                  aria-hidden
                  className="flex size-5 shrink-0 items-center justify-center font-mono text-xs"
                >
                  {done ? <Check className="size-4" /> : index + 1}
                </span>
                <span className="min-w-0 break-words">{t(STEP_LABEL[step])}</span>
              </li>
            );
          })}
        </ol>
      )}
      <div className="min-w-0 p-5 sm:p-7">{children}</div>
      {actions && (
        <div className="flex items-center justify-between gap-3 border-t border-border px-5 py-4 sm:px-7">
          {actions}
        </div>
      )}
    </AuthFrame>
  );
}

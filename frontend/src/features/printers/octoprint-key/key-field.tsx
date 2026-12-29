import { ExternalLink, Loader2 } from "lucide-react";

import { Button, buttonVariants } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

import type { KeyRequest, OctoPrintKey } from "./use-octoprint-key";

const PROBLEMS = {
  refused: "octoprintKey.refused",
  expired: "octoprintKey.expired",
  unavailable: "octoprintKey.unavailable",
} as const;

function requestText(request: KeyRequest): string | null {
  switch (request.phase) {
    case "waiting":
      return uiText("octoprintKey.waiting");
    case "allowed":
      return uiText("octoprintKey.received");
    case "idle":
      return request.problem && uiText(PROBLEMS[request.problem]);
  }
}

/** The API key of a new OctoPrint: allowed there, or typed here. */
export function OctoPrintKeyField({
  octoprint,
  apiKey,
  onApiKeyChange,
  disabled,
}: {
  octoprint: OctoPrintKey;
  apiKey: string;
  onApiKeyChange: (apiKey: string) => void;
  disabled: boolean;
}) {
  useUiLocale();
  const { request } = octoprint;
  const text = requestText(request);
  const action = {
    idle: { label: uiText("octoprintKey.ask"), run: octoprint.ask },
    waiting: { label: uiText("octoprintKey.stop"), run: octoprint.drop },
    allowed: { label: uiText("octoprintKey.enterOwn"), run: octoprint.drop },
  }[request.phase];
  return (
    <>
      {octoprint.supported && (
        <div
          className={
            text === null
              ? undefined
              : "flex flex-wrap items-center gap-3 rounded-md border border-border bg-muted/30 p-3"
          }
        >
          <p
            role="status"
            className={
              text === null ? "sr-only" : "flex min-w-48 flex-1 items-center gap-2 text-sm"
            }
          >
            {request.phase === "waiting" && (
              <Loader2 className="size-4 shrink-0 animate-spin text-muted-foreground" aria-hidden />
            )}
            {text}
          </p>
          {request.phase === "waiting" && octoprint.address && (
            <a
              href={octoprint.address}
              target="_blank"
              rel="noopener noreferrer"
              className={buttonVariants({ variant: "outline", size: "sm" })}
            >
              <ExternalLink className="size-3.5" aria-hidden />
              {uiText("octoprintKey.open")}
            </a>
          )}
          <Button
            type="button"
            variant={request.phase === "idle" ? "outline" : "ghost"}
            size="sm"
            disabled={disabled}
            onClick={() => void action.run()}
          >
            {action.label}
          </Button>
        </div>
      )}
      {request.phase !== "allowed" && (
        <FormField htmlFor="octoprint-api-key" label={uiText("API key")}>
          <Input
            id="octoprint-api-key"
            type="password"
            value={apiKey}
            onChange={(e) => onApiKeyChange(e.target.value)}
            required
          />
        </FormField>
      )}
    </>
  );
}

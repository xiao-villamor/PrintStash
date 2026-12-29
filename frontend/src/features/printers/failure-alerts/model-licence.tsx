import type { FailureModelText } from "./text";

/** Who made the model and under which licence, beside every offer to install it. */
export function ModelLicence({ text, source }: { text: FailureModelText; source: string }) {
  return (
    <p className="text-xs text-muted-foreground">
      {text("licence")}{" "}
      <a
        href={source}
        target="_blank"
        rel="noreferrer"
        className="whitespace-nowrap text-primary hover:underline"
      >
        {text("source")}
      </a>
    </p>
  );
}

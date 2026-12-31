import {
  Box,
  Check,
  CircleAlert,
  CircleCheck,
  CircleSlash,
  CircleQuestionMark,
  Hourglass,
  LockKeyhole,
  QrCode as LabelIcon,
  ThumbsDown,
  ThumbsUp,
  WifiOff,
  type LucideIcon,
} from "lucide-react";
import { useNavigate } from "@tanstack/react-router";
import { useState, type ReactNode } from "react";

import { BrandMark } from "@/components/brand-mark";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { PublicImage } from "@/components/public-image";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { upcomingStart } from "@/features/printers/start-schedule";
import { bedFinishPhoto, bedPrintImage, type Bed, type BedPrint } from "@/lib/api/bed-labels";
import { parseApiError, userMessage } from "@/lib/errors";
import { formatDuration, timeAgo } from "@/lib/format";
import { knownUiText, uiText } from "@/lib/locale";
import { queueHoldLabel } from "@/lib/queue-holds";
import { useDocumentTitle } from "@/lib/use-document-title";
import { cn } from "@/lib/utils";
import type { PrintVerdict } from "@/types";
import { usePhoneLanguage } from "./use-phone-language";
import { useBedText, type BedText } from "./text";
import { useBed, useBedConfirmation, type Confirmation } from "./use-bed";
import { bedView, nextStart, printTitle, type BedView, type NextStart } from "./view";

type Verdicts = ReadonlyMap<number, PrintVerdict>;

function Screen({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col bg-background text-foreground">
      <header className="mx-auto flex h-14 w-full max-w-md shrink-0 items-center gap-2.5 px-4">
        <BrandMark className="size-5 shrink-0" />
        <span className="text-sm font-semibold tracking-tight">PrintStash</span>
      </header>
      <main className="mx-auto flex w-full max-w-md flex-1 flex-col gap-4 px-4 pb-6">
        {children}
      </main>
      {action && (
        <footer className="sticky bottom-0 border-t border-border bg-card">
          <div className="mx-auto grid w-full max-w-md gap-2 px-4 pb-[max(1rem,env(safe-area-inset-bottom))] pt-3">
            {action}
          </div>
        </footer>
      )}
    </div>
  );
}

function Message({
  icon: Icon,
  title,
  tone = "neutral",
  children,
}: {
  icon: LucideIcon;
  title: string;
  tone?: "neutral" | "success";
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 py-10 text-center">
      <span
        className={cn(
          "grid size-16 place-items-center rounded-full",
          tone === "success" ? "bg-success text-success-foreground" : "bg-muted text-foreground",
        )}
      >
        <Icon className="size-8" aria-hidden />
      </span>
      <h1 className="text-balance text-2xl font-semibold tracking-tight">{title}</h1>
      {children && (
        <div className="max-w-xs text-pretty text-base text-muted-foreground">{children}</div>
      )}
    </div>
  );
}

const ENDS = {
  completed: { icon: CircleCheck, text: "ended.completed", tone: "text-success" },
  failed: { icon: CircleAlert, text: "ended.failed", tone: "text-destructive" },
  cancelled: { icon: CircleSlash, text: "ended.cancelled", tone: "text-muted-foreground" },
  unknown: { icon: CircleQuestionMark, text: "ended.unknown", tone: "text-muted-foreground" },
} as const satisfies Record<BedPrint["ended"], { icon: LucideIcon; text: string; tone: string }>;

function nextDetail(next: NextStart, bedFirst: boolean, text: BedText): string | null {
  switch (next.kind) {
    case "none":
      return text("next.none");
    case "drained":
      return text("next.drained");
    case "maintenance":
      return text("next.maintenance");
    case "held":
      return queueHoldLabel(next.code);
    case "blocked":
      return knownUiText(next.code);
    case "scheduled":
      return upcomingStart(next.at);
    case "offline":
      return text("next.offline");
    case "error":
      return text("next.error");
    case "ready":
      return text(bedFirst ? "next.after" : "next.soon");
  }
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Card role="region" aria-label={title} className="min-w-0 p-4">
      <h2 className="text-sm font-medium text-muted-foreground">{title}</h2>
      <div className="mt-3">{children}</div>
    </Card>
  );
}

function PrintLine({
  image,
  name,
  large = false,
  children,
}: {
  image: string | null;
  name: string;
  large?: boolean;
  children?: ReactNode;
}) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      <div
        className={cn(
          "grid shrink-0 place-items-center overflow-hidden rounded-md bg-muted text-muted-foreground",
          large ? "size-20" : "size-12",
        )}
      >
        <PublicImage path={image} placeholder={<Box className="size-5" aria-hidden />} />
      </div>
      <div className="min-w-0 flex-1">
        <p
          className={cn(
            "wrap-anywhere font-semibold leading-snug",
            large ? "line-clamp-3 text-lg" : "line-clamp-2 text-base",
          )}
        >
          {printTitle(name)}
        </p>
        {children}
      </div>
    </div>
  );
}

function VerdictChoice({
  value,
  onChange,
  disabled,
  text,
}: {
  value: PrintVerdict | null;
  onChange: (value: PrintVerdict | null) => void;
  disabled: boolean;
  text: BedText;
}) {
  const choices = [
    { verdict: "good", icon: ThumbsUp, label: text("verdict.good") },
    { verdict: "bad", icon: ThumbsDown, label: text("verdict.bad") },
  ] as const;
  return (
    <div role="group" aria-label={text("verdict.ask")} className="mt-4">
      <p className="text-sm">
        {text("verdict.ask")}{" "}
        <span className="text-muted-foreground">({text("verdict.optional")})</span>
      </p>
      <div className="mt-2 grid grid-cols-2 gap-2">
        {choices.map(({ verdict, icon: Icon, label }) => {
          const chosen = value === verdict;
          return (
            <Button
              key={verdict}
              type="button"
              size="lg"
              variant="outline"
              aria-pressed={chosen}
              disabled={disabled}
              onClick={() => onChange(chosen ? null : verdict)}
              className={cn(chosen && "bg-accent text-accent-foreground")}
            >
              <Icon className="size-4" aria-hidden />
              {label}
            </Button>
          );
        })}
      </div>
    </div>
  );
}

function OnTheBed({
  token,
  prints,
  verdicts,
  onJudge,
  disabled,
  text,
}: {
  token: string;
  prints: readonly BedPrint[];
  verdicts: Verdicts;
  onJudge: (print: number, verdict: PrintVerdict | null) => void;
  disabled: boolean;
  text: BedText;
}) {
  return (
    <Section title={text("waiting.title")}>
      <ul className="grid gap-4">
        {prints.map((print) => {
          const { icon: Icon, text: said, tone } = ENDS[print.ended];
          return (
            <li key={print.id} className="border-t border-border pt-4 first:border-t-0 first:pt-0">
              <PrintLine
                large
                name={print.name}
                image={print.has_image ? bedPrintImage(token, print.id) : null}
              >
                <p className="mt-1 flex items-center gap-1.5 text-sm text-muted-foreground">
                  <Icon className={cn("size-4 shrink-0", tone)} aria-hidden />
                  <span>
                    <span>{text(said)}</span>
                    {print.finished_at && ` · ${timeAgo(print.finished_at)}`}
                  </span>
                </p>
              </PrintLine>
              {print.has_finish_photo && (
                <PublicImage
                  placeholder={null}
                  path={bedFinishPhoto(token, print.id)}
                  alt={uiText("Photo of {title} when it ended", { title: printTitle(print.name) })}
                  className="mt-3 h-auto max-h-72 rounded-md"
                />
              )}
              {print.can_judge && (
                <VerdictChoice
                  value={verdicts.get(print.id) ?? null}
                  onChange={(verdict) => onJudge(print.id, verdict)}
                  disabled={disabled}
                  text={text}
                />
              )}
            </li>
          );
        })}
      </ul>
    </Section>
  );
}

function CurrentPrint({
  bed,
  reported,
  text,
}: {
  bed: Bed;
  reported: Extract<BedView, { kind: "busy" }>["reported"];
  text: BedText;
}) {
  const left = bed.remaining_minutes ? formatDuration(bed.remaining_minutes * 60) : null;
  return (
    <Section title={text(`busy.${reported}`)}>
      <PrintLine large name={bed.current_name ?? uiText("Print name not reported")} image={null}>
        {left && (
          <p className="mt-1 text-sm text-muted-foreground">
            {uiText("Time remaining")} · {left}
          </p>
        )}
      </PrintLine>
      <p className="mt-4 text-sm text-muted-foreground">
        {text(bed.waits_for_release ? "busy.how" : "free.never")}
      </p>
    </Section>
  );
}

function NextInQueue({
  token,
  bed,
  bedFirst,
  text,
}: {
  token: string;
  bed: Bed;
  bedFirst: boolean;
  text: BedText;
}) {
  const next = nextStart(bed);
  const detail = nextDetail(next, bedFirst, text);
  const upcoming = next.kind === "drained" || next.kind === "maintenance" ? null : bed.next_print;
  return (
    <Section title={text("next.title")}>
      {upcoming ? (
        <PrintLine
          name={upcoming.name}
          image={upcoming.has_image ? bedPrintImage(token, upcoming.id) : null}
        >
          <p className="mt-0.5 text-sm text-muted-foreground">{detail}</p>
        </PrintLine>
      ) : (
        <p className="text-sm">{detail}</p>
      )}
    </Section>
  );
}

function PrinterHeading({ bed }: { bed: Bed }) {
  return (
    <div className="flex min-w-0 items-start justify-between gap-3">
      <h1 className="line-clamp-3 min-w-0 wrap-anywhere text-2xl font-semibold tracking-tight">
        {bed.printer_name}
      </h1>
      <span className="mt-1.5 shrink-0">
        <PrinterStatusBadge status={bed.status} />
      </span>
    </div>
  );
}

function Answered({
  bed,
  confirmation,
  token,
  text,
}: {
  bed: Bed;
  confirmation: Confirmation;
  token: string;
  text: BedText;
}) {
  return (
    <>
      <div role="status" className="flex flex-1 flex-col">
        <Message
          icon={Check}
          tone={confirmation === "confirmed" ? "success" : "neutral"}
          title={text(confirmation === "confirmed" ? "done.confirmed" : "done.answered")}
        >
          {bed.printer_name}
        </Message>
      </div>
      <NextInQueue token={token} bed={bed} bedFirst={false} text={text} />
    </>
  );
}

function BedContent({
  token,
  bed,
  answer: { confirmation, pending, error, confirm },
  verdicts,
  onVerdicts,
  text,
}: {
  token: string;
  bed: Bed;
  answer: ReturnType<typeof useBedConfirmation>;
  verdicts: Verdicts;
  onVerdicts: (verdicts: Verdicts) => void;
  text: BedText;
}) {
  useDocumentTitle(bed.printer_name);
  const view = bedView(bed);
  if (confirmation && view.kind === "free")
    return (
      <Screen>
        <Answered bed={bed} confirmation={confirmation} token={token} text={text} />
      </Screen>
    );
  const waiting = view.kind === "waiting";

  function judge(print: number, verdict: PrintVerdict | null) {
    const judged = new Map(verdicts);
    if (verdict === null) judged.delete(print);
    else judged.set(print, verdict);
    onVerdicts(judged);
  }

  const action = waiting && (
    <>
      {error ? (
        <p role="alert" className="text-center text-sm text-destructive">
          {parseApiError(error).status === 0 ? text("unanswered") : userMessage(error)}
        </p>
      ) : (
        <p className="text-center text-sm text-muted-foreground">{text("waiting.how")}</p>
      )}
      <Button
        size="lg"
        className="w-full text-base"
        loading={pending}
        onClick={() =>
          confirm(view.prints.map(({ id }) => ({ id, verdict: verdicts.get(id) ?? null })))
        }
      >
        {!pending && <Check className="size-5" aria-hidden />}
        {text("waiting.confirm")}
      </Button>
    </>
  );

  return (
    <Screen action={action}>
      <PrinterHeading bed={bed} />
      <div role="status" className="empty:hidden">
        {confirmation && (
          <p className="flex items-start gap-2 text-sm">
            <CircleCheck
              className={cn(
                "mt-0.5 size-4 shrink-0",
                confirmation === "confirmed" ? "text-success" : "text-muted-foreground",
              )}
              aria-hidden
            />
            {text(confirmation === "confirmed" ? "done.confirmed" : "done.newer")}
          </p>
        )}
      </div>
      {waiting && (
        <OnTheBed
          token={token}
          prints={view.prints}
          verdicts={verdicts}
          onJudge={judge}
          disabled={pending}
          text={text}
        />
      )}
      {view.kind === "busy" && <CurrentPrint bed={bed} reported={view.reported} text={text} />}
      {view.kind === "free" && (
        <Section title={text("free.title")}>
          <p className="text-sm">{text(bed.waits_for_release ? "free.how" : "free.never")}</p>
        </Section>
      )}
      <NextInQueue
        token={token}
        bed={bed}
        bedFirst={waiting || (view.kind === "busy" && bed.waits_for_release)}
        text={text}
      />
    </Screen>
  );
}

function SignInFirst({ token, text }: { token: string; text: BedText }) {
  const navigate = useNavigate();
  return (
    <Screen
      action={
        <Button
          size="lg"
          className="w-full text-base"
          onClick={() => void navigate({ to: "/login", state: { signInReturn: `/bed/${token}` } })}
        >
          {uiText("Sign in")}
        </Button>
      }
    >
      <Message icon={LockKeyhole} title={text("signIn.title")}>
        {text("signIn.how")}
      </Message>
    </Screen>
  );
}

/** What the label on a printer opens on a phone. Nothing happens until the person confirms. */
export function BedScreen({ token }: { token: string }) {
  usePhoneLanguage();
  const text = useBedText();
  const read = useBed(token);
  const answer = useBedConfirmation(token, read);
  const [verdicts, setVerdicts] = useState<Verdicts>(() => new Map());
  if (!text || read.status === "loading")
    return (
      <Screen>
        <div aria-busy="true" className="grid gap-4">
          <Skeleton className="h-8 w-3/4" />
          <Skeleton className="h-52 w-full" />
          <Skeleton className="h-28 w-full" />
        </div>
      </Screen>
    );
  switch (read.status) {
    case "gone":
      return (
        <Screen>
          <Message icon={LabelIcon} title={text("gone.title")}>
            {text("gone.how")}
          </Message>
        </Screen>
      );
    case "signedOut":
      return <SignInFirst token={token} text={text} />;
    case "denied":
      return (
        <Screen>
          <Message icon={LockKeyhole} title={text("denied.title")}>
            {text("denied.how")}
          </Message>
        </Screen>
      );
    case "limited":
      return (
        <Screen>
          <Message icon={Hourglass} title={text("limited.title")}>
            {text("limited.how")}
          </Message>
        </Screen>
      );
    case "unreachable":
      return (
        <Screen
          action={
            <Button size="lg" variant="outline" className="w-full" onClick={read.retry}>
              {uiText("Retry")}
            </Button>
          }
        >
          <Message icon={WifiOff} title={text("unreachable.title")}>
            {text("unreachable.how")}
          </Message>
        </Screen>
      );
    case "ready":
      return (
        <BedContent
          token={token}
          bed={read.bed}
          answer={answer}
          verdicts={verdicts}
          onVerdicts={setVerdicts}
          text={text}
        />
      );
  }
}

/**
 * The first things Home says: an administrator's setup checklist, checked off
 * from what the workshop already holds, and a member's tour of what they can
 * reach. Either can be put away, and the checklist leaves once it is done.
 */
import { Check, FolderClosed, Printer, Search, Upload, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Button, buttonVariants } from "@/components/ui/button";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { useAuth } from "@/lib/auth-context";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { useVaultConfigCommand } from "@/lib/queries/settings-config";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { VaultConfigRead } from "@/types";
import { useHomeDismissal } from "./dismissal";
import { Panel } from "./panel";
import { useWorkshopSetupReads } from "./reads";

const actionStyle = buttonVariants({ variant: "outline", size: "sm" });

type SetupStep = "models" | "printer" | "backups" | "filament" | "print" | "people";
const SETUP_ORDER = [
  "models",
  "printer",
  "backups",
  "filament",
  "print",
  "people",
] as const satisfies readonly SetupStep[];

const SETUP_STEPS = {
  models: {
    title: "workshop.setup.models",
    help: "workshop.setup.modelsHelp",
    action: "workshop.setup.modelsAction",
    href: "/getting-started",
  },
  printer: {
    title: "workshop.setup.printer",
    help: "workshop.setup.printerHelp",
    action: "workshop.setup.printerAction",
    href: "/printers",
  },
  backups: {
    title: "workshop.setup.backups",
    help: "workshop.setup.backupsHelp",
    action: "workshop.setup.backupsAction",
    href: "/settings?section=backups",
  },
  filament: {
    title: "workshop.setup.filament",
    help: "workshop.setup.filamentHelp",
    action: "workshop.setup.filamentAction",
    href: "/profiles",
  },
  print: {
    title: "workshop.setup.print",
    help: "workshop.setup.printHelp",
    action: "workshop.setup.printAction",
    href: "/printers?tab=queue",
  },
  people: {
    title: "workshop.setup.people",
    help: "workshop.setup.peopleHelp",
    action: "workshop.setup.peopleAction",
    href: "/settings?section=access",
  },
} as const satisfies Record<
  SetupStep,
  { title: MessageKey; help: MessageKey; action: MessageKey; href: string }
>;

function GuideRow({
  marker,
  title,
  help,
  done = false,
  action,
}: {
  marker: ReactNode;
  title: string;
  help: string;
  done?: boolean;
  action?: ReactNode;
}) {
  return (
    <li className="flex min-h-16 flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      {marker}
      <div className="min-w-0 flex-1 basis-64">
        <p
          className={
            done
              ? "text-sm font-medium text-muted-foreground line-through"
              : "text-sm font-medium text-foreground"
          }
        >
          {title}
        </p>
        {!done && <p className="text-sm text-muted-foreground">{help}</p>}
      </div>
      {action}
    </li>
  );
}

/** Backups run on this computer without another choice, so one press is enough. */
function StartBackups({ config }: { config: VaultConfigRead }) {
  const { t } = useI18n();
  const command = useVaultConfigCommand();
  const start = () =>
    command
      .mutateAsync({
        session: getSessionVersion(),
        base: config,
        payload: { automatic_backups_enabled: true },
      })
      .catch((error: unknown) => toast.error(error));
  return (
    <Button size="sm" variant="outline" loading={command.isPending} onClick={() => void start()}>
      {t("workshop.setup.backupsAction")}
    </Button>
  );
}

/**
 * Each step reads as done only from a successful read; a step whose read
 * failed stays off the list rather than claiming either answer.
 */
export function SetupChecklist({
  hasModels,
  hasPrinters,
}: {
  /** `undefined` while the read runs; `null` when it failed. */
  hasModels: boolean | null | undefined;
  hasPrinters: boolean | null | undefined;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { dismissed, dismiss } = useHomeDismissal("setup", user?.id);
  const show = !!user?.is_superuser && !dismissed;
  const { filaments, users, printed, config } = useWorkshopSetupReads(show);
  if (!show) return null;
  const pending = [filaments, users, printed, config].some(
    (read) => read.isPending && !read.isError,
  );
  if (pending || hasModels === undefined || hasPrinters === undefined) return null;
  const done = {
    models: hasModels,
    printer: hasPrinters,
    backups: config.isError ? null : (config.data?.automatic_backups_enabled ?? null),
    filament: filaments.isError ? null : (filaments.data?.length ?? 0) > 0,
    print: printed.isError
      ? null
      : (printed.data?.items ?? []).some(
          (item) => item.kind === "model" && !!item.model.print_summary?.last_printed_at,
        ),
    people: users.isError ? null : (users.data?.length ?? 0) > 1,
  } satisfies Record<SetupStep, boolean | null>;
  const steps = SETUP_ORDER.filter((step) => done[step] !== null);
  const finished = steps.filter((step) => done[step]).length;
  if (finished === steps.length) return null;
  return (
    <Panel
      title={t("workshop.setup.title")}
      status={
        <span className="flex items-center gap-2">
          <MeasureBar fraction={finished / steps.length} className="h-1.5 w-16" />
          {t("workshop.setup.progress", { done: String(finished), total: String(steps.length) })}
        </span>
      }
      action={
        <Button size="sm" variant="ghost" onClick={dismiss}>
          {t("workshop.hideGuide")}
        </Button>
      }
    >
      <ol className="divide-y divide-border">
        {steps.map((step) => {
          const copy = SETUP_STEPS[step];
          const complete = done[step] === true;
          return (
            <GuideRow
              key={step}
              done={complete}
              title={t(copy.title)}
              help={t(copy.help)}
              marker={
                complete ? (
                  <span className="grid size-6 shrink-0 place-items-center rounded-full bg-success/15 text-success">
                    <Check aria-hidden className="size-3.5" />
                    <span className="sr-only">{t("workshop.setup.done")}</span>
                  </span>
                ) : (
                  <span
                    aria-hidden
                    className="size-6 shrink-0 rounded-full border border-dashed border-border-strong"
                  />
                )
              }
              action={
                !complete &&
                (step === "backups" && config.data?.automatic_local_backup_enabled ? (
                  <StartBackups config={config.data} />
                ) : (
                  <Link href={copy.href} className={actionStyle}>
                    {t(copy.action)}
                  </Link>
                ))
              }
            />
          );
        })}
      </ol>
    </Panel>
  );
}

interface WelcomeItem {
  key: string;
  icon: LucideIcon;
  title: MessageKey;
  help: MessageKey;
  action: MessageKey;
  href: string;
}

/** A member's first look: the places this account can reach, until they put it away. */
export function MemberWelcome({
  libraryHref,
  canImport,
  hasPrinters,
  emptyLibrary,
}: {
  libraryHref: string;
  canImport: boolean;
  hasPrinters: boolean;
  /** Nothing is shared with this account yet. */
  emptyLibrary: boolean;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { dismissed, dismiss } = useHomeDismissal("welcome", user?.id);
  if (!user || user.is_superuser || dismissed) return null;
  const items: WelcomeItem[] = [
    {
      key: "library",
      icon: FolderClosed,
      title: "workshop.welcome.library",
      help: "workshop.welcome.libraryHelp",
      action: "workshop.welcome.libraryAction",
      href: libraryHref,
    },
    {
      key: "search",
      icon: Search,
      title: "workshop.welcome.search",
      help: "workshop.welcome.searchHelp",
      action: "Search",
      href: "/search",
    },
    ...(canImport
      ? [
          {
            key: "import",
            icon: Upload,
            title: "workshop.welcome.import",
            help: "workshop.welcome.importHelp",
            action: "workshop.import",
            href: "/?upload=1",
          } satisfies WelcomeItem,
        ]
      : []),
    ...(hasPrinters
      ? [
          {
            key: "printers",
            icon: Printer,
            title: "workshop.welcome.printers",
            help: "workshop.welcome.printersHelp",
            action: "nav.printers",
            href: "/printers",
          } satisfies WelcomeItem,
        ]
      : []),
  ];
  return (
    <Panel
      title={t("workshop.welcome.title")}
      action={
        <Button size="sm" variant="ghost" onClick={dismiss}>
          {t("workshop.hideGuide")}
        </Button>
      }
    >
      <ul className="divide-y divide-border">
        {items.map(({ key, icon: Icon, title, help, action, href }) => (
          <GuideRow
            key={key}
            title={t(title)}
            help={t(help)}
            marker={
              <span className="grid size-8 shrink-0 place-items-center rounded-md border border-border bg-muted/40">
                <Icon aria-hidden className="size-4 text-muted-foreground" />
              </span>
            }
            action={
              <Link href={href} className={actionStyle}>
                {t(action)}
              </Link>
            }
          />
        ))}
      </ul>
      {emptyLibrary && (
        <p className="border-t border-border px-4 py-3 text-sm text-muted-foreground">
          {t("workshop.welcome.nothingShared")}
        </p>
      )}
    </Panel>
  );
}

/** Every widget Home can draw: how menus name and describe it, who may place it, and what draws it. */
import {
  Activity,
  Award,
  CalendarDays,
  Clock,
  Cpu,
  Database,
  Disc3,
  FolderClosed,
  FolderOpen,
  History,
  Inbox,
  Library,
  ListOrdered,
  Play,
  Printer,
  TriangleAlert,
  Weight,
  type LucideIcon,
} from "lucide-react";
import type { ComponentType } from "react";
import type { HomeWidget } from "@/lib/api/home";
import type { MessageKey } from "@/lib/i18n";
import { SpoolsWidget, StorageWidget } from "./admin";
import {
  CollectionsWidget,
  HeaviestModelsWidget,
  InboxWidget,
  LibraryFiguresWidget,
} from "./library";
import { ContinueWidget, RecentModelsWidget } from "./models";
import { PrintersWidget } from "./printers";
import { ReadyToPrintWidget } from "./ready";
import { ClockWidget, SystemLoadWidget } from "./system";
import { UtilizationWidget } from "./utilization";
import {
  AttentionWidget,
  MostPrintedWidget,
  PrinterActivityWidget,
  PrintMonthWidget,
} from "./workshop";

/** The groups the add dialog files widgets under, in the order it lists them. */
export const WIDGET_TOPICS = ["library", "printing", "workshop"] as const;
export type WidgetTopic = (typeof WIDGET_TOPICS)[number];

export const TOPIC_LABEL = {
  library: "workshop.topic.library",
  printing: "workshop.topic.printing",
  workshop: "workshop.topic.workshop",
} satisfies Record<WidgetTopic, MessageKey>;

export interface WidgetEntry {
  title: MessageKey;
  /** One sentence on what the widget shows, for the add dialog. */
  description: MessageKey;
  icon: LucideIcon;
  topic: WidgetTopic;
  /** Mirrors the server's `ADMIN_WIDGETS`: only an administrator may place it. */
  admin: boolean;
  Component: ComponentType;
}

export const WIDGETS = {
  recent_models: {
    title: "workshop.widget.recent_models",
    description: "workshop.about.recent_models",
    icon: History,
    topic: "library",
    admin: false,
    Component: RecentModelsWidget,
  },
  continue: {
    title: "workshop.widget.continue",
    description: "workshop.about.continue",
    icon: FolderOpen,
    topic: "library",
    admin: false,
    Component: ContinueWidget,
  },
  library_figures: {
    title: "workshop.widget.library_figures",
    description: "workshop.about.library_figures",
    icon: Library,
    topic: "library",
    admin: false,
    Component: LibraryFiguresWidget,
  },
  collections: {
    title: "workshop.widget.collections",
    description: "workshop.about.collections",
    icon: FolderClosed,
    topic: "library",
    admin: false,
    Component: CollectionsWidget,
  },
  heaviest_models: {
    title: "workshop.widget.heaviest_models",
    description: "workshop.about.heaviest_models",
    icon: Weight,
    topic: "library",
    admin: false,
    Component: HeaviestModelsWidget,
  },
  inbox: {
    title: "workshop.widget.inbox",
    description: "workshop.about.inbox",
    icon: Inbox,
    topic: "library",
    admin: false,
    Component: InboxWidget,
  },
  printers: {
    title: "workshop.widget.printers",
    description: "workshop.about.printers",
    icon: Printer,
    topic: "printing",
    admin: false,
    Component: PrintersWidget,
  },
  ready_to_print: {
    title: "workshop.widget.ready_to_print",
    description: "workshop.about.ready_to_print",
    icon: Play,
    topic: "printing",
    admin: false,
    Component: ReadyToPrintWidget,
  },
  attention: {
    title: "workshop.widget.attention",
    description: "workshop.about.attention",
    icon: TriangleAlert,
    topic: "printing",
    admin: false,
    Component: AttentionWidget,
  },
  print_month: {
    title: "workshop.widget.print_month",
    description: "workshop.about.print_month",
    icon: CalendarDays,
    topic: "printing",
    admin: true,
    Component: PrintMonthWidget,
  },
  utilization: {
    title: "workshop.widget.utilization",
    description: "workshop.about.utilization",
    icon: Activity,
    topic: "printing",
    admin: true,
    Component: UtilizationWidget,
  },
  most_printed: {
    title: "workshop.widget.most_printed",
    description: "workshop.about.most_printed",
    icon: Award,
    topic: "printing",
    admin: true,
    Component: MostPrintedWidget,
  },
  printer_activity: {
    title: "workshop.widget.printer_activity",
    description: "workshop.about.printer_activity",
    icon: ListOrdered,
    topic: "printing",
    admin: true,
    Component: PrinterActivityWidget,
  },
  spools: {
    title: "workshop.widget.spools",
    description: "workshop.about.spools",
    icon: Disc3,
    topic: "printing",
    admin: true,
    Component: SpoolsWidget,
  },
  clock: {
    title: "workshop.widget.clock",
    description: "workshop.about.clock",
    icon: Clock,
    topic: "workshop",
    admin: false,
    Component: ClockWidget,
  },
  storage: {
    title: "workshop.widget.storage",
    description: "workshop.about.storage",
    icon: Database,
    topic: "workshop",
    admin: true,
    Component: StorageWidget,
  },
  system_load: {
    title: "workshop.widget.system_load",
    description: "workshop.about.system_load",
    icon: Cpu,
    topic: "workshop",
    admin: true,
    Component: SystemLoadWidget,
  },
} satisfies Record<HomeWidget, WidgetEntry>;

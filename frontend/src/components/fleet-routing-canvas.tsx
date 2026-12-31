import { blockedReasonText, routingHold, queuedWait } from "@/features/printers/routing-hold";
import { jobTitle, reportedTitle } from "@/lib/queue-job-name";
import { queueHoldLabel } from "@/lib/queue-holds";
import { routingLayout, type StationKind } from "./fleet-routing-layout";
import { candidates, isRunning, routes, turn } from "./fleet-routing-edges";
import { useLayoutEffect, useRef, useState } from "react";
import {
  Background,
  Handle,
  Position,
  ReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import {
  ChevronRight,
  Cable,
  ChevronLeft,
  FileBox,
  Focus,
  GitBranch,
  Layers3,
  Minus,
  Plus,
} from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { Button } from "@/components/ui/button";
import { formatMinutes } from "@/lib/format";
import { knownUiText, uiText } from "@/lib/locale";
import { upcomingStart } from "@/features/printers/start-schedule";
import { Link } from "@/lib/link";
import { printerArtwork } from "@/lib/orca-printer-images";
import { usePrinterArtworkPreference } from "@/lib/printer-card-display";
import type { FleetSummary, PrinterRead, PrintJobRead, RoutingStrategy } from "@/types";
import "@xyflow/react/dist/style.css";
import "./fleet-routing-canvas.css";

declare module "react" {
  interface CSSProperties {
    "--map-height"?: string;
  }
}

type Machine = FleetSummary["printers"][number];
type Station = Node<
  {
    kind: StationKind;
    title: string;
    detail: string;
    chosen: boolean;
    image?: string;
    held?: boolean;
    printerStatus?: Machine["status"];
    printing?: boolean;
    progress?: number | null;
    remaining?: number | null;
    select: (button: HTMLButtonElement) => void;
  },
  "station"
>;

const icons = { job: FileBox, rule: GitBranch, printer: Printer3D, inlet: Layers3 };
const nodeTypes = { station: StationNode };
const pageSize = 3;
function strategyLabel(strategy: RoutingStrategy) {
  return strategy === "manual"
    ? uiText("queue.chosenByHand")
    : strategy === "least_busy"
      ? uiText("Least busy")
      : uiText("Default printer");
}
function routeLabel(kind: "assigned" | "printing" | "possible") {
  if (kind === "assigned") return uiText("Assigned route");
  return kind === "printing" ? uiText("Printing") : uiText("fleet.routing.possibleRoute");
}
function scope(printers: number) {
  return printers > 0 && uiText("fleet.routing.printerCount", { count: printers });
}
function machineState(row: Machine) {
  if (row.status === "error") return uiText("Error");
  const hold = routingHold(row);
  if (hold) return hold;
  if (row.status === "ready" && row.current_job_id != null) return uiText("Review active job");
  if (row.status === "ready") return uiText("Ready");
  if (row.status === "printing") return uiText("Printing");
  if (row.status === "paused") return uiText("Paused");
  return row.status === "offline" ? uiText("Offline") : uiText("Unknown");
}

function StationNode({ data, sourcePosition, targetPosition }: NodeProps<Station>) {
  const Icon = icons[data.kind];
  return (
    <div
      className="routing-station"
      data-kind={data.kind}
      data-chosen={data.chosen}
      data-held={data.held}
      data-printer-status={data.printerStatus}
      data-printing={data.printing}
    >
      {data.kind !== "job" && data.kind !== "inlet" && (
        <Handle
          type="target"
          position={targetPosition ?? Position.Left}
          isConnectable={data.kind === "printer"}
        />
      )}
      <button
        type="button"
        aria-pressed={data.chosen}
        onClick={({ currentTarget }) => data.select(currentTarget)}
      >
        <span className="routing-station-glyph">
          {data.image ? (
            <img
              alt=""
              src={data.image}
              onError={(e) => {
                const fallback = printerArtwork(null).imageUrl;
                if (e.currentTarget.getAttribute("src") !== fallback)
                  e.currentTarget.src = fallback;
              }}
            />
          ) : (
            <Icon className="size-5" />
          )}
        </span>
        <span className="routing-station-copy">
          <strong title={data.title}>{data.title}</strong>
          <span title={data.detail}>{data.detail}</span>
        </span>
      </button>
      {data.progress !== undefined && (
        <div className="routing-print-progress">
          <div>
            <strong>
              {data.progress === null
                ? uiText("Awaiting progress")
                : Math.round(100 * data.progress) + "%"}
            </strong>
            {data.remaining != null && (
              <span>{uiText("workshop.timeLeft", { value1: formatMinutes(data.remaining) })}</span>
            )}
          </div>
          <progress aria-label={uiText("Progress")} value={data.progress ?? undefined} max={1} />
        </div>
      )}
      {data.kind !== "printer" && (
        <Handle
          type="source"
          position={sourcePosition ?? Position.Right}
          isConnectable={data.kind === "job"}
        />
      )}
    </div>
  );
}

interface Props {
  rows: Machine[];
  printers: PrinterRead[];
  jobs: PrintJobRead[];
  listed: ReadonlyMap<number, PrintJobRead>;
  placeOf: (job: PrintJobRead) => string;
  onEdit: (job: PrintJobRead, printer?: PrinterRead) => void;
  onAdd?: () => void;
  onJobs: (id: string, active: boolean) => void;
}
export function RoutingMap({
  rows,
  printers,
  jobs,
  listed,
  placeOf,
  onEdit,
  onAdd,
  onJobs,
}: Props) {
  const stage = useRef<HTMLDivElement>(null);
  const inspector = useRef<HTMLElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [zoomStep, setZoomStep] = useState(0);
  useLayoutEffect(() => {
    const element = stage.current;
    if (!element) return;
    const measure = () => {
      const { clientWidth: width, clientHeight: height } = element;
      setSize((last) =>
        last.width === width && last.height === height ? last : { width, height },
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const artwork = usePrinterArtworkPreference();
  const [selection, setSelection] = useState<{ id: string; trigger?: HTMLButtonElement } | null>(
    null,
  );
  const selected = selection?.id;
  // The inspector changes height with the selection. Scroll after that
  // commit so the old content cannot anchor a short viewport past Back.
  useLayoutEffect(() => {
    if (!selection?.trigger || !inspector.current || !stage.current) return;
    if (
      inspector.current.getBoundingClientRect().top <
      stage.current.getBoundingClientRect().bottom - 1
    )
      return;
    inspector.current.focus({ preventScroll: true });
    inspector.current.scrollIntoView({ block: "start" });
  }, [selection]);
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(jobs.length / pageSize));
  const currentPage = Math.min(page, pages - 1);
  const visible = jobs.slice(currentPage * pageSize, (currentPage + 1) * pageSize);
  const nodes: Station[] = [];
  const available = rows.filter(
    (r) =>
      r.status === "ready" &&
      r.current_job_id == null &&
      !r.drain_mode &&
      !r.pending_operator_release &&
      !r.maintenance,
  );
  const running = rows.filter(isRunning);
  const activeRoute = running.length > 0;
  const queueLanes = visible.length + Number(activeRoute);
  const visibleLanes = Math.max(1, queueLanes);
  const layout = routingLayout(
    size,
    visibleLanes,
    rows.map((row) => isRunning(row)),
    1 + zoomStep / 5,
  );
  const compact = layout.mode !== "wide";

  function ruleDetail(job: PrintJobRead, machine: PrinterRead | undefined) {
    if (job.hold_reason) return queueHoldLabel(job.hold_reason);
    if (job.blocked_reason) return blockedReasonText(job.blocked_reason, machine?.status);
    if (machine) return uiText("queue.waitsTurn");
    return [job.target_group || uiText("All groups"), scope(candidates(job, rows).length)]
      .filter(Boolean)
      .join(" · ");
  }

  function node(id: string, index: number, data: Omit<Station["data"], "select" | "chosen">) {
    nodes.push({
      id,
      type: "station",
      position: layout.position(data.kind, index),
      style: { width: layout.stationWidth },
      sourcePosition: !compact
        ? Position.Right
        : data.kind !== "rule"
          ? Position.Bottom
          : layout.mode === "stacked"
            ? Position.Left
            : Position.Right,
      targetPosition: compact && data.kind === "rule" ? Position.Top : Position.Left,
      data: {
        ...data,
        chosen: id === selected,
        select: (button) => {
          if (id === "running") onJobs("all", true);
          else if (id === "inlet" && onAdd) onAdd();
          else setSelection(id === "dispatcher" ? null : { id, trigger: button });
        },
      },
    });
  }
  if (activeRoute || !visible.length) {
    const input = activeRoute ? "running" : "inlet";
    node(input, 0, {
      kind: "inlet",
      title: activeRoute ? uiText("Active jobs") : uiText("No queued jobs"),
      detail: activeRoute
        ? uiText("{count} running", { count: running.length })
        : uiText("Add a saved Revision"),
    });
    node("dispatcher", 0, {
      kind: "rule",
      title: uiText("Farm dispatcher"),
      detail: activeRoute ? uiText("Dispatched to printer") : uiText("Waiting for queued work"),
    });
  }
  visible.forEach((job, index) => {
    const id = "job-" + job.id;
    const rule = "rule-" + job.id;
    const lane = index + Number(activeRoute);
    const machine = printers.find((printer) => printer.id === job.printer_id);
    const waiting = job.hold_reason ? null : queuedWait(job, machine);
    node(id, lane, {
      kind: "job",
      title: jobTitle(job),
      detail: [
        upcomingStart(job.scheduled_start_at) ?? placeOf(job),
        job.priority && job.priority !== "normal" && knownUiText(job.priority),
      ]
        .filter(Boolean)
        .join(" · "),
    });
    node(rule, lane, {
      kind: "rule",
      title:
        waiting?.title ??
        (machine
          ? uiText("queue.goesTo", { printer: machine.name })
          : strategyLabel(job.routing_strategy)),
      detail: waiting?.detail ?? ruleDetail(job, machine),
      held: !!(job.hold_reason || job.blocked_reason || waiting),
    });
  });
  rows.forEach((row, index) => {
    const printer = printers.find((p) => p.id === row.printer_id);
    const active = row.status === "printing" || row.status === "paused";
    node("printer-" + row.printer_id, index, {
      kind: "printer",
      printerStatus: row.status,
      title: row.name,
      detail: [
        machineState(row),
        row.current_job_name && reportedTitle(listed, row.current_job_id, row.current_job_name),
      ]
        .filter(Boolean)
        .join(" · "),
      image:
        artwork === "off"
          ? undefined
          : printerArtwork(artwork === "model" ? printer?.model_name : null).imageUrl,
      held: !!(row.maintenance || row.pending_operator_release || row.drain_mode),
      printing: row.status === "printing",
      progress: active ? row.progress : undefined,
      remaining: active ? row.remaining_minutes : undefined,
    });
  });
  const drawn = routes(rows, visible, selected);
  const heights = new Map(nodes.map((station) => [station.id, station.position.y]));
  const edges: Edge[] = drawn.map(({ source, target, kind, lane }) => ({
    id: source + ":" + target,
    source,
    target,
    type: "smoothstep",
    className: `routing-link-${kind}`,
    pathOptions: {
      borderRadius: 10,
      stepPosition: turn(
        lane,
        visibleLanes,
        (heights.get(target) ?? 0) < (heights.get(source) ?? 0),
      ),
    },
  }));
  const selectedJob = visible.find(
    (job) => selected === "job-" + job.id || selected === "rule-" + job.id,
  );
  const selectedPrinter = rows.find((row) => selected === "printer-" + row.printer_id);
  const selectedMachine = printers.find((p) => p.id === selectedJob?.printer_id);
  const selectedWait = selectedJob && queuedWait(selectedJob, selectedMachine);
  const canConnect = (c: Pick<Connection, "source" | "target">) =>
    visible.some((j) => "job-" + j.id === c.source) &&
    printers.some((p) => p.access.can_print && "printer-" + p.id === c.target);
  function connect(c: Connection) {
    if (!canConnect(c)) return;
    const job = visible.find((j) => "job-" + j.id === c.source);
    const printer = printers.find((p) => "printer-" + p.id === c.target);
    if (job && printer) onEdit(job, printer);
  }
  const overview = !selectedJob && !selectedPrinter;
  return (
    <div className="routing-workspace">
      <div className="routing-grid">
        <div
          ref={stage}
          className="routing-stage"
          data-layout={layout.mode}
          style={
            layout.mode === "wide" ? { "--map-height": `${layout.contentHeight}px` } : undefined
          }
        >
          <div className="routing-scroll">
            <div className="routing-canvas" style={layout.canvas}>
              <ReactFlow
                viewport={layout.viewport}
                panOnDrag={false}
                zoomOnPinch={false}
                zoomOnDoubleClick={false}
                autoPanOnNodeFocus={false}
                autoPanOnConnect={false}
                nodes={nodes}
                edges={edges}
                nodeTypes={nodeTypes}
                minZoom={0.18}
                maxZoom={2}
                nodesDraggable={false}
                nodesFocusable={false}
                edgesFocusable={false}
                elementsSelectable={false}
                deleteKeyCode={null}
                zoomOnScroll={false}
                panOnScroll={false}
                preventScrolling={false}
                onConnect={connect}
                isValidConnection={canConnect}
                onPaneClick={() => setSelection(null)}
              >
                <Background gap={19} size={1} color="var(--border)" />
              </ReactFlow>
            </div>
          </div>
          <div className="routing-key">
            {(["assigned", "printing", "possible"] as const).map(
              (kind) =>
                drawn.some(
                  (route) => (route.kind === "selected" ? "assigned" : route.kind) === kind,
                ) && (
                  <div key={kind} data-route={kind}>
                    <i />
                    {routeLabel(kind)}
                  </div>
                ),
            )}
          </div>

          <div className="routing-camera" role="group" aria-label={uiText("Canvas controls")}>
            <Button
              variant="ghost"
              size="icon"
              aria-label={uiText("Zoom out")}
              disabled={zoomStep <= -1}
              onClick={() => setZoomStep((step) => step - 1)}
            >
              <Minus />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              aria-label={uiText("Fit map")}
              onClick={() => setZoomStep(0)}
            >
              <Focus />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              aria-label={uiText("Zoom in")}
              disabled={zoomStep >= 5}
              onClick={() => setZoomStep((step) => step + 1)}
            >
              <Plus />
            </Button>
          </div>
          {pages > 1 && (
            <div className="routing-pager">
              <Button
                variant="ghost"
                size="icon"
                aria-label={uiText("Previous")}
                disabled={!currentPage}
                onClick={() => setPage(currentPage - 1)}
              >
                <ChevronLeft />
              </Button>
              <span>
                {currentPage + 1} / {pages}
              </span>
              <Button
                variant="ghost"
                size="icon"
                aria-label={uiText("Next")}
                disabled={currentPage + 1 >= pages}
                onClick={() => setPage(currentPage + 1)}
              >
                <ChevronRight />
              </Button>
            </div>
          )}
        </div>
        <aside
          ref={inspector}
          tabIndex={-1}
          className="routing-inspector"
          aria-label={uiText("Route inspector")}
        >
          {!overview && (
            <Button
              size="xs"
              variant="ghost"
              onClick={() => {
                setSelection(null);
                selection?.trigger?.focus({ preventScroll: true });
                selection?.trigger?.scrollIntoView({ block: "center" });
              }}
            >
              <ChevronLeft />
              {uiText("Farm dispatcher")}
            </Button>
          )}
          <div className="routing-inspector-title">
            <h3>
              {selectedPrinter?.name ??
                (selectedJob ? jobTitle(selectedJob) : uiText("Farm dispatcher"))}
            </h3>
          </div>
          {selectedJob ? (
            <>
              <dl>
                <dt>{uiText("Routing")}</dt>
                <dd>{strategyLabel(selectedJob.routing_strategy)}</dd>
                <dt>{uiText("Destination")}</dt>
                <dd>{selectedMachine?.name ?? uiText("Unassigned")}</dd>
                <dt>{uiText("Priority")}</dt>
                <dd>{knownUiText(selectedJob.priority ?? "normal")}</dd>
                {(selectedJob.hold_reason || selectedJob.blocked_reason || selectedWait) && (
                  <>
                    <dt>{uiText("Status")}</dt>
                    <dd>
                      {selectedJob.hold_reason
                        ? queueHoldLabel(selectedJob.hold_reason)
                        : (selectedWait?.detail ??
                          blockedReasonText(
                            selectedJob.blocked_reason ?? "",
                            selectedMachine?.status,
                          ))}
                    </dd>
                  </>
                )}
              </dl>
              <Button variant="outline" size="sm" onClick={() => onEdit(selectedJob)}>
                {uiText("Edit routing")}
              </Button>
            </>
          ) : selectedPrinter ? (
            <>
              <dl>
                <dt>{uiText("Routing")}</dt>
                <dd data-printer-status={selectedPrinter.status}>
                  {machineState(selectedPrinter)}
                </dd>
                <dt>{uiText("Current job")}</dt>
                <dd>
                  {selectedPrinter.current_job_name
                    ? reportedTitle(
                        listed,
                        selectedPrinter.current_job_id,
                        selectedPrinter.current_job_name,
                      )
                    : uiText("No active print")}
                </dd>
                <dt>{uiText("Next job")}</dt>
                <dd>
                  {selectedPrinter.next_job_name
                    ? [
                        reportedTitle(
                          listed,
                          selectedPrinter.next_job_id,
                          selectedPrinter.next_job_name,
                        ),
                        upcomingStart(selectedPrinter.next_start_at),
                      ]
                        .filter(Boolean)
                        .join(" · ")
                    : uiText("No queued job")}
                </dd>
              </dl>
              <Link
                className="routing-detail-link"
                href={"/printers/" + selectedPrinter.printer_id}
              >
                {uiText("Open printer")}
                <ChevronRight className="size-4" />
              </Link>
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  onJobs(String(selectedPrinter.printer_id), !!selectedPrinter.current_job_id)
                }
              >
                {uiText("Filter jobs")}
              </Button>
            </>
          ) : (
            <>
              <div className="routing-capacity">
                <div>
                  <span>{uiText("Available capacity")}</span>
                  <strong>
                    {available.length} <small>/ {rows.length}</small>
                  </strong>
                </div>
                <div className="routing-capacity-meter" aria-hidden="true">
                  {rows.map((row) => (
                    <i
                      key={row.printer_id}
                      data-available={available.includes(row)}
                      data-running={running.includes(row)}
                    />
                  ))}
                </div>
                <p>
                  {jobs.length === 0
                    ? uiText("Queue is empty")
                    : jobs.length === 1
                      ? uiText("1 item in queue")
                      : uiText("{count} items in queue", { count: jobs.length })}
                  <span> · </span>
                  {uiText("{count} running", { count: running.length })}
                </p>
              </div>
              <div className="routing-directory" aria-label={uiText("Printers")}>
                {rows.map((row) => (
                  <button
                    key={row.printer_id}
                    type="button"
                    onClick={() => setSelection({ id: "printer-" + row.printer_id })}
                  >
                    <Printer3D className="size-4" />
                    <span>
                      <strong>{row.name}</strong>
                      <small data-printer-status={row.status}>{machineState(row)}</small>
                    </span>
                    <ChevronRight className="size-4" />
                  </button>
                ))}
              </div>
            </>
          )}
        </aside>
      </div>
      <div className="routing-foot">
        <Cable className="size-4" />
        {uiText("Drag a queued job’s port to a printer, or select the job and edit its routing.")}
      </div>
    </div>
  );
}

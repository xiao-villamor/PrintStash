import { useImperativeHandle, useRef, type Ref } from "react";
import { ChevronUp } from "lucide-react";
import { Vector3, type OrthographicCamera, type Quaternion } from "three";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { View } from "./plate";
import type { SliceText } from "./text";

export interface ViewCubeHandle {
  update(camera: OrthographicCamera): void;
}

interface Props {
  ref: Ref<ViewCubeHandle>;
  text: SliceText;
  view: (name: View) => void;
}

const faces = [
  ["top", 2, 1],
  ["front", 1, -1],
  ["right", 0, 1],
  ["left", 0, -1],
  ["rear", 1, 1],
  ["bottom", 2, -1],
] as const;
const fills = ["bg-surface-container-highest", "bg-surface-container", "bg-surface-bright"];
const corners = [
  [-1, -1],
  [1, -1],
  [1, 1],
  [-1, 1],
];
const radius = 27;
const center = 48;

function control(button: HTMLButtonElement) {
  const label = button.querySelector("span")!;
  return {
    button,
    label,
    arrow: button.querySelector("svg")!,
    halfWidth: (label.offsetWidth || label.textContent.length * 6) / 2,
  };
}

function place(button: HTMLButtonElement, x: number, y: number, dx: number, dy: number) {
  button.style.left = `${x - dx}px`;
  button.style.top = `${y - dy}px`;
  button.style.width = `${2 * dx}px`;
  button.style.height = `${2 * dy}px`;
}

function draw(controls: ReturnType<typeof control>[], rotation: Quaternion) {
  const inverse = rotation.clone().invert();
  const axes = [new Vector3(1, 0, 0), new Vector3(0, 1, 0), new Vector3(0, 0, 1)];
  for (const axis of axes) axis.applyQuaternion(inverse);
  const aligned = axes.some(({ z }) => Math.abs(z) > 0.998);
  let outline = "";
  for (const [index, [, axis, sign]] of faces.entries()) {
    const { button, label, arrow, halfWidth } = controls[index];
    const normal = axes[axis];
    const depth = sign * normal.z;
    const adjacent = aligned && Math.abs(depth) < 0.1;
    button.style.display = depth > 0.001 || adjacent ? "" : "none";
    if (button.style.display === "none") continue;
    button.setAttribute("aria-pressed", String(depth > 0.998));
    const distance = adjacent ? 38 : radius;
    const x = center + sign * normal.x * distance;
    const y = center - sign * normal.y * distance;
    arrow.style.display = adjacent ? "" : "none";
    if (adjacent) {
      place(button, x, y, 10, 10);
      button.style.clipPath = "circle(50%)";
      arrow.style.transform = `rotate(${Math.atan2(sign * normal.x, sign * normal.y)}rad)`;
      label.style.display = "none";
      continue;
    }
    const u = axes[(axis + 1) % 3];
    const v = axes[(axis + 2) % 3];
    const dx = radius * (Math.abs(u.x) + Math.abs(v.x));
    const dy = radius * (Math.abs(u.y) + Math.abs(v.y));
    place(button, x, y, dx, dy);
    const points = corners.map(([a, b]) => [
      radius * (a * u.x + b * v.x),
      -radius * (a * u.y + b * v.y),
    ]);
    button.style.clipPath = `polygon(${points.map(([px, py]) => `${dx + px}px ${dy + py}px`).join(",")})`;
    outline += `M${points.map(([px, py]) => [x + px, y + py]).join("L")}Z`;
    const fits = [u, v].every(
      (edge) => Math.abs(edge.y) * halfWidth + Math.abs(edge.x) * 6 < radius * depth,
    );
    label.style.display = fits ? "" : "none";
  }
  return outline;
}

export function ViewCube({ ref, text, view }: Props) {
  const host = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => {
    const root = host.current!;
    const controls = Array.from(root.querySelectorAll("button"), control);
    const outline = root.querySelector(":scope > svg > path")!;
    let last: Quaternion | undefined;
    return {
      update({ quaternion }) {
        if (last?.equals(quaternion)) return;
        last = quaternion.clone();
        outline.setAttribute("d", draw(controls, quaternion));
        root.style.visibility = "visible";
      },
    };
  }, []);
  return (
    <div
      role="group"
      ref={host}
      aria-label={text("camera")}
      className="pointer-events-none relative size-24 select-none rounded-md has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring"
      style={{ visibility: "hidden" }}
    >
      {faces.map(([name, axis]) => (
        <Button
          type="button"
          key={name}
          size={null}
          variant="ghost"
          className={cn(
            "pointer-events-auto absolute cursor-action rounded-none text-xs text-foreground hover:bg-muted focus-visible:bg-primary focus-visible:text-primary-foreground aria-pressed:bg-accent aria-pressed:text-accent-foreground",
            fills[axis],
          )}
          aria-label={`${text("camera")} · ${text(name)}`}
          title={text(name)}
          onClick={() => view(name)}
        >
          <span>{text(name)}</span>
          <ChevronUp className="size-4" aria-hidden />
        </Button>
      ))}
      <svg
        viewBox="0 0 96 96"
        aria-hidden
        className="pointer-events-none absolute inset-0 size-full fill-none stroke-outline"
      >
        <path strokeLinejoin="round" />
      </svg>
    </div>
  );
}

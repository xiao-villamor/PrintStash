import { Raycaster, Sphere, Vector2, type Mesh, type OrthographicCamera } from "three";
import type { Brush, paintLayer } from "./face-paint";
import type { EditPlate } from "./plate-state";
import type { MeshSource } from "./placement";
import { paintSurface, type PaintHit } from "./paint-surface";

export type Motion = Pick<PointerEvent, "clientX" | "clientY" | "shiftKey">;
export interface Stroke {
  move: (event: Motion) => void;
  finish: () => EditPlate | null;
  cancel: () => void;
}

export interface PaintTarget {
  source: MeshSource;
  mesh: Mesh;
  layer?: ReturnType<typeof paintLayer>;
}

export function plateBrush(canvas: HTMLCanvasElement, camera: OrthographicCamera) {
  const indices = new Map<MeshSource, ReturnType<typeof paintSurface>>();
  const ray = new Raycaster();
  const sphere = new Sphere();
  function nearest(at: Motion, targets: PaintTarget[]) {
    const rect = canvas.getBoundingClientRect();
    ray.setFromCamera(
      new Vector2(
        (2 * (at.clientX - rect.left)) / rect.width - 1,
        1 - (2 * (at.clientY - rect.top)) / rect.height,
      ),
      camera,
    );
    let found: null | {
      target: PaintTarget;
      contact: PaintHit;
    } = null;
    for (const target of targets) {
      const { mesh, source } = target;
      if (
        mesh.geometry.boundingSphere &&
        !ray.ray.intersectsSphere(
          sphere.copy(mesh.geometry.boundingSphere).applyMatrix4(mesh.matrixWorld),
        )
      )
        continue;
      const surface = indices.get(source) ?? paintSurface(mesh.geometry);
      indices.set(source, surface);
      const contact = surface.hit(ray.ray, mesh.matrixWorld);
      if (contact && (!found || contact.distance < found.contact.distance))
        found = { target, contact };
    }
    return found;
  }
  function start(event: Motion, targets: PaintTarget[], brush: Brush): Stroke | null {
    const first = nearest(event, targets);
    if (!first) return null;
    const { target } = first;
    const index = targets.indexOf(target);
    if (!target.layer) return { move() {}, cancel() {}, finish: () => ({ kind: "select", index }) };
    const stroke = target.layer.begin(brush.ink);
    stroke.apply(first.contact.faces(brush.diameter), event.shiftKey);
    let previous = event;
    let committed = false;
    const step = Math.max(
      2,
      (brush.diameter * camera.zoom * canvas.clientHeight) / (camera.top - camera.bottom) / 3,
    );
    function move(next: Motion) {
      const dx = next.clientX - previous.clientX;
      const dy = next.clientY - previous.clientY;
      const count = Math.min(8, Math.max(1, Math.ceil(Math.hypot(dx, dy) / step)));
      for (let i = 1; i <= count; i++) {
        const point = {
          clientX: previous.clientX + (i * dx) / count,
          clientY: previous.clientY + (i * dy) / count,
          shiftKey: next.shiftKey,
        };
        const hit = nearest(point, targets);
        if (hit?.target === target) stroke.apply(hit.contact.faces(brush.diameter), next.shiftKey);
      }
      previous = next;
    }
    return {
      move,
      finish() {
        committed = true;
        return stroke.finish();
      },
      cancel() {
        if (!committed) stroke.cancel();
      },
    };
  }
  function reset(targets: PaintTarget[]) {
    for (const source of indices.keys())
      if (!targets.some((t) => t.source === source)) indices.delete(source);
  }
  return { start, reset };
}

export function brushCursor(canvas: HTMLCanvasElement, camera: OrthographicCamera) {
  const ring = document.createElement("div");
  ring.setAttribute("aria-hidden", "true");
  ring.className =
    "pointer-events-none absolute left-0 top-0 rounded-full border border-background outline outline-foreground";
  ring.hidden = true;
  let diameter = 0;
  let lastSize = 0;
  function refresh() {
    if (!diameter || ring.hidden) return;
    const size = (diameter * camera.zoom * canvas.clientHeight) / (camera.top - camera.bottom);
    if (size === lastSize) return;
    ring.style.width = ring.style.height = `${size}px`;
    lastSize = size;
  }
  function move(event: PointerEvent) {
    if (event.buttons > 1 || event.pointerType === "touch") {
      ring.hidden = true;
      return;
    }
    ring.hidden = false;
    ring.style.transform = `translate(${event.offsetX}px, ${event.offsetY}px) translate(-50%, -50%)`;
    refresh();
  }
  function hide() {
    ring.hidden = true;
  }
  function set(size: number) {
    if (size === diameter) return;
    if (!size) {
      canvas.removeEventListener("pointermove", move);
      canvas.removeEventListener("pointerleave", hide);
      ring.remove();
      hide();
    } else if (!diameter) {
      canvas.parentElement?.append(ring);
      canvas.addEventListener("pointermove", move);
      canvas.addEventListener("pointerleave", hide);
    }
    diameter = size;
    refresh();
  }
  return { set, refresh, dispose: () => set(0) };
}

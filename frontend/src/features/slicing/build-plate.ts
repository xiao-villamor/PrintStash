import * as T from "three";
import { "Shape" as PlateOutline, "ShapeGeometry" as PlateGeometry } from "three";
import { brandMarkFold, brandMarkOutline, brandMarkViewBox } from "@/components/brand-geometry";
import { readColorToken } from "@/lib/theme-tokens";
import type { PrintableBed } from "./placement";

export const plateView = { x: 122, y: -390, z: 340 } as const;
const rim = 6;
const grip = 10;

function plateOutline({ width, depth }: PrintableBed) {
  const x = width / 2 + rim;
  const y = depth / 2 + rim;
  const lip = Math.min(37, x * 0.35);
  const outline = new PlateOutline();
  outline.moveTo(-x + 5, y);
  outline.lineTo(x - 5, y);
  outline.lineTo(x, y - 5);
  outline.lineTo(x, -y + 5);
  outline.lineTo(x - 5, -y);
  outline.lineTo(lip + 8, -y);
  outline.bezierCurveTo(lip + 2, -y, lip + 4, -y - grip, lip - 3, -y - grip);
  outline.lineTo(-lip + 3, -y - grip);
  outline.bezierCurveTo(-lip - 4, -y - grip, -lip - 2, -y, -lip - 8, -y);
  outline.lineTo(-x + 5, -y);
  outline.lineTo(-x, -y + 5);
  outline.lineTo(-x, y - 5);
  outline.closePath();
  return outline;
}

export function printSurface(bed: PrintableBed) {
  const outline = plateOutline(bed);
  const geometry = new PlateGeometry(outline);
  const uv = geometry.attributes.uv;
  for (let i = 0; i < uv.count; i++) {
    uv.setXY(
      i,
      0.5 + uv.getX(i) / (bed.width + 2 * rim),
      (uv.getY(i) + bed.depth / 2 + rim + grip) / (bed.depth + 2 * rim + grip),
    );
  }
  return geometry;
}

function ruling(ctx: CanvasRenderingContext2D, width: number, depth: number) {
  const interval = Math.max(10, Math.ceil(Math.max(width, depth) / 1000) * 10);
  function ruler(length: number, reach: number, horizontal: boolean) {
    for (let n = 0; n < length; n += interval) {
      const major = n % (interval * 5) === 0;
      const x = horizontal ? n : 0;
      const y = horizontal ? depth : depth - n;
      ctx.globalAlpha = major ? 0.38 : 0.17;
      ctx.lineWidth = major ? 0.32 : 0.22;
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.lineTo(horizontal ? x : reach, horizontal ? 0 : y);
      ctx.stroke();
      ctx.globalAlpha = 0.8;
      if (major && n && n < length - 3) {
        ctx.fillText(String(n), horizontal ? n : -3.1, horizontal ? depth + 3.2 : y);
      }
    }
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font =
    "500 2.8px " + getComputedStyle(document.documentElement).getPropertyValue("--font-mono");
  ruler(width, depth, true);
  ruler(depth, width, false);
  ctx.lineWidth = 0.45;
  ctx.globalAlpha = 0.75;
  ctx.strokeRect(0, 0, width, depth);
  ctx.globalAlpha = 1;
}

function markings(ctx: CanvasRenderingContext2D, bed: PrintableBed) {
  const { width, depth } = bed;
  const x = width / 2;
  const y = depth + rim + grip / 2 - 0.4;
  const size = Math.min(6.6, width / 24);
  ctx.save();
  ctx.translate(x - 2.95 * size, y - size / 2);
  ctx.scale(size / brandMarkViewBox, size / brandMarkViewBox);
  ctx.fill(new Path2D(brandMarkOutline));
  ctx.globalAlpha = 0.6;
  ctx.fill(new Path2D(brandMarkFold));
  ctx.restore();
  ctx.textAlign = "left";
  ctx.font =
    "600 " +
    size * 0.76 +
    "px " +
    getComputedStyle(document.documentElement).getPropertyValue("--font-sans");
  ctx.fillText("PrintStash", x - size * 1.75, y + 0.2);
}

function keepOut(ctx: CanvasRenderingContext2D, bed: PrintableBed) {
  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, bed.width, bed.depth);
  ctx.clip();
  ctx.strokeStyle = ctx.fillStyle = readColorToken("--scene-build-x");
  for (const zone of bed.exclusions ?? []) {
    const x = zone.left + bed.width / 2;
    const y = bed.depth / 2 - zone.back;
    const w = zone.right - zone.left;
    const h = zone.back - zone.front;
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.clip();
    ctx.globalAlpha = 0.32;
    ctx.fillRect(x, y, w, h);
    ctx.globalAlpha = 1;
    ctx.lineWidth = 0.6;
    ctx.beginPath();
    for (let d = 0; d < w + h; d += 3) {
      ctx.moveTo(x + d, y);
      ctx.lineTo(x + d - h, y + h);
    }
    ctx.stroke();
    ctx.restore();
  }
  ctx.restore();
}

function plateTexture(bed: PrintableBed, grid: boolean) {
  const canvas = document.createElement("canvas");
  const width = bed.width + 2 * rim;
  const depth = bed.depth + 2 * rim + grip;
  const density = Math.min(8, 1536 / Math.max(width, depth));
  canvas.width = Math.ceil(width * density);
  canvas.height = Math.ceil(depth * density);
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("slicing_graphics");
  ctx.scale(canvas.width / width, canvas.height / depth);
  ctx.fillStyle = readColorToken("--scene-build-plate");
  ctx.fillRect(0, 0, width, depth);
  ctx.translate(rim, rim);
  ctx.strokeStyle = ctx.fillStyle = readColorToken("--scene-build-ink");
  if (grid) ruling(ctx, bed.width, bed.depth);
  markings(ctx, bed);
  keepOut(ctx, bed);
  const texture = new T.CanvasTexture(canvas);
  texture.colorSpace = T.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

function bedAxes(bed: PrintableBed) {
  const start = new T.Vector3(-bed.width / 2, -bed.depth / 2, 0.5);
  const axes = [new T.Vector3(1, 0, 0), new T.Vector3(0, 1, 0), new T.Vector3(0, 0, 1)];
  const colors = [
    readColorToken("--scene-build-x"),
    readColorToken("--scene-build-y"),
    readColorToken("--scene-build-z"),
  ];
  const length = Math.min(24, Math.min(bed.width, bed.depth) / 7);
  return axes.map((dir, index) => {
    const color = colors[index];
    const axis = new T.ArrowHelper(dir, start, length, color, 3.4, 1.8);
    const bar = new T.Mesh(
      new T.CylinderGeometry(0.32, 0.32, length - 2.5, 10),
      new T.MeshBasicMaterial({ color }),
    );
    bar.quaternion.copy(axis.quaternion);
    bar.position.copy(start).addScaledVector(dir, (length - 2.5) / 2);
    return { axis, bar };
  });
}

export function buildPlate(scene: T.Group, bed: PrintableBed, grid = true) {
  const map = plateTexture(bed, grid);
  const surface = new T.Mesh(printSurface(bed), new T.MeshBasicMaterial({ map }));
  surface.position.z = -0.07;
  const base = new T.Mesh(
    new T.ExtrudeGeometry(plateOutline(bed), {
      depth: 2,
      bevelSize: 0.45,
      bevelThickness: 0.36,
      bevelSegments: 2,
    }),
    new T.MeshStandardMaterial({ color: readColorToken("--scene-build-edge") }),
  );
  base.position.z = -2.54;
  const axes = bedAxes(bed);
  scene.add(base, surface);
  for (const { axis, bar } of axes) scene.add(axis, bar);
  return () => {
    scene.remove(base, surface);
    for (const { axis, bar } of axes) {
      scene.remove(axis, bar);
      axis.dispose();
      bar.geometry.dispose();
      bar.material.dispose();
    }
    map.dispose();
    base.geometry.dispose();
    base.material.dispose();
    surface.geometry.dispose();
    surface.material.dispose();
  };
}

import { DoubleSide, Matrix4, Ray, Sphere, Vector3, type BufferGeometry } from "three";
import { MeshBVH } from "three-mesh-bvh";

const maxSamples = 16384;

export interface PaintHit {
  distance: number;
  faces: (diameter: number) => Set<number> | null;
}

export function paintSurface(geometry: BufferGeometry) {
  const index = new MeshBVH(geometry, { indirect: true });
  function hit(ray: Ray, world: Matrix4): PaintHit | null {
    const scale = world.getMaxScaleOnAxis();
    const local = ray.clone().applyMatrix4(new Matrix4().copy(world).invert());
    const contact = index.raycastFirst(local, DoubleSide);
    if (!contact?.face || contact.faceIndex == null) return null;
    const { point, distance: offset } = contact;
    const normal = contact.face.normal;
    const triangle = contact.faceIndex;
    function faces(diameter: number) {
      const ids = new Set([triangle]);
      if (!diameter) return ids;
      const radius = diameter / (2 * scale);
      const brush = new Sphere(point, radius);
      const closest = new Vector3();
      const direction = new Vector3();
      const probe = new Ray(new Vector3(), local.direction);
      const distance = offset + radius;
      let visited = 0;
      // oxlint-disable-next-line anti-slop/no-shape-in-symbol-names -- Published three-mesh-bvh spatial query for brush intersections.
      const exceeded = index.shapecast({
        intersectsBounds: (bounds) => brush.intersectsBox(bounds),
        intersectsTriangle: (facet, id) => {
          if (++visited > maxSamples) return true;
          if (id === triangle || facet.getNormal(direction).dot(normal) < 0.15) return false;
          facet.closestPointToPoint(brush.center, closest);
          if (!brush.containsPoint(closest)) return false;
          probe.origin.copy(closest).addScaledVector(probe.direction, -distance);
          if (!index.raycastFirst(probe, DoubleSide, 0, distance - 1e-5)) ids.add(id);
          return false;
        },
      });
      return exceeded ? null : ids;
    }
    return { distance: contact.distance * scale, faces };
  }
  return { hit };
}

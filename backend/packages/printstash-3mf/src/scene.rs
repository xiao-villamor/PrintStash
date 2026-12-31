//! Resource graph, placements and expansion, mirroring the reference reader
//! loop and `expand_scene`.
//!
//! A resource is identified by (canonical part, object id). Shared subgraphs
//! are read once; every placement of them is kept. The result is a [`Scene`]:
//! immutable, validated, and shareable between threads.

use std::collections::{HashMap, HashSet};
use std::io::{Read, Seek};
use std::mem::size_of;
use std::rc::Rc;

use crate::contract::{
    Budget, MAX_ANALYSIS_VERTICES, MAX_BUILD_ITEMS, MAX_PENDING_REFERENCES, MAX_SCENE_DEPTH,
    MAX_SCENE_INSTANCES, MAX_SCENE_RESOURCES, SINGULAR_RATIO,
};
use crate::control::{Charge, Control};
use crate::error::{Reason, Result};
use crate::package::{Package, has_parent_segment};
use crate::xml::{self, Indexed, IndexedObject, Mesh, ObjectKind, RawReference, Wanted};

/// A 3×4 affine map in millimetres: rows of `[r0, r1, r2, t]`.
pub type Affine = [[f64; 4]; 3];

pub const IDENTITY: Affine = [
    [1.0, 0.0, 0.0, 0.0],
    [0.0, 1.0, 0.0, 0.0],
    [0.0, 0.0, 1.0, 0.0],
];

/// `parent @ child` for affine maps with an implicit `[0, 0, 0, 1]` row.
pub fn compose(parent: &Affine, child: &Affine) -> Affine {
    let mut out = [[0.0; 4]; 3];
    for (row, parent_row) in out.iter_mut().zip(parent) {
        for (column, value) in row.iter_mut().enumerate() {
            let mut sum = parent_row[0] * child[0][column]
                + parent_row[1] * child[1][column]
                + parent_row[2] * child[2][column];
            if column == 3 {
                sum += parent_row[3];
            }
            *value = sum;
        }
    }
    out
}

/// The 12 transform values as the reference orients them, translation scaled
/// by the unit of the part that declares the transform.
pub fn parse_transform(raw: Option<&str>, unit: f64) -> Result<Affine> {
    let Some(raw) = raw else {
        return Ok(IDENTITY);
    };
    let values = raw
        .split_whitespace()
        .map(|value| value.parse::<f64>().map_err(|_| Reason::Invalid3mf.into()))
        .collect::<Result<Vec<f64>>>()?;
    if values.len() != 12 {
        return Err(Reason::InvalidTransform.into());
    }
    let mut transform = [[0.0; 4]; 3];
    for (row, values_row) in transform.iter_mut().enumerate() {
        for (column, value) in values_row.iter_mut().enumerate() {
            *value = values[column * 3 + row];
        }
        values_row[3] *= unit;
    }
    Ok(transform)
}

pub fn linear(transform: &Affine) -> [[f64; 3]; 3] {
    [0, 1, 2].map(|row| [0, 1, 2].map(|column| transform[row][column]))
}

/// Whether a validated linear map reverses orientation, without letting a
/// large finite scale overflow the determinant.
pub fn reverses_orientation(m: &[[f64; 3]; 3]) -> bool {
    let scale = m
        .iter()
        .flatten()
        .fold(0.0_f64, |acc, value| acc.max(value.abs()));
    determinant(&m.map(|row| row.map(|value| value / scale))) < 0.0
}

pub fn determinant(m: &[[f64; 3]; 3]) -> f64 {
    m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
}

/// Singular values of a finite 3×3 matrix by one-sided Jacobi rotations,
/// with the scale factor that was divided out to keep squares finite.
pub fn singular_values(m: &[[f64; 3]; 3]) -> ([f64; 3], f64) {
    let scale = m
        .iter()
        .flatten()
        .fold(0.0_f64, |acc, value| acc.max(value.abs()));
    if scale == 0.0 {
        return ([0.0; 3], 0.0);
    }
    let mut columns = [0, 1, 2].map(|column| [0, 1, 2].map(|row| m[row][column] / scale));
    let dot = |a: &[f64; 3], b: &[f64; 3]| a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    for _ in 0..64 {
        let mut rotated = false;
        for (p, q) in [(0, 1), (0, 2), (1, 2)] {
            let alpha = dot(&columns[p], &columns[p]);
            let beta = dot(&columns[q], &columns[q]);
            let gamma = dot(&columns[p], &columns[q]);
            if gamma == 0.0 || gamma.abs() <= f64::EPSILON * (alpha * beta).sqrt() {
                continue;
            }
            rotated = true;
            let zeta = (beta - alpha) / (2.0 * gamma);
            let tangent = if zeta.abs() > 1e150 {
                0.5 / zeta
            } else {
                zeta.signum() / (zeta.abs() + (1.0 + zeta * zeta).sqrt())
            };
            let cosine = 1.0 / (1.0 + tangent * tangent).sqrt();
            let sine = cosine * tangent;
            let (left, right) = (columns[p], columns[q]);
            for axis in 0..3 {
                columns[p][axis] = cosine * left[axis] - sine * right[axis];
                columns[q][axis] = sine * left[axis] + cosine * right[axis];
            }
        }
        if !rotated {
            break;
        }
    }
    let mut values = columns.map(|column| dot(&column, &column).sqrt());
    values.sort_by(|a, b| b.total_cmp(a));
    (values, scale)
}

/// `validate_transform`: finite, and not flattened relative to its own scale.
pub fn validate_transform(transform: &Affine) -> Result<()> {
    if !transform.iter().flatten().all(|value| value.is_finite()) {
        return Err(Reason::InvalidTransform.into());
    }
    let (singular, _) = singular_values(&linear(transform));
    if singular[0] == 0.0 || singular[2] <= singular[0] * SINGULAR_RATIO {
        return Err(Reason::DegenerateTransform.into());
    }
    Ok(())
}

/// A resource's identity: its canonical part and its object id there.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct ResourceKey {
    pub part: usize,
    pub id: u32,
}

#[derive(Debug, Clone, PartialEq)]
struct Placement {
    target: ResourceKey,
    transform: Affine,
}

/// The Core `type` of a mesh object. `other` objects are refused by the
/// reader, so a scene never holds one.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ObjectType {
    Model,
    SolidSupport,
    Support,
    Surface,
}

impl ObjectType {
    /// The attribute value Core spells for this type.
    pub fn code(self) -> &'static str {
        match self {
            Self::Model => "model",
            Self::SolidSupport => "solidsupport",
            Self::Support => "support",
            Self::Surface => "surface",
        }
    }

    fn of(kind: ObjectKind) -> Result<Self> {
        match kind {
            ObjectKind::Model => Ok(Self::Model),
            ObjectKind::SolidSupport => Ok(Self::SolidSupport),
            ObjectKind::Support => Ok(Self::Support),
            ObjectKind::Surface => Ok(Self::Surface),
            ObjectKind::Other => Err(Reason::Invalid3mf.into()),
        }
    }
}

/// One unique mesh, in millimetres: finite positions and triangles whose
/// indices are all in range. A scene only ever holds validated resources.
#[derive(Debug, Clone, PartialEq)]
pub struct Resource {
    key: ResourceKey,
    object_type: ObjectType,
    vertices: Vec<[f64; 3]>,
    triangles: Vec<[u32; 3]>,
}

impl Resource {
    pub fn key(&self) -> ResourceKey {
        self.key
    }

    /// The type the source declared for the mesh object.
    pub fn object_type(&self) -> ObjectType {
        self.object_type
    }

    pub fn vertices(&self) -> &[[f64; 3]] {
        &self.vertices
    }

    pub fn triangles(&self) -> &[[u32; 3]] {
        &self.triangles
    }

    fn bytes(&self) -> usize {
        self.vertices.len() * size_of::<[f64; 3]>() + self.triangles.len() * size_of::<[u32; 3]>()
    }
}

/// A read scene: unique resources and every placement of them.
///
/// Resources are ordered as the reference walks them (by `part#id` text) and
/// each is placed at least once. Instances keep build and component order;
/// their transforms are validated, composed, and in millimetres. Nothing in
/// a scene changes after it is read, so it is `Send + Sync` and its arrays can
/// be lent out without copying.
#[derive(Debug, Clone, PartialEq)]
pub struct Scene {
    parts: Vec<String>,
    resources: Vec<Resource>,
    instance_resources: Vec<u32>,
    transforms: Vec<Affine>,
}

impl Scene {
    /// Canonical names of the parts a resource key's `part` indexes.
    pub fn parts(&self) -> &[String] {
        &self.parts
    }

    pub fn part_name(&self, key: ResourceKey) -> &str {
        &self.parts[key.part]
    }

    pub fn resources(&self) -> &[Resource] {
        &self.resources
    }

    /// The resource index each instance places, in placement order.
    pub fn instance_resources(&self) -> &[u32] {
        &self.instance_resources
    }

    /// Each instance's composed transform, parallel to [`Self::instance_resources`].
    pub fn transforms(&self) -> &[Affine] {
        &self.transforms
    }

    /// `(resource, transform)` for every instance.
    pub fn instances(&self) -> impl ExactSizeIterator<Item = (&Resource, &Affine)> {
        self.instance_resources
            .iter()
            .zip(&self.transforms)
            .map(|(&resource, transform)| (&self.resources[resource as usize], transform))
    }

    /// Triangles once every placement is expanded.
    pub fn triangle_count(&self) -> u64 {
        self.instances()
            .map(|(resource, _)| resource.triangles.len() as u64)
            .sum()
    }

    /// Bytes of the arrays this scene owns, which any operation over it holds.
    pub fn footprint_bytes(&self) -> usize {
        self.resources.iter().map(Resource::bytes).sum::<usize>()
            + self.instance_resources.len() * size_of::<u32>()
            + self.transforms.len() * size_of::<Affine>()
    }
}

/// Per-phase timings the caller attributes; kept out of the result itself.
#[derive(Debug, Default, Clone, Copy)]
pub struct SceneTimings {
    pub index_ms: f64,
    pub load_ms: f64,
    pub expand_ms: f64,
}

enum Node {
    Mesh {
        object_type: ObjectType,
        vertices: usize,
        triangles: usize,
    },
    Assembly(Vec<Placement>),
}

#[derive(Default)]
struct Parts<'c> {
    names: Vec<String>,
    by_name: HashMap<String, usize>,
    indexes: Vec<Option<Indexed<'c>>>,
    indexed_objects: usize,
}

impl<'c> Parts<'c> {
    fn intern(&mut self, name: &str) -> usize {
        if let Some(&index) = self.by_name.get(name) {
            return index;
        }
        self.names.push(name.to_owned());
        self.indexes.push(None);
        self.by_name.insert(name.to_owned(), self.names.len() - 1);
        self.names.len() - 1
    }

    fn index<R: Read + Seek>(
        &mut self,
        package: &mut Package<'c, R>,
        part: usize,
        control: &'c Control,
    ) -> Result<&Indexed<'c>> {
        if self.indexes[part].is_none() {
            let total = &mut self.indexed_objects;
            let indexed = package.stream_part(&self.names[part], |input| {
                xml::index_part(input, total, control)
            })?;
            self.indexes[part] = Some(indexed);
        }
        Ok(self.indexes[part].as_ref().expect("indexed above"))
    }
}

fn instance<R: Read + Seek>(
    reference: &RawReference,
    document: usize,
    unit: f64,
    parts: &mut Parts<'_>,
    package: &Package<'_, R>,
) -> Result<Placement> {
    let mut target = document;
    if let Some(path) = reference.path.as_deref() {
        let path = path.trim_start_matches('/');
        if has_parent_segment(path)
            || path.contains('\\')
            || !path.to_ascii_lowercase().ends_with(".model")
        {
            return Err(Reason::InvalidResourcePath.into());
        }
        let canonical = package.part_name(path).ok_or(Reason::InvalidResourcePath)?;
        target = parts.intern(canonical);
    }
    let transform = parse_transform(reference.transform.as_deref(), unit)?;
    let id = xml::object_id(reference.objectid.as_deref())?;
    Ok(Placement {
        target: ResourceKey { part: target, id },
        transform,
    })
}

/// Read the reached graph, load its meshes, and expand every placement.
pub fn read_scene<'c, R: Read + Seek>(
    package: &mut Package<'c, R>,
    budget: Budget,
    control: &'c Control,
    timings: &mut SceneTimings,
) -> Result<Scene> {
    let started = std::time::Instant::now();
    let mut parts = Parts::default();
    let main = parts.intern(package.root());
    let (main_unit, items) = {
        let index = &parts.index(package, main, control)?.index;
        (index.unit, index.build.clone())
    };
    if items.len() > MAX_BUILD_ITEMS {
        return Err(Reason::SceneResourceLimit.into());
    }
    let build = items
        .iter()
        .map(|item| instance(item, main, main_unit, &mut parts, package))
        .collect::<Result<Vec<_>>>()?;

    let mut pending: Vec<ResourceKey> = build.iter().rev().map(|p| p.target).collect();
    let mut admitted: HashMap<ResourceKey, Node> = HashMap::new();
    let mut order: Vec<ResourceKey> = Vec::new();
    let (mut total_faces, mut total_vertices) = (0usize, 0usize);
    while let Some(key) = pending.pop() {
        control.tick()?;
        if admitted.contains_key(&key) {
            continue;
        }
        let index = &parts.index(package, key.part, control)?.index;
        let unit = index.unit;
        let object = index.objects.get(&key.id).ok_or(Reason::MissingResource)?;
        let object_type = ObjectType::of(object.kind())?;
        let node = match object {
            IndexedObject::Mesh {
                vertices,
                triangles,
                ..
            } => {
                total_vertices += vertices;
                total_faces += triangles;
                if total_faces > budget.max_faces() || total_vertices > MAX_ANALYSIS_VERTICES {
                    return Err(Reason::ResourceLimit.into());
                }
                Node::Mesh {
                    object_type,
                    vertices: *vertices,
                    triangles: *triangles,
                }
            }
            IndexedObject::Components { references, .. } => {
                if references.len() + pending.len() > MAX_PENDING_REFERENCES {
                    return Err(Reason::SceneResourceLimit.into());
                }
                let references = references.clone();
                let children = references
                    .iter()
                    .map(|reference| instance(reference, key.part, unit, &mut parts, package))
                    .collect::<Result<Vec<_>>>()?;
                pending.extend(children.iter().rev().map(|child| child.target));
                Node::Assembly(children)
            }
        };
        admitted.insert(key, node);
        order.push(key);
    }
    timings.index_ms = started.elapsed().as_secs_f64() * 1000.0;

    // Second pass, grouped by part: convert only reached meshes, after
    // charging their arrays at the counts the budget admitted.
    let started = std::time::Instant::now();
    let mut wanted: Vec<HashMap<u32, Wanted>> = vec![HashMap::new(); parts.names.len()];
    let mut part_order: Vec<usize> = Vec::new();
    for key in &order {
        if let Some(Node::Mesh {
            vertices,
            triangles,
            ..
        }) = admitted.get(key)
        {
            if wanted[key.part].is_empty() {
                part_order.push(key.part);
            }
            wanted[key.part].insert(
                key.id,
                Wanted {
                    vertices: *vertices,
                    triangles: *triangles,
                },
            );
        }
    }
    let mut meshes: HashMap<ResourceKey, Mesh> = HashMap::new();
    let mut held: Vec<Charge<'c>> = Vec::with_capacity(part_order.len());
    for part in part_order {
        let bytes = wanted[part].values().try_fold(0usize, |sum, mesh| {
            Ok::<_, crate::error::ReadError>(sum.saturating_add(mesh.bytes()?))
        })?;
        held.push(control.charge(bytes)?);
        let unit = parts.indexes[part]
            .as_ref()
            .expect("reached part")
            .index
            .unit;
        let loaded = package.stream_part(&parts.names[part], |input| {
            xml::load_meshes(input, unit, &wanted[part], control)
        })?;
        meshes.extend(
            loaded
                .into_iter()
                .map(|(id, mesh)| (ResourceKey { part, id }, mesh)),
        );
    }
    timings.load_ms = started.elapsed().as_secs_f64() * 1000.0;

    let started = std::time::Instant::now();
    let placements = expand(&order, &admitted, &meshes, &build, budget, control)?;
    timings.expand_ms = started.elapsed().as_secs_f64() * 1000.0;
    let scene = assemble(parts.names, &admitted, meshes, placements);
    drop(held);
    Ok(scene)
}

/// The scene from expanded placements: placed resources only, in reference
/// order, with instances pointing at them by index.
fn assemble(
    parts: Vec<String>,
    admitted: &HashMap<ResourceKey, Node>,
    mut meshes: HashMap<ResourceKey, Mesh>,
    placements: Vec<Placement>,
) -> Scene {
    let placed: HashSet<ResourceKey> = placements.iter().map(|p| p.target).collect();
    let mut keys: Vec<ResourceKey> = placed.into_iter().collect();
    // The reference walks resources in sorted "part#id" text order.
    keys.sort_by_cached_key(|key| format!("{}#{}", parts[key.part], key.id));
    let position: HashMap<ResourceKey, u32> = keys
        .iter()
        .enumerate()
        .map(|(at, key)| (*key, at as u32))
        .collect();
    let resources = keys
        .iter()
        .map(|key| {
            let mesh = meshes.remove(key).expect("expanded meshes were loaded");
            let Some(Node::Mesh { object_type, .. }) = admitted.get(key) else {
                unreachable!("only meshes are placed");
            };
            Resource {
                key: *key,
                object_type: *object_type,
                vertices: mesh.vertices,
                triangles: mesh.triangles,
            }
        })
        .collect();
    let (instance_resources, transforms) = placements
        .into_iter()
        .map(|placement| (position[&placement.target], placement.transform))
        .unzip();
    Scene {
        parts,
        resources,
        instance_resources,
        transforms,
    }
}

/// `expand_scene`, with the same traversal, ordering and limits.
fn expand(
    order: &[ResourceKey],
    admitted: &HashMap<ResourceKey, Node>,
    meshes: &HashMap<ResourceKey, Mesh>,
    build: &[Placement],
    budget: Budget,
    control: &Control,
) -> Result<Vec<Placement>> {
    let limit = MAX_SCENE_INSTANCES * 2;
    if order.len() > MAX_SCENE_RESOURCES || build.len() > MAX_SCENE_INSTANCES {
        return Err(Reason::SceneResourceLimit.into());
    }
    type Frame = (Placement, Affine, Rc<Vec<ResourceKey>>);
    let root = Rc::new(Vec::new());
    let mut stack: Vec<Frame> = build
        .iter()
        .rev()
        .map(|placement| (placement.clone(), IDENTITY, Rc::clone(&root)))
        .collect();
    let mut output: Vec<Placement> = Vec::new();
    let mut validated: HashSet<ResourceKey> = HashSet::new();
    let (mut visited, mut faces, mut vertices) = (0usize, 0usize, 0usize);
    while let Some((placement, parent, ancestors)) = stack.pop() {
        control.tick()?;
        visited += 1;
        if visited > limit || stack.len() > limit {
            return Err(Reason::SceneResourceLimit.into());
        }
        if ancestors.contains(&placement.target) {
            return Err(Reason::CyclicResource.into());
        }
        if ancestors.len() >= MAX_SCENE_DEPTH {
            return Err(Reason::SceneDepthLimit.into());
        }
        let node = admitted
            .get(&placement.target)
            .ok_or(Reason::MissingResource)?;
        validate_transform(&placement.transform)?;
        let transform = compose(&parent, &placement.transform);
        validate_transform(&transform)?;
        match node {
            Node::Mesh {
                vertices: count,
                triangles,
                ..
            } => {
                faces += triangles;
                vertices += count;
                if output.len() >= MAX_SCENE_INSTANCES
                    || faces > budget.max_faces()
                    || vertices > MAX_ANALYSIS_VERTICES
                {
                    return Err(Reason::SceneResourceLimit.into());
                }
                if validated.insert(placement.target) {
                    meshes
                        .get(&placement.target)
                        .ok_or(Reason::MissingResource)?
                        .validate()?;
                }
                output.push(Placement {
                    target: placement.target,
                    transform,
                });
            }
            Node::Assembly(children) => {
                if children.len() + stack.len() > limit {
                    return Err(Reason::SceneResourceLimit.into());
                }
                let mut chain = (*ancestors).clone();
                chain.push(placement.target);
                let chain = Rc::new(chain);
                stack.extend(
                    children
                        .iter()
                        .rev()
                        .map(|child| (child.clone(), transform, Rc::clone(&chain))),
                );
            }
        }
    }
    if output.is_empty() {
        return Err(Reason::EmptyScene.into());
    }
    Ok(output)
}

/// A scene of one mesh placed once without a transform, for sources that
/// carry a single unitless surface (STL). The caller has validated the mesh.
pub(crate) fn single_mesh(
    object_type: ObjectType,
    vertices: Vec<[f64; 3]>,
    triangles: Vec<[u32; 3]>,
) -> Scene {
    Scene {
        parts: vec![crate::contract::CONVENTIONAL_ROOT.into()],
        resources: vec![Resource {
            key: ResourceKey { part: 0, id: 1 },
            object_type,
            vertices,
            triangles,
        }],
        instance_resources: vec![0],
        transforms: vec![IDENTITY],
    }
}

/// Positions and triangles of one surface.
#[cfg(test)]
pub(crate) type Surface = (Vec<[f64; 3]>, Vec<[u32; 3]>);

/// A scene built directly from validated parts, for tests of the measures.
#[cfg(test)]
pub(crate) fn scene_for_tests(resources: Vec<Surface>, instances: Vec<(u32, Affine)>) -> Scene {
    let resources = resources
        .into_iter()
        .enumerate()
        .map(|(id, (vertices, triangles))| Resource {
            key: ResourceKey {
                part: 0,
                id: id as u32 + 1,
            },
            object_type: ObjectType::Model,
            vertices,
            triangles,
        })
        .collect();
    let (instance_resources, transforms) = instances.into_iter().unzip();
    Scene {
        parts: vec!["3D/3dmodel.model".into()],
        resources,
        instance_resources,
        transforms,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn orients_transform_values_column_major_with_scaled_translation() {
        let transform = parse_transform(Some("1 2 3 4 5 6 7 8 9 10 11 12"), 25.4).unwrap();
        assert_eq!(transform[0], [1.0, 4.0, 7.0, 10.0 * 25.4]);
        assert_eq!(transform[2], [3.0, 6.0, 9.0, 12.0 * 25.4]);
    }

    #[test]
    fn refuses_a_transform_with_the_wrong_arity() {
        assert_eq!(
            parse_transform(Some("1 0 0"), 1.0),
            Err(Reason::InvalidTransform.into())
        );
        assert_eq!(
            parse_transform(Some("1 0 x 0 1 0 0 0 1 0 0 0"), 1.0),
            Err(Reason::Invalid3mf.into())
        );
    }

    #[test]
    fn composes_parent_after_child() {
        let parent = parse_transform(Some("2 0 0 0 2 0 0 0 2 1 0 0"), 1.0).unwrap();
        let child = parse_transform(Some("1 0 0 0 1 0 0 0 1 0 3 0"), 1.0).unwrap();
        let composed = compose(&parent, &child);
        assert_eq!(
            [composed[0][3], composed[1][3], composed[2][3]],
            [1.0, 6.0, 0.0]
        );
    }

    #[test]
    fn admits_small_unit_conversion_but_refuses_flattening() {
        let micron = parse_transform(Some("0.001 0 0 0 0.001 0 0 0 0.001 0 0 0"), 1.0).unwrap();
        assert!(validate_transform(&micron).is_ok());
        let flat = parse_transform(Some("1 0 0 0 0 0 0 0 1 0 0 0"), 1.0).unwrap();
        assert_eq!(
            validate_transform(&flat),
            Err(Reason::DegenerateTransform.into())
        );
        let nearly = parse_transform(Some("1 0 0 0 1e-13 0 0 0 1 0 0 0"), 1.0).unwrap();
        assert_eq!(
            validate_transform(&nearly),
            Err(Reason::DegenerateTransform.into())
        );
    }

    #[test]
    fn refuses_a_nonfinite_transform() {
        let nan = parse_transform(Some("nan 0 0 0 1 0 0 0 1 0 0 0"), 1.0).unwrap();
        assert_eq!(
            validate_transform(&nan),
            Err(Reason::InvalidTransform.into())
        );
    }

    #[test]
    fn singular_values_handle_shear_and_reflection() {
        let (values, scale) =
            singular_values(&[[-2.0, 0.0, 0.0], [0.0, 3.0, 0.0], [0.0, 0.0, 0.5]]);
        let unscaled = values.map(|value| value * scale);
        assert!((unscaled[0] - 3.0).abs() < 1e-12 && (unscaled[2] - 0.5).abs() < 1e-12);
        let shear = [[1.0, 1.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]];
        let (values, scale) = singular_values(&shear);
        let product: f64 = values.iter().map(|value| value * scale).product();
        assert!((product - determinant(&shear).abs()).abs() < 1e-12);
    }
}

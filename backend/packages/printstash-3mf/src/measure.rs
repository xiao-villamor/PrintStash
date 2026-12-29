//! Physical measures over unique meshes and their placements, as
//! `scene_measurements.measure_scene` defines them, plus the bounded global
//! topology step the thumbnail engine runs when a resource is open.
//!
//! Extremes come from referenced vertices under each placement, never from
//! transformed local boxes, which overestimate a rotated piece. Volume is a
//! per-resource signed surface integral, each connected component about its
//! own origin, scaled by each placement's determinant. When some resource is
//! open, only welding the placed scene can decide closure: that step either
//! runs under its own face budget or is reported as required, never guessed.

use crate::contract::MAX_ANALYSIS_FACES;
use crate::control::Control;
use crate::control::Interruption;
use crate::error::{ReadError, Reason, Result};
use crate::scene::{Scene, determinant, linear, singular_values};
use crate::topology::{
    Closure, Compensated, Edges, ORPHAN, OutOfRange, Referenced, signed_integral, weld,
};

/// Why closed-surface evidence cannot give a volume.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VolumeCause {
    /// Open even after the global weld.
    NotWatertight,
    InconsistentWinding,
    NonPositiveIntegral,
    NonfiniteIntegral,
}

impl VolumeCause {
    pub fn code(self) -> &'static str {
        match self {
            Self::NotWatertight => "not_watertight",
            Self::InconsistentWinding => "inconsistent_winding",
            Self::NonPositiveIntegral => "non_positive_integral",
            Self::NonfiniteIntegral => "nonfinite_integral",
        }
    }
}

/// Why the global topology step was requested but did not run to an answer.
/// Dimensions and count are unaffected.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NotEvaluated {
    /// The placed scene has more triangles than the step's face budget.
    FaceBudget,
    /// Its buffers would pass the operation's memory ceiling.
    MemoryLimit,
    /// A placed coordinate cannot be welded (non-finite, or its 1e-8 mm key
    /// overflows i64).
    NumericRange,
}

impl NotEvaluated {
    pub fn code(self) -> &'static str {
        match self {
            Self::FaceBudget => "face_budget",
            Self::MemoryLimit => "memory_limit",
            Self::NumericRange => "numeric_range",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Volume {
    Measured(f64),
    Unavailable(VolumeCause),
    /// Some resource is open and the global step was not requested.
    TopologyRequired,
    /// Some resource is open and the global step could not answer.
    TopologyNotEvaluated(NotEvaluated),
}

/// The global topology step's own face budget, the engine's
/// `load_face_budget`. Validated like every other budget.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TopologyBudget {
    max_faces: usize,
}

impl TopologyBudget {
    pub fn new(max_faces: usize) -> Result<Self> {
        if !(1..=MAX_ANALYSIS_FACES).contains(&max_faces) {
            return Err(Reason::InvalidSceneBudget.into());
        }
        Ok(Self { max_faces })
    }

    pub fn max_faces(self) -> usize {
        self.max_faces
    }
}

/// How far volume evidence goes when a resource is open.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Topology {
    /// `measure_scene` alone: an open resource yields
    /// [`Volume::TopologyRequired`].
    PerResource,
    /// Then weld the placed scene, as the engine does within its budget.
    Global(TopologyBudget),
}

#[derive(Debug, Clone, PartialEq)]
pub struct Measurement {
    pub bounds_min: [f64; 3],
    pub bounds_max: [f64; 3],
    pub triangle_count: u64,
    pub instances: usize,
    pub resources: usize,
    pub unique_vertices: usize,
    pub unique_faces: usize,
    pub volume: Volume,
    /// Welded vertices, when the global topology step built its weld.
    pub welded_vertices: Option<usize>,
}

impl Measurement {
    pub fn dimensions(&self) -> [f64; 3] {
        [0, 1, 2].map(|axis| self.bounds_max[axis] - self.bounds_min[axis])
    }
}

/// `x * 2**exponent` without overflowing an intermediate power.
fn ldexp(mut value: f64, mut exponent: i32) -> f64 {
    while exponent > 1000 {
        value *= 2f64.powi(1000);
        exponent -= 1000;
    }
    while exponent < -1000 {
        value *= 2f64.powi(-1000);
        exponent += 1000;
    }
    value * 2f64.powi(exponent)
}

/// The exponent `e` with `value = m * 2**e`, `0.5 <= m < 1`, for finite `value > 0`.
fn frexp_exponent(value: f64) -> i32 {
    let mut exponent = value.log2().floor() as i32 + 1;
    while ldexp(value, -exponent) >= 1.0 {
        exponent += 1;
    }
    while ldexp(value, -exponent) < 0.5 {
        exponent -= 1;
    }
    exponent
}

/// A closed resource's integral and the power-of-two exponent it was
/// normalised by, retried only when the ordinary integral lost its range.
pub(crate) fn resource_integral(
    vertices: &[[f64; 3]],
    triangles: &[[u32; 3]],
    edges: &Edges<'_>,
    control: &Control,
) -> Result<std::result::Result<(f64, i32), VolumeCause>> {
    let roots = edges.component_roots(triangles.len(), control)?;
    let point = |index: u32| vertices[index as usize];
    let integral = signed_integral(triangles, &roots, point, control)?;
    if integral.is_finite() && integral != 0.0 {
        return Ok(Ok((integral, 0)));
    }
    let magnitude = vertices
        .iter()
        .flatten()
        .fold(0.0_f64, |acc, value| acc.max(value.abs()));
    if magnitude == 0.0 {
        return Ok(Ok((0.0, 0)));
    }
    // Powers of two scale exactly, so local subtraction is unchanged.
    let exponent = frexp_exponent(magnitude);
    let scaled = |index: u32| vertices[index as usize].map(|value| ldexp(value, -exponent));
    let integral = signed_integral(triangles, &roots, scaled, control)?;
    if !integral.is_finite() {
        return Ok(Err(VolumeCause::NonfiniteIntegral));
    }
    Ok(Ok((integral, exponent)))
}

fn placed_integral(
    (value, exponent): (f64, i32),
    transform: &[[f64; 3]; 3],
) -> std::result::Result<f64, VolumeCause> {
    if value == 0.0 {
        return Ok(0.0);
    }
    if exponent == 0 {
        let product = value * determinant(transform).abs();
        if product.is_finite() && product != 0.0 {
            return Ok(product);
        }
    }
    // Only the determinant's magnitude scales the integral: reflected
    // placements reverse facets, so the resource sign still encodes cavities.
    let (singular, scale) = singular_values(transform);
    let log_determinant: f64 =
        singular.iter().map(|value| value.ln()).sum::<f64>() + 3.0 * scale.ln();
    let logarithm =
        value.abs().ln() + 3.0 * f64::from(exponent) * std::f64::consts::LN_2 + log_determinant;
    if !logarithm.is_finite() {
        return Err(VolumeCause::NonfiniteIntegral);
    }
    let product = logarithm.exp().copysign(value);
    if !product.is_finite() {
        return Err(VolumeCause::NonfiniteIntegral);
    }
    Ok(product)
}

fn classify(total: f64) -> Volume {
    if !total.is_finite() {
        Volume::Unavailable(VolumeCause::NonfiniteIntegral)
    } else if total <= 0.0 {
        Volume::Unavailable(VolumeCause::NonPositiveIntegral)
    } else {
        Volume::Measured(total)
    }
}

/// `_scene_volume`: per-resource evidence, in the reference's resource order.
fn resource_volume(scene: &Scene, control: &Control) -> Result<Volume> {
    let mut integrals = Vec::with_capacity(scene.resources().len());
    let (mut open, mut inconsistent, mut unavailable) = (false, false, None);
    for resource in scene.resources() {
        let edges = Edges::new(resource.triangles(), control)?;
        match edges.closure() {
            Closure::Open => open = true,
            Closure::Inconsistent => inconsistent = true,
            Closure::Closed => {
                match resource_integral(resource.vertices(), resource.triangles(), &edges, control)?
                {
                    Ok(integral) => {
                        integrals.push(Some(integral));
                        continue;
                    }
                    Err(cause) => unavailable = Some(cause),
                }
            }
        }
        integrals.push(None);
    }
    if open {
        return Ok(Volume::TopologyRequired);
    }
    if inconsistent {
        return Ok(Volume::Unavailable(VolumeCause::InconsistentWinding));
    }
    if let Some(cause) = unavailable {
        return Ok(Volume::Unavailable(cause));
    }
    let mut total = Compensated::default();
    for (&resource, transform) in scene.instance_resources().iter().zip(scene.transforms()) {
        let integral = integrals[resource as usize].expect("every resource is closed here");
        match placed_integral(integral, &linear(transform)) {
            Ok(value) => total.add(value),
            Err(cause) => return Ok(Volume::Unavailable(cause)),
        }
    }
    Ok(classify(total.total()))
}

/// `materialize_scene` + `geometry_from_mesh` on the placed scene: weld, then
/// whole-scene closure and per-component integral, without rescaling.
fn welded_volume(
    scene: &Scene,
    referenced: &Referenced<'_>,
    control: &Control,
) -> Result<(Volume, Option<usize>)> {
    let welded = match weld(scene, referenced, control)? {
        Ok(welded) => welded,
        Err(OutOfRange) => {
            return Ok((
                Volume::TopologyNotEvaluated(NotEvaluated::NumericRange),
                None,
            ));
        }
    };
    let count = Some(welded.positions.len());
    let edges = Edges::new(&welded.triangles, control)?;
    let volume = match edges.closure() {
        Closure::Open => Volume::Unavailable(VolumeCause::NotWatertight),
        Closure::Inconsistent => Volume::Unavailable(VolumeCause::InconsistentWinding),
        Closure::Closed => {
            let roots = edges.component_roots(welded.triangles.len(), control)?;
            let point = |index: u32| welded.positions[index as usize];
            classify(signed_integral(&welded.triangles, &roots, point, control)?)
        }
    };
    Ok((volume, count))
}

/// The placed scene's axis-aligned bounds in millimetres, as [`measure`]
/// reports them, without its volume work.
pub fn bounds(scene: &Scene, control: &Control) -> Result<([f64; 3], [f64; 3])> {
    let _scene = control.charge(scene.footprint_bytes())?;
    extremes(scene, &Referenced::new(scene, control)?, control)
}

fn extremes(
    scene: &Scene,
    referenced: &Referenced<'_>,
    control: &Control,
) -> Result<([f64; 3], [f64; 3])> {
    let mut minimum = [f64::INFINITY; 3];
    let mut maximum = [f64::NEG_INFINITY; 3];
    for (&at, t) in scene.instance_resources().iter().zip(scene.transforms()) {
        let resource = &scene.resources()[at as usize];
        let ranks = referenced.ranks(at as usize);
        for (&[x, y, z], &rank) in resource.vertices().iter().zip(ranks) {
            control.tick()?;
            if rank == ORPHAN {
                continue;
            }
            for axis in 0..3 {
                let value = x * t[axis][0] + y * t[axis][1] + z * t[axis][2] + t[axis][3];
                if !value.is_finite() {
                    return Err(Reason::NumericRange.into());
                }
                minimum[axis] = minimum[axis].min(value);
                maximum[axis] = maximum[axis].max(value);
            }
        }
    }
    if (0..3).any(|axis| !(maximum[axis] - minimum[axis]).is_finite()) {
        return Err(Reason::NumericRange.into());
    }
    Ok((minimum, maximum))
}

/// Measure a scene under one operation's resources.
///
/// Placed geometry is never materialised for extremes or per-resource
/// volume; the global step allocates the welded scene only when requested,
/// within its face budget, and reports a memory ceiling as
/// [`NotEvaluated::MemoryLimit`] rather than failing the measurement.
pub fn measure(scene: &Scene, topology: Topology, control: &Control) -> Result<Measurement> {
    let _scene = control.charge(scene.footprint_bytes())?;
    let referenced = Referenced::new(scene, control)?;
    let (minimum, maximum) = extremes(scene, &referenced, control)?;
    let mut volume = resource_volume(scene, control)?;
    let mut welded_vertices = None;
    if let (Volume::TopologyRequired, Topology::Global(budget)) = (volume, topology) {
        volume = Volume::TopologyNotEvaluated(NotEvaluated::FaceBudget);
        if scene.triangle_count() <= budget.max_faces() as u64 {
            match welded_volume(scene, &referenced, control) {
                Ok((resolved, count)) => (volume, welded_vertices) = (resolved, count),
                // A failed topology attempt keeps dimensions and count.
                Err(ReadError::Interrupted(Interruption::MemoryLimit)) => {
                    volume = Volume::TopologyNotEvaluated(NotEvaluated::MemoryLimit);
                }
                Err(error) => return Err(error),
            }
        }
    }
    Ok(Measurement {
        bounds_min: minimum,
        bounds_max: maximum,
        triangle_count: scene.triangle_count(),
        instances: scene.transforms().len(),
        resources: scene.resources().len(),
        unique_vertices: scene.resources().iter().map(|r| r.vertices().len()).sum(),
        unique_faces: scene.resources().iter().map(|r| r.triangles().len()).sum(),
        volume,
        welded_vertices,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::control::Limits;
    use crate::scene::{Affine, IDENTITY, Surface, scene_for_tests};

    fn tetrahedron() -> Surface {
        (
            vec![
                [0.0, 0.0, 0.0],
                [10.0, 0.0, 0.0],
                [1.0, 20.0, 0.0],
                [2.0, 3.0, 30.0],
            ],
            vec![[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]],
        )
    }

    fn integral(surface: &Surface) -> (f64, i32) {
        let control = Control::unlimited();
        let edges = Edges::new(&surface.1, &control).unwrap();
        resource_integral(&surface.0, &surface.1, &edges, &control)
            .unwrap()
            .unwrap()
    }

    fn translate(x: f64) -> Affine {
        let mut transform = IDENTITY;
        transform[0][3] = x;
        transform
    }

    fn volume_of(scene: &Scene, topology: Topology) -> Volume {
        measure(scene, topology, &Control::unlimited())
            .unwrap()
            .volume
    }

    fn global() -> Topology {
        Topology::Global(TopologyBudget::new(MAX_ANALYSIS_FACES).unwrap())
    }

    /// The tetrahedron split into two open pieces sharing its vertices.
    fn split() -> Scene {
        let (vertices, triangles) = tetrahedron();
        scene_for_tests(
            vec![
                (vertices.clone(), triangles[..2].to_vec()),
                (vertices, triangles[2..].to_vec()),
            ],
            vec![(0, IDENTITY), (1, IDENTITY)],
        )
    }

    #[test]
    fn closed_tetrahedron_has_its_analytic_integral() {
        let (value, exponent) = integral(&tetrahedron());
        assert_eq!(exponent, 0);
        assert!((value - 1000.0).abs() < 1e-9);
    }

    #[test]
    fn far_coordinates_keep_local_precision() {
        let mut far = tetrahedron();
        for vertex in &mut far.0 {
            for value in vertex.iter_mut() {
                *value += 1e9;
            }
        }
        let (value, _) = integral(&far);
        assert!((value - 1000.0).abs() < 1e-6);
    }

    #[test]
    fn tiny_coordinates_are_normalised_instead_of_lost() {
        let mut tiny = tetrahedron();
        for vertex in &mut tiny.0 {
            for value in vertex.iter_mut() {
                *value *= 1e-120;
            }
        }
        let (value, exponent) = integral(&tiny);
        assert!(exponent < 0);
        let expected = 1000.0 * ldexp(1e-120, -exponent).powi(3);
        assert!(((value - expected) / expected).abs() < 1e-9);
    }

    #[test]
    fn reflection_scales_by_the_absolute_determinant() {
        let placed = placed_integral(
            (1000.0, 0),
            &[[-2.0, 0.0, 0.0], [0.0, 2.0, 0.0], [0.0, 0.0, 2.0]],
        )
        .unwrap();
        assert_eq!(placed, 8000.0);
    }

    #[test]
    fn an_overflowing_placement_is_nonfinite() {
        let huge = [[1e300, 0.0, 0.0], [0.0, 1e300, 0.0], [0.0, 0.0, 1e300]];
        assert_eq!(
            placed_integral((1000.0, 0), &huge),
            Err(VolumeCause::NonfiniteIntegral)
        );
    }

    #[test]
    fn frexp_matches_the_definition() {
        for value in [1.0, 0.75, 1024.0, 3e-300, 1.7e308] {
            let exponent = frexp_exponent(value);
            let mantissa = ldexp(value, -exponent);
            assert!((0.5..1.0).contains(&mantissa), "{value}");
        }
    }

    #[test]
    fn open_pieces_require_topology_unless_the_global_step_runs() {
        let scene = split();
        assert_eq!(
            volume_of(&scene, Topology::PerResource),
            Volume::TopologyRequired
        );
        let measured = measure(&scene, global(), &Control::unlimited()).unwrap();
        let Volume::Measured(value) = measured.volume else {
            panic!("{:?}", measured.volume)
        };
        assert!((value - 1000.0).abs() < 1e-9);
        assert_eq!(measured.welded_vertices, Some(4));
    }

    #[test]
    fn pieces_that_stay_open_are_not_watertight() {
        let (vertices, triangles) = tetrahedron();
        let scene = scene_for_tests(
            vec![(vertices, triangles[..3].to_vec())],
            vec![(0, IDENTITY)],
        );
        assert_eq!(
            volume_of(&scene, global()),
            Volume::Unavailable(VolumeCause::NotWatertight)
        );
    }

    #[test]
    fn pieces_placed_apart_do_not_weld() {
        let (vertices, triangles) = tetrahedron();
        let scene = scene_for_tests(
            vec![
                (vertices.clone(), triangles[..2].to_vec()),
                (vertices, triangles[2..].to_vec()),
            ],
            vec![(0, IDENTITY), (1, translate(1e-7))],
        );
        assert_eq!(
            volume_of(&scene, global()),
            Volume::Unavailable(VolumeCause::NotWatertight)
        );
    }

    #[test]
    fn a_reflected_piece_is_reversed_before_welding() {
        let (vertices, triangles) = tetrahedron();
        let mirror: Affine = [
            [-1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
        ];
        // Both pieces mirrored: the closed whole is the mirrored tetrahedron.
        let scene = scene_for_tests(
            vec![
                (vertices.clone(), triangles[..2].to_vec()),
                (vertices, triangles[2..].to_vec()),
            ],
            vec![(0, mirror), (1, mirror)],
        );
        let Volume::Measured(value) = volume_of(&scene, global()) else {
            panic!()
        };
        assert!((value - 1000.0).abs() < 1e-9);
    }

    #[test]
    fn the_face_budget_is_inclusive() {
        let scene = split();
        let at = |faces| Topology::Global(TopologyBudget::new(faces).unwrap());
        assert!(matches!(volume_of(&scene, at(4)), Volume::Measured(_)));
        assert_eq!(
            volume_of(&scene, at(3)),
            Volume::TopologyNotEvaluated(NotEvaluated::FaceBudget)
        );
        assert_eq!(
            TopologyBudget::new(0),
            Err(Reason::InvalidSceneBudget.into())
        );
    }

    #[test]
    fn a_memory_ceiling_in_the_global_step_keeps_dimensions() {
        let scene = split();
        // Enough for the scene and per-resource evidence, not for the weld.
        let probe = Control::unlimited();
        measure(&scene, Topology::PerResource, &probe).unwrap();
        let control = Control::new(Limits::default().with_max_memory(probe.peak_bytes()));
        let measured = measure(&scene, global(), &control).unwrap();
        assert_eq!(
            measured.volume,
            Volume::TopologyNotEvaluated(NotEvaluated::MemoryLimit)
        );
        assert_eq!(measured.dimensions(), [10.0, 20.0, 30.0]);
        assert_eq!(control.used_bytes(), 0);
    }

    #[test]
    fn an_unweldable_coordinate_is_numeric_range() {
        let (vertices, triangles) = tetrahedron();
        let scene = scene_for_tests(
            vec![
                (vertices.clone(), triangles[..2].to_vec()),
                (vertices, triangles[2..].to_vec()),
            ],
            vec![(0, translate(1e11)), (1, translate(1e11))],
        );
        assert_eq!(
            volume_of(&scene, global()),
            Volume::TopologyNotEvaluated(NotEvaluated::NumericRange)
        );
    }

    #[test]
    fn a_cavity_resource_subtracts_and_overlaps_add() {
        let (vertices, triangles) = tetrahedron();
        let inward: Vec<[u32; 3]> = triangles.iter().map(|t| [t[0], t[2], t[1]]).collect();
        let scene = scene_for_tests(
            vec![(vertices.clone(), triangles), (vertices, inward)],
            vec![(0, IDENTITY), (0, IDENTITY), (1, IDENTITY)],
        );
        let Volume::Measured(value) = volume_of(&scene, Topology::PerResource) else {
            panic!()
        };
        assert!((value - 1000.0).abs() < 1e-9);
    }
}

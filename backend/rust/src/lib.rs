//! Native CPU kernels for PrintStash, exposed to the media render, STL and
//! proximity adapters by the optional `printstash_native` module (`python`).
//!
//! The default build holds only what the application calls. The `prototypes`
//! feature adds the STL and ZIP pilots and the C entry points,
//! which stay out of the image.

/// Absolute analysis bounds shared with printstash_core.mesh.similarity.budgets.
/// A triangle soup can have three distinct positions per face.
pub const MAX_ANALYSIS_FACES: usize = 2_000_000;
pub const MAX_ANALYSIS_VERTICES: usize = 3 * MAX_ANALYSIS_FACES;

#[cfg(unix)]
pub mod ascii;
pub mod binary_stl;
pub mod canonical;
pub mod cover;
pub mod cover_normals;
pub mod cover_resize;
pub mod cover_spans;
pub mod creases;
pub mod deflated_mesh;
pub mod faces;
pub mod floor_grid;
pub mod matte;
pub mod mesh_buffers;
pub mod mesh_window;
pub mod obj_preview;
pub mod proximity;
pub mod rotation;
pub mod streaming_depth;
pub mod studio;
pub mod topology;
pub mod viewer_mesh;
mod volume;
pub mod weld;

#[cfg(feature = "prototypes")]
pub mod cover_visibility;
#[cfg(feature = "prototypes")]
pub mod indexed_stl;
#[cfg(feature = "prototypes")]
pub mod zip_fixture;
#[cfg(feature = "prototypes")]
pub mod zip_selection;

#[cfg(feature = "python")]
mod python;

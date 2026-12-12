//! Native CPU kernels for PrintStash, exposed to the media render, STL and
//! proximity adapters by the optional `printstash_native` module (`python`).
//!
//! The default build holds only what the application calls. The `prototypes`
//! feature adds the STL and ZIP pilots and the C entry points,
//! which stay out of the image.
#[cfg(unix)]
pub mod ascii;
pub mod canonical;
pub mod cover_normals;
pub mod cover_spans;
pub mod creases;
pub mod faces;
pub mod floor_grid;
pub mod matte;
pub mod proximity;
pub mod topology;
pub mod weld;

#[cfg(feature = "prototypes")]
pub mod cover_visibility;
#[cfg(feature = "prototypes")]
pub mod indexed_stl;
#[cfg(feature = "prototypes")]
pub mod streaming_depth;
#[cfg(feature = "prototypes")]
pub mod zip_fixture;
#[cfg(feature = "prototypes")]
pub mod zip_selection;

#[cfg(feature = "python")]
mod python;

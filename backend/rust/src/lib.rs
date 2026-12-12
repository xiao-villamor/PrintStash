//! Native CPU kernels for PrintStash, exposed to the media render, STL and
//! proximity adapters by the optional `printstash_native` module (`python`).
//!
//! The default build holds only what the application calls. The `prototypes`
//! feature adds the STL, topology and ZIP pilots and their C entry points,
//! which stay out of the image.
#[cfg(unix)]
pub mod ascii;
pub mod cover_normals;
pub mod cover_spans;
pub mod floor_grid;
pub mod proximity;

#[cfg(feature = "prototypes")]
pub mod cover_visibility;
#[cfg(feature = "prototypes")]
pub mod faces;
#[cfg(feature = "prototypes")]
pub mod indexed_stl;
#[cfg(feature = "prototypes")]
pub mod streaming_depth;
#[cfg(feature = "prototypes")]
pub mod topology;
#[cfg(feature = "prototypes")]
pub mod weld;
#[cfg(feature = "prototypes")]
pub mod zip_fixture;
#[cfg(feature = "prototypes")]
pub mod zip_selection;

#[cfg(feature = "python")]
mod python;

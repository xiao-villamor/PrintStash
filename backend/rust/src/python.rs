use std::path::PathBuf;

use pyo3::{exceptions::PyOSError, prelude::*};

use crate::zip_fixture;

#[pyfunction]
#[pyo3(signature = (source, destination=None))]
fn visit_zip_fixture(
    py: Python<'_>,
    source: PathBuf,
    destination: Option<PathBuf>,
) -> PyResult<u64> {
    py.detach(move || zip_fixture::visit_fixture(&source, destination.as_deref()))
        .map_err(|error| PyOSError::new_err(error.to_string()))
}

#[pymodule]
fn printstash_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(visit_zip_fixture, module)?)?;
    Ok(())
}

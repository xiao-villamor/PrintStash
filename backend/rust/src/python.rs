use std::path::PathBuf;

use pyo3::{exceptions::PyOSError, prelude::*};

use crate::{zip_fixture, zip_selection};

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

#[pyfunction]
fn verify_zip_selection(
    py: Python<'_>,
    source: PathBuf,
    members: Vec<(usize, String, u64, u64, u32)>,
    max_entries: usize,
    max_entry_bytes: u64,
    max_total_bytes: u64,
    checkpoint: Py<PyAny>,
) -> PyResult<Vec<String>> {
    let members: Vec<_> = members
        .into_iter()
        .map(
            |(index, name, size, compressed_size, crc32)| zip_selection::SelectedMember {
                index,
                name,
                size,
                compressed_size,
                crc32,
            },
        )
        .collect();
    let limits = zip_selection::SelectionLimits {
        entries: max_entries,
        entry_bytes: max_entry_bytes,
        total_bytes: max_total_bytes,
    };
    py.detach(move || {
        zip_selection::verify_selection(&source, &members, limits, || {
            Python::attach(|py| checkpoint.call0(py).map(|_| ()))
        })
    })
}

#[pymodule]
fn printstash_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(visit_zip_fixture, module)?)?;
    module.add_function(wrap_pyfunction!(verify_zip_selection, module)?)?;
    Ok(())
}

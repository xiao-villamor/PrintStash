//! Owned input snapshots for the bounded cloud index.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*, types::PyBytes};

use super::{bytes_of, detached};
use crate::proximity::{
    Point,
    cloud::{Index, MAX_SAMPLES, TARGETS},
};

#[pyclass(frozen)]
pub(super) struct CloudIndex(Index);

#[pymethods]
impl CloudIndex {
    #[new]
    fn new(py: Python<'_>, points: PyBuffer<f64>) -> PyResult<Self> {
        if !points.is_c_contiguous() || points.shape() != [TARGETS, 3] {
            return Err(PyValueError::new_err("invalid_cloud_target"));
        }
        let mut target: Vec<Point> = vec![[0.0; 3]; TARGETS];
        points.copy_to_slice(py, target.as_flattened_mut())?;
        detached(py, || Index::build(&target))?
            .map(Self)
            .map_err(|_| PyValueError::new_err("invalid_cloud_target"))
    }

    fn query<'py>(
        &self,
        py: Python<'py>,
        points: PyBuffer<f64>,
    ) -> PyResult<Option<[Bound<'py, PyBytes>; 2]>> {
        if !points.is_c_contiguous() || !matches!(points.shape(), [1..=MAX_SAMPLES, 3]) {
            return Err(PyValueError::new_err("invalid_cloud_samples"));
        }
        let mut samples: Vec<Point> = vec![[0.0; 3]; points.shape()[0]];
        points.copy_to_slice(py, samples.as_flattened_mut())?;
        let result = detached(py, || self.0.query(&samples))?
            .map_err(|_| PyValueError::new_err("invalid_cloud_samples"))?;
        Ok(result.map(|hits| {
            [
                PyBytes::new(py, bytes_of(&hits.distances)),
                PyBytes::new(py, bytes_of(&hits.indices)),
            ]
        }))
    }
}

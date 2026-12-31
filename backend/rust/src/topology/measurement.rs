//! Position-only measurements of independently indexed STL / OBJ arrays.
//! Texture and shading seam policies belong to the analytical mesh loader.
use super::{Topology, components};
use crate::{MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES, volume, weld};

type Point = [f64; 3];

#[derive(Debug, PartialEq)]
pub enum FacetVolume {
    NotWatertight,
    InconsistentWinding,
    Signed(f64),
}

/// A private, compact snapshot of the referenced source in vertex order.
/// Face order and original float64 positions are invariant under compaction.
pub struct Source {
    faces: Vec<[i64; 3]>,
    points: Vec<Point>,
    sequential: bool,
    extents: Point,
}

impl Source {
    pub fn gather(
        count: usize,
        mut faces: Vec<[i64; 3]>,
        point: impl Fn(usize) -> Point,
    ) -> Result<Self, &'static str> {
        if !(1..=MAX_ANALYSIS_FACES).contains(&faces.len())
            || !(1..=MAX_ANALYSIS_VERTICES).contains(&count)
        {
            return Err("invalid_facet_vertices");
        }
        let corners = faces.as_flattened_mut();
        let sequential = corners.len() == count && corners.iter().copied().eq(0..count as i64);
        let mut low = [f64::INFINITY; 3];
        let mut high = [f64::NEG_INFINITY; 3];
        let mut read = |slot| {
            let p = point(slot);
            for axis in 0..3 {
                let x = p[axis];
                if !x.is_finite() {
                    return Err("invalid_facet_vertices");
                }
                low[axis] = low[axis].min(x);
                high[axis] = high[axis].max(x);
            }
            Ok(p)
        };
        let points = if sequential {
            // The common STL layout needs neither an ID table nor a gather
            // by face. Keep the owned indices as storage for the weld.
            let mut points = Vec::with_capacity(count);
            for index in 0..count {
                points.push(read(index)?);
            }
            points
        } else {
            // Mark first, then traverse vertices in ascending source order.
            // A corner visited earlier must not win a quantized weld tie.
            let mut ids = vec![u32::MAX; count];
            let mut used = 0;
            for &corner in corners.iter() {
                let slot = ids
                    .get_mut(usize::try_from(corner).map_err(|_| "invalid_facet_index")?)
                    .ok_or("invalid_facet_index")?;
                if *slot == u32::MAX {
                    *slot = 0;
                    used += 1;
                }
            }
            let mut points = Vec::with_capacity(used);
            for (index, id) in ids.iter_mut().enumerate() {
                if *id != u32::MAX {
                    *id = points.len() as u32;
                    points.push(read(index)?);
                }
            }
            if used != count {
                for corner in corners {
                    *corner = i64::from(ids[*corner as usize]);
                }
            }
            points
        };
        let extents = std::array::from_fn(|i| high[i] - low[i]);
        Ok(Self {
            faces,
            points,
            sequential,
            extents,
        })
    }

    pub fn measure(mut self) -> Result<Option<(Point, FacetVolume)>, &'static str> {
        if !self.extents.iter().all(|v| v.is_finite()) {
            // The portable owner classifies invalid dimensions before topology.
            return Ok(None);
        }
        let volume = self.signed_volume()?;
        Ok(Some((self.extents, volume)))
    }

    fn signed_volume(&mut self) -> Result<FacetVolume, &'static str> {
        if !self.faces.len().is_multiple_of(2) {
            return Ok(FacetVolume::NotWatertight);
        }
        // Paired sides imply 3F/2 distinct edges. Every referenced component
        // has a cycle or self-loop, so has at most as many vertices as edges.
        let limit = self.faces.len() * 3 / 2;
        let mut roots = Vec::new();
        if self.points.len() <= limit {
            roots.resize(self.faces.len(), 0);
            match components(&self.faces, self.points.len(), &mut roots)? {
                // Only open input permits a measurement-only weld. Never
                // collapse coincident closed shells or repair winding.
                Topology::NotWatertight => (),
                Topology::InconsistentWinding => return Ok(FacetVolume::InconsistentWinding),
                Topology::Closed => {
                    return Ok(FacetVolume::Signed(volume::from_roots(
                        &self.faces,
                        &roots,
                        |i| self.points[i],
                    )));
                }
            }
        }
        let corners = self.faces.as_flattened_mut();
        let mut mapping = (!self.sequential).then(|| vec![0; self.points.len()]);
        let inverse = mapping.as_deref_mut().unwrap_or(corners);
        let mut first = Vec::with_capacity(self.points.len() / 6);
        if !weld::weld_into(&self.points, inverse, limit, |id| {
            let pos = first.len() as i64;
            first.push(id as u32);
            pos
        }) || first.len() == self.points.len()
        {
            // Too many positions or no changed indices on a known open input.
            return Ok(FacetVolume::NotWatertight);
        }
        if let Some(mapping) = mapping {
            for corner in corners {
                *corner = mapping[*corner as usize];
            }
        }
        roots.resize(self.faces.len(), 0);
        Ok(match components(&self.faces, first.len(), &mut roots)? {
            Topology::NotWatertight => FacetVolume::NotWatertight,
            Topology::InconsistentWinding => FacetVolume::InconsistentWinding,
            Topology::Closed => {
                FacetVolume::Signed(volume::from_roots(&self.faces, &roots, |id| {
                    self.points[first[id] as usize]
                }))
            }
        })
    }
}

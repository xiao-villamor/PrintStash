//! One camera and private frame for a studio cover. Retain only rotated
//! positions globally. Expand faces and normals in bounded source order.

use crate::{
    MAX_ANALYSIS_VERTICES,
    cover::{self, MAX_FACES, MAX_HEIGHT, MAX_WIDTH},
    cover_normals::Shader,
    matte::front,
    rotation::{Rotation, rotate_vertices},
};

pub struct Studio {
    view: Vec<[f32; 3]>,
    rotation: Rotation,
    width: usize,
    handedness: f32,
    image: Vec<[u8; 3]>,
    depth: Vec<f64>,
    shader: Shader,
}

impl Studio {
    pub fn new(
        mut points: Vec<[f32; 3]>,
        rows: [[f64; 3]; 3],
        handedness: f32,
        width: usize,
        height: usize,
        shader: Shader,
    ) -> Option<Self> {
        if !(3..=MAX_ANALYSIS_VERTICES).contains(&points.len())
            || !(1..=MAX_WIDTH).contains(&width)
            || !(1..=MAX_HEIGHT).contains(&height)
            || !handedness.is_finite()
            || handedness == 0.0
        {
            return None;
        }
        rotate_vertices(&mut points, rows.map(|r| r.map(|v| v as f32)));
        if points
            .iter()
            .flatten()
            .any(|v| !v.is_finite() || v.abs() > i32::MAX as f32)
        {
            return None;
        }
        Some(Self {
            view: points,
            rotation: Rotation {
                center: [0.0; 3],
                rows,
            },
            width,
            handedness,
            shader,
            image: vec![[0; 3]; width * height],
            depth: vec![f64::INFINITY; width * height],
        })
    }

    /// The caller applies the shared margin policy to these exact bounds.
    pub fn bounds(&self) -> [f64; 4] {
        let [mut left, mut top, _] = self.view[0];
        let (mut right, mut bottom) = (left, top);
        for &[x, y, _] in &self.view[1..] {
            left = left.min(x);
            right = right.max(x);
            top = top.min(y);
            bottom = bottom.max(y);
        }
        [left, right, top, bottom].map(f64::from)
    }

    pub fn draw(
        &mut self,
        faces: &[[i64; 3]],
        normals: &[[[f32; 3]; 3]],
        middle: [f32; 2],
        scale: f32,
    ) -> Option<(usize, u64, usize)> {
        if !(1..=MAX_FACES).contains(&faces.len())
            || faces.len() != normals.len()
            || !scale.is_finite()
            || scale <= 0.0
            || !middle.iter().all(|n| n.is_finite())
        {
            return None;
        }
        let mut screen = Vec::with_capacity(faces.len());
        let mut visible = Vec::with_capacity(faces.len());
        let half_width = self.width as f32 * 0.5;
        let half_height = (self.depth.len() / self.width) as f32 * 0.5;
        for (&[a, b, c], &corners) in faces.iter().zip(normals) {
            let point = |index: i64| self.view.get(usize::try_from(index).ok()?).copied();
            let triangle = [point(a)?, point(b)?, point(c)?];
            if !front(triangle, self.handedness) {
                continue;
            }
            screen.push(triangle.map(|[x, y, z]| {
                [
                    (x - middle[0]) * scale + half_width,
                    half_height - (y - middle[1]) * scale,
                    z,
                ]
            }));
            visible.push(corners.map(|p| p.map(f64::from)));
        }
        if screen.is_empty() {
            return Some((0, 0, 0));
        }
        self.rotation.rotate(visible.as_flattened_mut());
        // Orient normals toward the depth camera, then reflect their XY
        // components into the studio lighting frame.
        for [x, y, z] in visible.as_flattened_mut() {
            if *z >= 0.0 {
                *x = -*x;
                *y = -*y;
            } else {
                *z = -*z;
            }
        }
        let (candidates, batches) = cover::draw(
            &screen,
            &visible,
            self.width,
            &mut self.depth,
            &mut self.image,
            self.shader,
        )?;
        Some((screen.len(), candidates, batches))
    }

    pub fn pixel_count(&self) -> usize {
        self.image.len()
    }

    pub fn pack(&self, pixels: &mut [[u8; 4]]) -> bool {
        assert_eq!(pixels.len(), self.image.len());
        let mut painted = false;
        for ((target, &[r, g, b]), &z) in pixels.iter_mut().zip(&self.image).zip(&self.depth) {
            let hit = z < f64::INFINITY;
            *target = [r, g, b, if hit { 255 } else { 0 }];
            painted |= hit;
        }
        painted
    }
}

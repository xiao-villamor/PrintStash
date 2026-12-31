//! Bounded preview arrays from the common OBJ dialect.
//!
//! This is the native form of `visual_loading._load_obj`. It reads only `v`
//! and `f` records and ignores every other record, as that reader does. The
//! line, line-count, byte, vertex and triangle limits and the deadline apply
//! in the same order. Vertex and face order, fan triangulation, the quad
//! split, relative indices and the deferred check of forward references are
//! the same.
//!
//! Every outcome is either the Python reader's or [`Failure::Declined`]. A line
//! continuation, a long index or a number outside the plain decimal alphabet
//! sends the source back to Python. Python owns the configurable digit limit
//! for integers and spellings such as underscores, `inf` and `nan`.
//!
//! Positions and indices are kept in fixed-size blocks, so the arrays grow
//! without reallocating. They are copied into exactly sized caller buffers
//! one block at a time, and each block is freed as soon as it is copied.
use std::io::{ErrorKind, Read};
use std::time::Instant;

use memchr::memchr;

/// Why a read stopped, as the Python reader would classify it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Failure {
    /// The source could not be read (`OSError`).
    Io,
    /// A line, line-count, byte, vertex or triangle limit, or the deadline.
    ResourceLimit,
    /// The reader's `invalid_source` refusal.
    InvalidSource,
    /// Valid OBJ syntax that only the Python reader interprets.
    Declined,
}

/// The Python reader's limits for one source.
#[derive(Clone, Copy, Debug)]
pub struct Limits {
    pub max_line_bytes: usize,
    pub max_lines: usize,
    pub max_source_bytes: usize,
    pub max_triangles: usize,
    pub deadline: Instant,
}

/// The largest line limit the reader accepts; Python passes 64 KiB.
pub const MAX_LINE_LIMIT: usize = 1 << 24;
const READ_BYTES: usize = 1 << 20;
const BLOCK: usize = 3 * (1 << 14);

/// Values appended in fixed-capacity blocks, then moved out once.
struct Blocks<T> {
    blocks: Vec<Vec<T>>,
    len: usize,
    taken: bool,
}

impl<T: Copy> Blocks<T> {
    fn new() -> Self {
        Self {
            blocks: Vec::new(),
            len: 0,
            taken: false,
        }
    }

    fn push(&mut self, value: T) {
        match self.blocks.last_mut() {
            Some(block) if block.len() < BLOCK => block.push(value),
            _ => {
                let mut block = Vec::with_capacity(BLOCK);
                block.push(value);
                self.blocks.push(block);
            }
        }
        self.len += 1;
    }

    /// Copy every value into `out` in order, freeing each block once copied.
    fn drain_into(&mut self, out: &mut [T]) -> Result<(), Untakeable> {
        if self.taken || out.len() != self.len {
            return Err(Untakeable);
        }
        self.taken = true;
        let mut written = 0;
        for block in std::mem::take(&mut self.blocks) {
            out[written..written + block.len()].copy_from_slice(&block);
            written += block.len();
        }
        Ok(())
    }
}

/// An array that was already moved, or an output buffer of another length.
#[derive(Debug)]
pub struct Untakeable;

/// The complete arrays of a source that the reader accepted.
pub struct Preview {
    positions: Blocks<f64>,
    indices: Blocks<i64>,
}

impl Preview {
    /// Source vertices, including unreferenced ones.
    pub fn vertex_count(&self) -> usize {
        self.positions.len / 3
    }

    /// Triangles after fan triangulation.
    pub fn triangle_count(&self) -> usize {
        self.indices.len / 3
    }

    /// Move the `3 * vertex_count` float64 coordinates into `out`.
    pub fn take_positions(&mut self, out: &mut [f64]) -> Result<(), Untakeable> {
        self.positions.drain_into(out)
    }

    /// Move the `3 * triangle_count` int64 indices into `out`. Forward
    /// references are not yet checked against the final vertex count.
    pub fn take_indices(&mut self, out: &mut [i64]) -> Result<(), Untakeable> {
        self.indices.drain_into(out)
    }
}

/// Python's `bytes.split()` and `bytes.rstrip()` whitespace.
fn white(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c)
}

fn fields(line: &[u8]) -> impl Iterator<Item = &[u8]> + Clone {
    line.split(|&byte| white(byte))
        .filter(|field| !field.is_empty())
}

/// `float(token)` for tokens in the plain decimal alphabet.
fn coordinate(token: &[u8]) -> Result<f64, Failure> {
    if !token
        .iter()
        .all(|&byte| matches!(byte, b'0'..=b'9' | b'+' | b'-' | b'.' | b'e' | b'E'))
    {
        return Err(Failure::Declined);
    }
    let text = std::str::from_utf8(token).map_err(|_| Failure::Declined)?;
    let value: f64 = text.parse().map_err(|_| Failure::InvalidSource)?;
    if value.is_finite() {
        Ok(value)
    } else {
        Err(Failure::InvalidSource)
    }
}

/// A signed decimal index before resolving relative references.
enum Index {
    Positive(u64),
    Negative(u64),
}

fn index(token: &[u8]) -> Result<Index, Failure> {
    let (negative, digits) = match token.split_first() {
        Some((b'-', rest)) => (true, rest),
        Some((b'+', rest)) => (false, rest),
        _ => (false, token),
    };
    if digits.is_empty() {
        return Err(Failure::InvalidSource);
    }
    // Every int64 index fits in 19 decimal digits, and every 19-digit
    // magnitude fits in u64. Let int() enforce Python's configured digit
    // limit on longer spellings, including arbitrarily many leading zeros.
    if digits.len() > 19 {
        return Err(Failure::Declined);
    }
    let mut magnitude = 0u64;
    for &digit in digits {
        match digit {
            b'0'..=b'9' => magnitude = magnitude * 10 + u64::from(digit - b'0'),
            b'+' | b'-' => return Err(Failure::InvalidSource),
            _ => return Err(Failure::Declined),
        }
    }
    Ok(if negative {
        Index::Negative(magnitude)
    } else {
        Index::Positive(magnitude)
    })
}

struct Parser {
    limits: Limits,
    lines: usize,
    consumed: usize,
    preview: Preview,
    polygon: Vec<i64>,
}

impl Parser {
    fn new(limits: Limits) -> Self {
        Self {
            limits,
            lines: 0,
            consumed: 0,
            preview: Preview {
                positions: Blocks::new(),
                indices: Blocks::new(),
            },
            polygon: Vec::new(),
        }
    }

    fn line(&mut self, raw: &[u8]) -> Result<(), Failure> {
        self.lines += 1;
        self.consumed += raw.len();
        if raw.len() > self.limits.max_line_bytes
            || self.consumed > self.limits.max_source_bytes
            || self.lines > self.limits.max_lines
            || Instant::now() > self.limits.deadline
        {
            return Err(Failure::ResourceLimit);
        }
        let content = memchr(b'#', raw).map_or(raw, |comment| &raw[..comment]);
        let end = content
            .iter()
            .rposition(|&byte| !white(byte))
            .map_or(0, |last| last + 1);
        let content = &content[..end];
        if content.last() == Some(&b'\\') {
            return Err(Failure::Declined);
        }
        let mut tokens = fields(content);
        match tokens.next() {
            Some(b"v") => self.vertex(tokens),
            Some(b"f") => self.face(tokens),
            _ => Ok(()),
        }
    }

    fn vertex<'a>(&mut self, mut tokens: impl Iterator<Item = &'a [u8]>) -> Result<(), Failure> {
        let (Some(x), Some(y), Some(z)) = (tokens.next(), tokens.next(), tokens.next()) else {
            return Err(Failure::InvalidSource);
        };
        let xyz = [coordinate(x)?, coordinate(y)?, coordinate(z)?];
        // Unreferenced vertices are also bounded before allocation.
        if self.preview.vertex_count() >= self.limits.max_triangles.saturating_mul(3) {
            return Err(Failure::ResourceLimit);
        }
        for value in xyz {
            self.preview.positions.push(value);
        }
        Ok(())
    }

    fn face<'a>(&mut self, tokens: impl Iterator<Item = &'a [u8]> + Clone) -> Result<(), Failure> {
        let corners = tokens.clone().count();
        if corners < 3 {
            return Err(Failure::InvalidSource);
        }
        if self.preview.triangle_count() + corners - 2 > self.limits.max_triangles {
            return Err(Failure::ResourceLimit);
        }
        let count = self.preview.vertex_count() as u64;
        self.polygon.clear();
        for token in tokens {
            let vertex = token.split(|&byte| byte == b'/').next().unwrap_or(token);
            let resolved = match index(vertex)? {
                Index::Positive(0) | Index::Negative(0) => return Err(Failure::InvalidSource),
                Index::Negative(magnitude) if magnitude > count => {
                    return Err(Failure::InvalidSource);
                }
                Index::Negative(magnitude) => (count - magnitude) as i64,
                // The Python reader's int64 array refuses this when it is stored.
                Index::Positive(value) => {
                    i64::try_from(value - 1).map_err(|_| Failure::InvalidSource)?
                }
            };
            self.polygon.push(resolved);
        }
        let indices = &mut self.preview.indices;
        let polygon = &self.polygon;
        if polygon.len() == 4 {
            for corner in [0, 1, 2, 2, 3, 0] {
                indices.push(polygon[corner]);
            }
        } else {
            for corner in 1..polygon.len() - 1 {
                indices.push(polygon[0]);
                indices.push(polygon[corner]);
                indices.push(polygon[corner + 1]);
            }
        }
        Ok(())
    }
}

fn fill(source: &mut impl Read, buffer: &mut [u8]) -> Result<usize, Failure> {
    loop {
        match source.read(buffer) {
            Ok(read) => return Ok(read),
            Err(error) if error.kind() == ErrorKind::Interrupted => continue,
            Err(_) => return Err(Failure::Io),
        }
    }
}

/// Read `source` from its current position to the end.
pub fn read(source: &mut impl Read, limits: Limits) -> Result<Preview, Failure> {
    let mut parser = Parser::new(limits);
    // A pending line that exceeds the limit is refused before the buffer
    // fills; callers bound `max_line_bytes` by `MAX_LINE_LIMIT`.
    let capacity = READ_BYTES.max(2 * (limits.max_line_bytes + 1));
    let mut buffer = vec![0; capacity];
    let (mut start, mut end) = (0, 0);
    loop {
        if let Some(newline) = memchr(b'\n', &buffer[start..end]) {
            let line = start..start + newline + 1;
            start = line.end;
            parser.line(&buffer[line])?;
            continue;
        }
        if end - start > limits.max_line_bytes {
            // Python's bounded readline returns max + 1 bytes and refuses them.
            return Err(Failure::ResourceLimit);
        }
        buffer.copy_within(start..end, 0);
        end -= start;
        start = 0;
        let read = fill(source, &mut buffer[end..])?;
        if read == 0 {
            if end > 0 {
                parser.line(&buffer[..end])?;
            }
            return Ok(parser.preview);
        }
        end += read;
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    fn limits() -> Limits {
        Limits {
            max_line_bytes: 64 * 1024,
            max_lines: 10_000_000,
            max_source_bytes: 1 << 30,
            max_triangles: 1000,
            deadline: Instant::now() + Duration::from_secs(60),
        }
    }

    fn arrays(source: &[u8], limits: Limits) -> Result<(Vec<f64>, Vec<i64>), Failure> {
        let mut preview = read(&mut &source[..], limits)?;
        let mut positions = vec![0.0; 3 * preview.vertex_count()];
        let mut indices = vec![0; 3 * preview.triangle_count()];
        preview.take_positions(&mut positions).unwrap();
        preview.take_indices(&mut indices).unwrap();
        Ok((positions, indices))
    }

    #[test]
    fn reads_normal_indexed_triangles_in_source_order() {
        let source =
            b"# part\nv 1 2 3\nv 4.5 -5 6e1\nvn 0 0 1\nv 7 8 9\nf 1//1 2//1 3//1\nf 3/2/1 -2 -3\n";

        let (positions, indices) = arrays(source, limits()).unwrap();

        assert_eq!(positions, [1.0, 2.0, 3.0, 4.5, -5.0, 60.0, 7.0, 8.0, 9.0]);
        assert_eq!(indices, [0, 1, 2, 2, 1, 0]);
    }

    #[test]
    fn splits_quads_like_the_python_reader() {
        let source = b"v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nv 2 0 0\nf 1 2 3 4\nf 1 2 3 4 5\n";

        let (_, indices) = arrays(source, limits()).unwrap();

        assert_eq!(indices, [0, 1, 2, 2, 3, 0, 0, 1, 2, 0, 2, 3, 0, 3, 4]);
    }

    #[test]
    fn keeps_forward_references_for_the_final_check() {
        let (_, indices) = arrays(b"f 1 2 9223372036854775808\nv 0 0 0\n", limits()).unwrap();

        assert_eq!(indices, [0, 1, i64::MAX]);
    }

    #[test]
    fn refuses_invalid_records() {
        for source in [
            &b"v 1 2\n"[..],
            b"v 1e999 0 0\n",
            b"v 1..2 0 0\n",
            b"v 0 0 0\nf 1 1\n",
            b"v 0 0 0\nf 0 1 1\n",
            b"v 0 0 0\nf -2 1 1\n",
            b"v 0 0 0\nf 9223372036854775809 1 1\n",
            b"v 0 0 0\nf +-1 1 1\n",
            b"v 0 0 0\nf /1 1 1\n",
        ] {
            assert_eq!(arrays(source, limits()).err(), Some(Failure::InvalidSource));
        }
    }

    #[test]
    fn declines_python_specific_syntax() {
        for source in [
            &b"v 1_0 0 0\n"[..],
            b"v inf 0 0\n",
            b"v 0 0 0\nf 1_0 1 1\n",
            b"v 0 0 0\nf 1 \\\n2 3\n",
            b"v 0 0 0\nf \xd9\xa1 1 1\n",
        ] {
            assert_eq!(arrays(source, limits()).err(), Some(Failure::Declined));
        }
    }

    #[test]
    fn applies_the_python_reader_limits() {
        let bounded = |change: fn(&mut Limits)| {
            let mut limits = limits();
            change(&mut limits);
            limits
        };
        let source = b"v 0 0 0\nv 0 0 0\nv 0 0 0\nf 1 2 3 1\n";
        for limits in [
            bounded(|limits| limits.max_lines = 3),
            bounded(|limits| limits.max_source_bytes = 20),
            bounded(|limits| limits.max_line_bytes = 9),
            bounded(|limits| limits.max_triangles = 1),
            bounded(|limits| limits.deadline = Instant::now() - Duration::from_millis(1)),
        ] {
            assert_eq!(arrays(source, limits).err(), Some(Failure::ResourceLimit));
        }
    }

    #[test]
    fn refuses_the_first_line_after_the_deadline() {
        let mut parser = Parser::new(limits());
        parser.line(b"v 0 0 0\n").unwrap();
        parser.limits.deadline = Instant::now() - Duration::from_secs(1);

        assert_eq!(parser.line(b"f 1 1 1\n"), Err(Failure::ResourceLimit));
    }

    #[test]
    fn measures_line_length_with_its_newline() {
        let mut exact = limits();
        exact.max_line_bytes = 8;

        assert!(arrays(b"v 0 0 0\n", exact).is_ok());
        assert_eq!(
            arrays(b"v 0 0 00\n", exact).err(),
            Some(Failure::ResourceLimit)
        );
        assert!(arrays(b"v 0 0 00", exact).is_ok());
        assert_eq!(
            arrays(b"v 0 0 000", exact).err(),
            Some(Failure::ResourceLimit)
        );
    }

    #[test]
    fn spans_read_boundaries() {
        let mut source = Vec::new();
        for vertex in 0..200_000 {
            source.extend_from_slice(format!("v {vertex} 0.5 -1\n").as_bytes());
        }
        source.extend_from_slice(b"f 1 2 3\n");
        let mut many = limits();
        many.max_triangles = 100_000;

        let (positions, indices) = arrays(&source, many).unwrap();

        assert_eq!(positions.len(), 600_000);
        assert_eq!(&positions[599_997..], [199_999.0, 0.5, -1.0]);
        assert_eq!(indices, [0, 1, 2]);
    }

    #[test]
    fn refuses_a_buffer_of_another_length() {
        let mut preview = read(&mut &b"v 0 0 0\nf 1 1 1\n"[..], limits()).unwrap();

        assert!(preview.take_positions(&mut [0.0; 2]).is_err());
        assert!(preview.take_indices(&mut [0; 4]).is_err());
    }

    #[test]
    fn moves_each_array_once() {
        let mut preview = read(&mut &b"v 0 0 0\nf 1 1 1\n"[..], limits()).unwrap();
        preview.take_positions(&mut [0.0; 3]).unwrap();
        preview.take_indices(&mut [0; 3]).unwrap();

        assert_eq!((preview.vertex_count(), preview.triangle_count()), (1, 1));
        assert!(preview.take_positions(&mut [0.0; 3]).is_err());
        assert!(preview.take_indices(&mut [0; 3]).is_err());
    }
}

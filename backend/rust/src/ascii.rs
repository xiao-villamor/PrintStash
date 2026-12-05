//! Bounded ASCII STL decoding over an already-open isolated file descriptor.
use std::fs::File;
use std::io::{BufRead, BufReader, Read};
use std::os::fd::FromRawFd;
use std::slice;
use std::time::{Duration, Instant};

const MAX_F32: f64 = 3.4028234663852886e38;

#[derive(Clone, Copy)]
#[repr(isize)]
enum Failure {
    Io = -1,
    Deadline = -2,
    Lines = -3,
    Bytes = -4,
    LongLine = -5,
    Encoding = -6,
    AfterEnd = -7,
    Facet = -8,
    Token = -9,
    Outer = -10,
    Vertex = -11,
    EndLoop = -12,
    EndFacet = -13,
    Truncated = -14,
    Number = -15,
    Range = -16,
    Triangles = -17,
}

#[derive(Clone, Copy)]
enum State {
    Outside,
    Facet,
    Vertices(usize),
    EndLoop,
    EndFacet,
}

pub struct Reader {
    input: BufReader<File>,
    raw: Vec<u8>,
    state: State,
    triangle: [f64; 9],
    max_line: usize,
    max_lines: usize,
    max_bytes: usize,
    max_faces: usize,
    deadline: Instant,
    lines: usize,
    bytes: usize,
    faces: usize,
    ended: bool,
    eof: bool,
}

fn white(b: u8) -> bool {
    matches!(b, b'\t'..=b'\r' | 0x1c..=0x20)
}

fn number(token: &[u8]) -> Result<f64, Failure> {
    let mut cleaned = Vec::new();
    let bytes = if token.contains(&b'_') {
        for (index, &byte) in token.iter().enumerate() {
            if byte == b'_' {
                if index == 0
                    || !token[index - 1].is_ascii_digit()
                    || !token.get(index + 1).is_some_and(u8::is_ascii_digit)
                {
                    return Err(Failure::Number);
                }
            } else {
                cleaned.push(byte);
            }
        }
        &cleaned
    } else {
        token
    };
    let text = std::str::from_utf8(bytes).map_err(|_| Failure::Encoding)?;
    let value = text.parse::<f64>().map_err(|_| Failure::Number)?;
    if !value.is_finite() || value.abs() > MAX_F32 {
        return Err(Failure::Range);
    }
    Ok(value)
}

impl Reader {
    fn next_facet(&mut self) -> Result<Option<[f64; 9]>, Failure> {
        if self.eof {
            return Ok(None);
        }
        loop {
            if Instant::now() >= self.deadline {
                return Err(Failure::Deadline);
            }
            self.raw.clear();
            Read::by_ref(&mut self.input)
                .take(self.max_line as u64 + 1)
                .read_until(b'\n', &mut self.raw)
                .map_err(|_| Failure::Io)?;
            if self.raw.is_empty() {
                if !matches!(self.state, State::Outside) || self.faces == 0 {
                    return Err(Failure::Truncated);
                }
                self.eof = true;
                return Ok(None);
            }
            self.lines += 1;
            self.bytes += self.raw.len();
            if self.lines > self.max_lines {
                return Err(Failure::Lines);
            }
            if self.bytes > self.max_bytes {
                return Err(Failure::Bytes);
            }
            if self.raw.len() > self.max_line {
                return Err(Failure::LongLine);
            }
            if !self.raw.is_ascii() {
                return Err(Failure::Encoding);
            }
            let start = self
                .raw
                .iter()
                .position(|&b| !white(b))
                .unwrap_or(self.raw.len());
            let rest = &self.raw[start..];
            if rest.is_empty() || rest.starts_with(b"#") || rest.starts_with(b"//") {
                continue;
            }
            let mut fields: [&[u8]; 6] = [&[]; 6];
            let mut count = 0;
            for field in rest
                .split(|&b| white(b))
                .filter(|field| !field.is_empty())
                .take(fields.len())
            {
                fields[count] = field;
                count += 1;
            }
            let keyword = |word| fields[0].eq_ignore_ascii_case(word);
            match self.state {
                State::Outside => {
                    if self.ended {
                        return Err(Failure::AfterEnd);
                    }
                    if keyword(b"solid") {
                        continue;
                    }
                    if keyword(b"endsolid") {
                        self.ended = true;
                        continue;
                    }
                    if !keyword(b"facet") {
                        return Err(Failure::Token);
                    }
                    if count != 5 || !fields[1].eq_ignore_ascii_case(b"normal") {
                        return Err(Failure::Facet);
                    }
                    for token in &fields[2..5] {
                        number(token)?;
                    }
                    self.state = State::Facet;
                }
                State::Facet => {
                    if count != 2 || !keyword(b"outer") || !fields[1].eq_ignore_ascii_case(b"loop")
                    {
                        return Err(Failure::Outer);
                    }
                    self.state = State::Vertices(0);
                }
                State::Vertices(i) => {
                    if count != 4 || !keyword(b"vertex") {
                        return Err(Failure::Vertex);
                    }
                    for (dst, token) in self.triangle[3 * i..3 * i + 3]
                        .iter_mut()
                        .zip(&fields[1..4])
                    {
                        *dst = number(token)?;
                    }
                    self.state = if i == 2 {
                        State::EndLoop
                    } else {
                        State::Vertices(i + 1)
                    };
                }
                State::EndLoop => {
                    if count != 1 || !keyword(b"endloop") {
                        return Err(Failure::EndLoop);
                    }
                    self.state = State::EndFacet;
                }
                State::EndFacet => {
                    if count != 1 || !keyword(b"endfacet") {
                        return Err(Failure::EndFacet);
                    }
                    self.faces += 1;
                    if self.faces > self.max_faces {
                        return Err(Failure::Triangles);
                    }
                    self.state = State::Outside;
                    return Ok(Some(self.triangle));
                }
            }
        }
    }
}

impl Reader {
    /// A reader over `file` with the Python reader's limits and a deadline
    /// `remaining` from now; `None` when that deadline cannot be represented.
    pub fn open(
        file: File,
        max_line: usize,
        max_lines: usize,
        max_bytes: usize,
        max_faces: usize,
        remaining: Duration,
    ) -> Option<Reader> {
        let deadline = Instant::now().checked_add(remaining)?;
        Some(Reader {
            input: BufReader::with_capacity(256 * 1024, file),
            raw: Vec::new(),
            state: State::Outside,
            triangle: [0.0; 9],
            max_line,
            max_lines,
            max_bytes,
            max_faces,
            deadline,
            lines: 0,
            bytes: 0,
            faces: 0,
            ended: false,
            eof: false,
        })
    }

    /// Fill `out` with the next facets: the count written (0 at the end), or
    /// the negative failure code shared with the C ABI.
    pub fn read_into(&mut self, out: &mut [[f64; 9]]) -> isize {
        for (index, dst) in out.iter_mut().enumerate() {
            match self.next_facet() {
                Ok(Some(value)) => *dst = value,
                Ok(None) => return index as isize,
                Err(failure) => return failure as isize,
            }
        }
        out.len() as isize
    }
}

/// # Safety
/// The `fd` is an owned, valid descriptor. The caller transfers ownership.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_ascii_open(
    fd: i32,
    max_line: usize,
    max_lines: usize,
    max_bytes: usize,
    max_faces: usize,
    remaining_ns: u64,
) -> *mut Reader {
    let file = unsafe { File::from_raw_fd(fd) };
    match Reader::open(
        file,
        max_line,
        max_lines,
        max_bytes,
        max_faces,
        Duration::from_nanos(remaining_ns),
    ) {
        Some(reader) => Box::into_raw(Box::new(reader)),
        None => std::ptr::null_mut(),
    }
}

/// # Safety
/// One caller exclusively owns `reader` and a buffer of `capacity` facets.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_ascii_next(
    reader: *mut Reader,
    out: *mut [f64; 9],
    capacity: usize,
) -> isize {
    let reader = unsafe { &mut *reader };
    let out = unsafe { slice::from_raw_parts_mut(out, capacity) };
    reader.read_into(out)
}

/// # Safety
/// Release the reader exactly once, including its owned descriptor.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_ascii_close(reader: *mut Reader) {
    drop(unsafe { Box::from_raw(reader) });
}

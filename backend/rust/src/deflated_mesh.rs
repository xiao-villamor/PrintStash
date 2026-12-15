//! Decode one bounded raw DEFLATE member into reusable 3MF scan windows.
//! ZIP entry selection and validation of the local header stay with zipfile.

use flate2::{Crc, Decompress, FlushDecompress, Status};

pub(crate) const MAX_CHUNK: usize = 1024 * 1024;
const MAX_PART: usize = 512 * 1024 * 1024;

#[derive(Debug)]
pub struct InvalidPart;

pub struct Inflater {
    decoder: Decompress,
    packed: usize,
    raw: usize,
    expected_crc: u32,
    crc: Crc,
    buffer: Vec<u8>,
    filled: usize,
    done: bool,
}

impl Inflater {
    pub fn new(packed: usize, raw: usize, crc: u32, chunk: usize) -> Result<Self, InvalidPart> {
        if !(1..=MAX_PART).contains(&packed)
            || !(1..=MAX_PART).contains(&raw)
            || !(1..=MAX_CHUNK).contains(&chunk)
        {
            return Err(InvalidPart);
        }
        Ok(Self {
            decoder: Decompress::new(false),
            packed,
            raw,
            expected_crc: crc,
            crc: Crc::new(),
            // One spare byte distinguishes exact output from overflow when
            // the decoder still needs the end marker after the last byte.
            buffer: vec![0; chunk.min(raw) + 1],
            filled: 0,
            done: false,
        })
    }

    pub fn finished(&self) -> bool {
        self.done
    }

    /// Return the input consumed and at most one complete physical window.
    /// A caller may stop after one window. Never issue the last one before
    /// checking both sizes, the end marker and the CRC over the original XML.
    pub fn feed(&mut self, input: &[u8]) -> Result<(usize, Option<&[u8]>), InvalidPart> {
        let start = self.decoder.total_in() as usize;
        let before = self.decoder.total_out() as usize;
        if self.done
            || input.len() > MAX_CHUNK
            || start + input.len() > self.packed
            || before > self.raw
        {
            return Err(InvalidPart);
        }
        let size = self.buffer.len() - 1;
        let remaining = self.raw - before;
        let limit = if remaining <= size - self.filled {
            self.filled + remaining + 1
        } else {
            size
        };
        let status = self
            .decoder
            .decompress(
                input,
                &mut self.buffer[self.filled..limit],
                FlushDecompress::None,
            )
            .map_err(|_| InvalidPart)?;
        let consumed = self.decoder.total_in() as usize - start;
        let total = self.decoder.total_out() as usize;
        let produced = total - before;
        let end = status == Status::StreamEnd;
        if total > self.raw || (consumed == 0 && produced == 0 && !end) {
            return Err(InvalidPart);
        }
        self.filled += produced;
        if !end && (self.filled < size || total == self.raw) {
            return Ok((consumed, None));
        }
        let window = &self.buffer[..self.filled];
        self.crc.update(window);
        if end {
            if total != self.raw
                || start + consumed != self.packed
                || self.crc.sum() != self.expected_crc
            {
                return Err(InvalidPart);
            }
            self.done = true;
        }
        self.filled = 0;
        Ok((consumed, Some(window)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::{Compression, write::DeflateEncoder};
    use std::io::Write;

    fn encode(data: &[u8]) -> (Vec<u8>, u32) {
        let mut writer = DeflateEncoder::new(Vec::new(), Compression::fast());
        writer.write_all(data).unwrap();
        let mut crc = Crc::new();
        crc.update(data);
        (writer.finish().unwrap(), crc.sum())
    }

    fn collect(
        data: &[u8],
        raw: usize,
        crc: u32,
        chunk: usize,
        step: usize,
    ) -> Result<Vec<Vec<u8>>, InvalidPart> {
        let mut decoder = Inflater::new(data.len(), raw, crc, chunk)?;
        let mut result = Vec::new();
        let mut cursor = 0;
        while !decoder.finished() {
            let end = (cursor + step).min(data.len());
            let (used, window) = decoder.feed(&data[cursor..end])?;
            cursor += used;
            if let Some(bytes) = window {
                result.push(bytes.to_vec());
            }
        }
        assert_eq!(cursor, data.len());
        assert!(decoder.feed(&[]).is_err());
        Ok(result)
    }

    #[test]
    fn yields_bounded_windows_across_fragmented_deflate_input() {
        let raw = b"<triangle v1=\"1\"/>".repeat(256);
        let (packed, crc) = encode(&raw);
        for size in [1, 257, 1024, raw.len(), MAX_CHUNK] {
            for step in [1, 7, packed.len()] {
                let windows = collect(&packed, raw.len(), crc, size, step).unwrap();
                assert_eq!(windows, raw.chunks(size).collect::<Vec<_>>());
            }
        }
    }

    #[test]
    fn rejects_inconsistent_deflate_metadata() {
        let (mut data, crc) = encode(b"<model/>");
        for (size, check) in [(7, crc), (9, crc), (8, crc ^ 1)] {
            assert!(collect(&data, size, check, 8, 1).is_err());
        }
        assert!(collect(&[0xff], 8, crc, 8, 1).is_err());
        assert!(collect(&data[..data.len() - 1], 8, crc, 8, 1).is_err());
        data.push(0);
        assert!(collect(&data, 8, crc, 8, 1).is_err());
    }

    #[test]
    fn bounds_inflater_allocations_and_input() {
        for size in [0, MAX_PART + 1, usize::MAX] {
            assert!(Inflater::new(size, 1, 0, 1).is_err());
            assert!(Inflater::new(1, size, 0, 1).is_err());
        }
        for size in [0, MAX_CHUNK + 1] {
            assert!(Inflater::new(1, 1, 0, size).is_err());
        }
        let mut decoder = Inflater::new(10, 10, 0, 10).unwrap();
        assert!(decoder.feed(&[0; 11]).is_err());
        let mut decoder = Inflater::new(MAX_PART, MAX_PART, 0, 1).unwrap();
        assert!(decoder.feed(&vec![0; MAX_CHUNK + 1]).is_err());
    }
}

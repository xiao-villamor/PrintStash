//! The ZIP/OPC envelope: whole-directory limits, the root part, bounded reads.
//!
//! Untrusted directory records are admitted before their metadata is decoded.
//! Every inflated byte is counted against the declared size and the work budget.
//! The source is any seekable byte stream: a local file, or bytes already in
//! memory, so the reader needs no filesystem of its own.

use std::collections::HashMap;
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom};
use std::mem::size_of;

use zip::ZipReadOptions;
use zip::read::OwnedZipFileEntry;
use zip::unstable::read::ZipIterable;

use crate::contract::{
    self, Budget, MAX_ARCHIVE_BYTES, MAX_ARCHIVE_ENTRIES, MAX_COMPRESSION_RATIO,
    MAX_PASSES_PER_PART, MAX_RELATIONSHIP_BYTES,
};
use crate::control::{Charge, Control, Interruption};
use crate::error::{Reason, Result};
use crate::xml;

/// Bytes of the buffered reader over one inflating part.
const PART_BUFFER_BYTES: usize = 64 * 1024;

struct NamedEntry {
    name: String,
    file: OwnedZipFileEntry,
}

struct Directory<'c> {
    entries: HashMap<String, NamedEntry>,
    _charge: Charge<'c>,
}

impl<'c> Directory<'c> {
    fn read(source: &mut (impl Read + Seek), control: &'c Control) -> Result<Self> {
        let footer = reserve_directory_footer(source, control)?;
        let mut archive =
            ZipIterable::try_new(source, Default::default()).map_err(|_| Reason::Invalid3mf)?;
        drop(footer);
        let count = archive.len();
        if count > MAX_ARCHIVE_ENTRIES {
            return Err(Reason::ArchiveResourceLimit.into());
        }

        // Include spare hash buckets and their control bytes in the reservation.
        let mut retained = count * 2 * (size_of::<(String, NamedEntry)>() + 1);
        let mut charge = control.charge(retained)?;
        let mut entries = HashMap::with_capacity(count);
        let mut declared: u64 = 0;
        let files = archive.files().map_err(|_| Reason::Invalid3mf)?;
        let mut offset = files
            .reader_mut()
            .stream_position()
            .map_err(|_| Reason::Invalid3mf)?;
        while !files.is_empty() {
            control.tick()?;
            let (next, metadata) = directory_entry_size(files.reader_mut(), offset)?;
            retained = retained
                .checked_add(metadata)
                .ok_or(Interruption::MemoryLimit)?;
            charge.grow_to(retained)?;
            let file = files
                .next()
                .transpose()
                .map_err(|_| Reason::Invalid3mf)?
                .ok_or(Reason::Invalid3mf)?;
            offset = next;
            declared = declared.saturating_add(file.size());
            let name = file.name().map_err(|_| Reason::Invalid3mf)?.into_owned();
            let canonical = name.to_ascii_lowercase();
            if entries
                .insert(
                    canonical,
                    NamedEntry {
                        name,
                        file: file.into(),
                    },
                )
                .is_some()
            {
                return Err(Reason::DuplicateArchiveEntry.into());
            }
        }
        if declared > MAX_ARCHIVE_BYTES {
            return Err(Reason::ArchiveResourceLimit.into());
        }
        Ok(Self {
            entries,
            _charge: charge,
        })
    }

    fn entry(&self, name: &str) -> Option<&NamedEntry> {
        self.entries.get(&name.to_ascii_lowercase())
    }
}

/// Inflation accounting, kept apart from the reference-equivalent admission.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Inflation {
    /// Declared bytes of each distinct part read, as the reference charges them.
    pub logical_xml_bytes: u64,
    /// Bytes actually inflated across every pass, relationships included.
    pub inflated_bytes: u64,
    /// Part inflations, counting every pass.
    pub part_reads: u64,
}

pub struct Package<'c, R> {
    source: R,
    directory: Directory<'c>,
    root: String,
    charged: HashMap<String, u64>,
    budget: Budget,
    control: &'c Control,
    inflation: Inflation,
}

impl<'c, R: Read + Seek> Package<'c, R> {
    pub fn open(mut source: R, budget: Budget, control: &'c Control) -> Result<Self> {
        control.check()?;
        let directory = Directory::read(&mut source, control)?;
        let mut package = Self {
            source,
            directory,
            root: String::new(),
            charged: HashMap::new(),
            budget,
            control,
            inflation: Inflation::default(),
        };
        package.root = package.resolve_root()?;
        Ok(package)
    }

    pub fn root(&self) -> &str {
        &self.root
    }

    pub fn inflation(&self) -> Inflation {
        self.inflation
    }

    /// OPC compares ASCII part names without regard to case. Preserve the
    /// spelling in the ZIP as the stable identity exposed by the scene.
    pub fn part_name(&self, name: &str) -> Option<&str> {
        self.directory.entry(name).map(|part| part.name.as_str())
    }

    fn model_names(&self) -> Vec<&str> {
        let mut models: Vec<&str> = self
            .directory
            .entries
            .values()
            .map(|part| part.name.as_str())
            .filter(|name| name.to_lowercase().ends_with(".model"))
            .collect();
        models.sort_unstable();
        models
    }

    fn resolve_root(&mut self) -> Result<String> {
        if self
            .directory
            .entry(contract::PACKAGE_RELATIONSHIPS)
            .is_none()
        {
            // Packages without OPC relationships keep the conventional root.
            let models = self.model_names();
            let first = models.first().ok_or(Reason::EmptyScene)?;
            return Ok(models
                .iter()
                .find(|name| name.to_lowercase() == contract::CONVENTIONAL_ROOT)
                .unwrap_or(first)
                .to_string());
        }
        let targets =
            self.read_package_metadata(contract::PACKAGE_RELATIONSHIPS, xml::root_relationships)?;
        let [target] = targets.as_slice() else {
            return Err(Reason::Invalid3mfRelationship.into());
        };
        let Some(target) = target else {
            return Err(Reason::Invalid3mfRelationship.into());
        };
        if target.contains('\\') || target.contains(':') || has_parent_segment(target) {
            return Err(Reason::UnsafeResourcePath.into());
        }
        let main = self
            .part_name(target.trim_start_matches('/'))
            .ok_or(Reason::Invalid3mfRelationship)?
            .to_owned();
        if !self.is_start_model(&main)? {
            return Err(Reason::Invalid3mfRelationship.into());
        }
        Ok(main)
    }

    fn is_start_model(&mut self, name: &str) -> Result<bool> {
        // A linked part takes its type from OPC. Preserve the conventional
        // suffix only for older slicer packages missing the manifest.
        const TYPES: &str = "[Content_Types].xml";
        if self.directory.entry(TYPES).is_none() {
            return Ok(name.to_ascii_lowercase().ends_with(".model"));
        }
        self.read_package_metadata(TYPES, |payload, control| {
            xml::declares_model_content_type(payload, name, control)
        })
    }

    fn read_package_metadata<T>(
        &mut self,
        name: &str,
        parse: impl FnOnce(&[u8], &Control) -> Result<T>,
    ) -> Result<T> {
        let entry = &self
            .directory
            .entry(name)
            .ok_or(Reason::MissingResource)?
            .file;
        let size = entry.size();
        if size > MAX_RELATIONSHIP_BYTES || exceeds_ratio(size, entry.compressed_size()) {
            return Err(Reason::ArchiveResourceLimit.into());
        }
        let _charge = self.control.charge(size as usize)?;
        let file = entry
            .as_ref()
            .with_reader(&mut self.source, ZipReadOptions::default())
            .map_err(|_| Reason::Invalid3mf)?;
        let mut counted = Counted::new(file, size);
        let mut payload = Vec::new();
        counted
            .read_to_end(&mut payload)
            .map_err(|_| Reason::Invalid3mf)?;
        self.inflation.inflated_bytes += counted.count;
        if counted.overflowed || counted.count != size {
            return Err(Reason::InvalidArchive.into());
        }
        parse(&payload, self.control)
    }

    /// Stream one model part to `consume`, charging it to the work budget.
    ///
    /// The first read of a part is charged exactly as the reference charges it
    /// (declared size, once). Every later pass is physical work only, bounded
    /// to [`MAX_PASSES_PER_PART`] inflations per part.
    pub fn stream_part<T>(
        &mut self,
        name: &str,
        consume: impl FnOnce(&mut dyn BufRead) -> Result<T>,
    ) -> Result<T> {
        let entry = &self
            .directory
            .entry(name)
            .ok_or(Reason::MissingResource)?
            .file;
        let size = entry.size();
        let passes = self.charged.entry(name.to_owned()).or_insert(0);
        if *passes == 0 {
            self.inflation.logical_xml_bytes += size;
            if self.inflation.logical_xml_bytes > self.budget.max_xml_bytes()
                || exceeds_ratio(size, entry.compressed_size())
            {
                return Err(Reason::ArchiveResourceLimit.into());
            }
        }
        if *passes >= MAX_PASSES_PER_PART {
            return Err(Reason::ArchiveResourceLimit.into());
        }
        self.control.check()?;
        let _charge = self.control.charge(PART_BUFFER_BYTES)?;
        *passes += 1;
        self.inflation.part_reads += 1;
        let file = entry
            .as_ref()
            .with_reader(&mut self.source, ZipReadOptions::default())
            .map_err(|_| Reason::Invalid3mf)?;
        let mut reader = BufReader::with_capacity(PART_BUFFER_BYTES, Counted::new(file, size));
        let outcome = consume(&mut reader);
        let counted = reader.into_inner();
        self.inflation.inflated_bytes += counted.count;
        if counted.overflowed {
            return Err(Reason::InvalidArchive.into());
        }
        let value = outcome?;
        // Every consumer reads to the end, so a short part is a damaged entry.
        if counted.count != size {
            return Err(Reason::InvalidArchive.into());
        }
        Ok(value)
    }
}

fn exceeds_ratio(size: u64, compressed: u64) -> bool {
    size > compressed.max(1).saturating_mul(MAX_COMPRESSION_RATIO)
}

/// `PurePosixPath(target).parts` contains `..`.
pub fn has_parent_segment(target: &str) -> bool {
    target.split('/').any(|segment| segment == "..")
}

/// A reader that refuses to yield more than `limit` bytes.
struct Counted<R> {
    inner: R,
    limit: u64,
    count: u64,
    overflowed: bool,
}

impl<R> Counted<R> {
    fn new(inner: R, limit: u64) -> Self {
        Self {
            inner,
            limit,
            count: 0,
            overflowed: false,
        }
    }
}

impl<R: Read> Read for Counted<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        // Allow one byte past the limit to detect, never to keep, overflow.
        let room = (self.limit + 1).saturating_sub(self.count);
        if room == 0 {
            return Ok(0);
        }
        let window = buf.len().min(usize::try_from(room).unwrap_or(usize::MAX));
        let read = self.inner.read(&mut buf[..window])?;
        self.count += read as u64;
        if self.count > self.limit {
            self.overflowed = true;
            self.count = self.limit;
            return Err(io::Error::other("entry exceeds its declared size"));
        }
        Ok(read)
    }
}

/// Reserve for ZIP's footer search before it can read a ZIP64 extension.
fn reserve_directory_footer<'c>(
    source: &mut (impl Read + Seek),
    control: &'c Control,
) -> Result<Charge<'c>> {
    const EOCD: [u8; 4] = *b"PK\x05\x06";
    const ZIP64_LOCATOR: [u8; 4] = *b"PK\x06\x07";
    const LOCATOR_BYTES: usize = 20;
    const EOCD_BYTES: usize = 22;
    const ZIP64_RECORD_BYTES: u64 = 56;
    // Match the dependency's EOCD search window and include the locator
    // preceding each possible footer, even the oldest one in that window.
    const TAIL_BYTES: u64 = (LOCATOR_BYTES + EOCD_BYTES + 65_536) as u64;
    let length = source
        .seek(SeekFrom::End(0))
        .map_err(|_| Reason::Invalid3mf)?;
    let tail_length = length.min(TAIL_BYTES) as usize;
    let start = length - tail_length as u64;
    let mut charge = control.charge(tail_length)?;
    let mut tail = vec![0; tail_length];
    source
        .seek(SeekFrom::Start(start))
        .map_err(|_| Reason::Invalid3mf)?;
    source
        .read_exact(&mut tail)
        .map_err(|_| Reason::Invalid3mf)?;

    let mut extension = 0;
    for (at, window) in tail.windows(LOCATOR_BYTES + EOCD_BYTES).enumerate() {
        if window[..4] == ZIP64_LOCATOR && window[LOCATOR_BYTES..LOCATOR_BYTES + 4] == EOCD {
            let offset = u64::from_le_bytes(window[8..16].try_into().expect("locator width"));
            // ZIP may shift the recorded offset forward for a ZIP with a
            // preamble. Its record must still end at the locator, so using
            // the unshifted offset gives an upper bound on the extension.
            let locator = start + at as u64;
            let bound = locator
                .saturating_sub(offset)
                .saturating_sub(ZIP64_RECORD_BYTES);
            extension = extension.max(bound);
        }
    }
    let extension = usize::try_from(extension).map_err(|_| Interruption::MemoryLimit)?;
    charge.grow_to(
        tail_length
            .checked_add(extension)
            .ok_or(Interruption::MemoryLimit)?,
    )?;
    Ok(charge)
}

/// Find the next record and bound its variable-length metadata before ZIP
/// decodes it. ZIP owns the interpretation of the record and its extra fields.
fn directory_entry_size(source: &mut (impl Read + Seek), offset: u64) -> Result<(u64, usize)> {
    let invalid = |_| Reason::Invalid3mf;
    let mut header = [0; 46];
    source.seek(SeekFrom::Start(offset)).map_err(invalid)?;
    source.read_exact(&mut header).map_err(invalid)?;
    if header[..4] != *b"PK\x01\x02" {
        return Err(Reason::Invalid3mf.into());
    }
    let name = usize::from(u16::from_le_bytes([header[28], header[29]]));
    let extra = usize::from(u16::from_le_bytes([header[30], header[31]]));
    let comment = usize::from(u16::from_le_bytes([header[32], header[33]]));
    let next = offset
        .checked_add((header.len() + name + extra + comment) as u64)
        .ok_or(Reason::Invalid3mf)?;
    // Include raw, decoded and canonical names, lossy UTF-8 comments and
    // temporary copies. Each extra field takes at least four on-disk bytes.
    let metadata =
        8 * (name + extra + comment) + 3 * extra.div_ceil(4) * size_of::<zip::ExtraField>();
    Ok((next, metadata))
}

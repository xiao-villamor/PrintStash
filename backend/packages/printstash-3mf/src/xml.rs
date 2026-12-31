//! Incremental, namespace-resolving XML passes over bounded parts.
//!
//! No DTD is loaded and no entity beyond the five predefined ones is expanded;
//! a document type declaration is refused. Depth and token size are bounded
//! as the reference parser bounds them. Every event polls the operation's
//! [`Control`], and every retained byte (event buffer, index metadata, mesh
//! arrays) is charged to it before it is kept.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::io::{self, BufRead, Read};
use std::mem::size_of;

use quick_xml::escape::unescape;
use quick_xml::events::{BytesStart, Event};
use quick_xml::name::ResolveResult;
use quick_xml::{NsReader, XmlVersion};

use crate::contract::{
    CORE_NS, DEFAULT_UNIT, MAX_BUILD_ITEMS, MAX_INDEXED_OBJECTS, MAX_PENDING_REFERENCES,
    MAX_XML_DEPTH, MAX_XML_TOKEN_BYTES, MODEL_RELATIONSHIP, PRODUCTION_NS, RELATIONSHIPS_NS,
    unit_scale,
};
use crate::control::{Charge, Control};
use crate::error::{ReadError, Reason, Result};

/// One `<item>` or `<component>` as written, parsed later in reference order.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RawReference {
    pub objectid: Option<String>,
    pub path: Option<String>,
    pub transform: Option<String>,
    pub printable: Option<String>,
}

impl RawReference {
    /// Bytes this reference keeps alive, for the memory ledger.
    fn retained_bytes(&self) -> usize {
        let text = [&self.objectid, &self.path, &self.transform, &self.printable]
            .into_iter()
            .flatten()
            .map(String::capacity)
            .sum::<usize>();
        size_of::<Self>() + text
    }

    /// Whether the reference's `printable` filter keeps this build item.
    pub fn is_printable(&self) -> bool {
        matches!(self.printable.as_deref(), None | Some("1" | "true"))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ObjectKind {
    Model,
    SolidSupport,
    Support,
    Surface,
    Other,
}

impl ObjectKind {
    fn parse(value: &str) -> Option<Self> {
        match value {
            "model" => Some(Self::Model),
            "solidsupport" => Some(Self::SolidSupport),
            "support" => Some(Self::Support),
            "surface" => Some(Self::Surface),
            "other" => Some(Self::Other),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum IndexedObject {
    Mesh {
        kind: ObjectKind,
        vertices: usize,
        triangles: usize,
    },
    /// Children of every `<components>`; empty for an object with neither.
    Components {
        kind: ObjectKind,
        references: Vec<RawReference>,
    },
}

impl IndexedObject {
    pub fn kind(&self) -> ObjectKind {
        match self {
            Self::Mesh { kind, .. } | Self::Components { kind, .. } => *kind,
        }
    }
}

/// What the index pass learns about one model part.
#[derive(Debug, Clone, PartialEq)]
pub struct PartIndex {
    pub unit: f64,
    pub objects: HashMap<u32, IndexedObject>,
    /// Printable build items only, at most one past [`MAX_BUILD_ITEMS`].
    pub build: Vec<RawReference>,
}

/// Mesh arrays for one reached object, with deferred validation faults.
#[derive(Debug, Clone, PartialEq)]
pub struct Mesh {
    pub vertices: Vec<[f64; 3]>,
    pub triangles: Vec<[u32; 3]>,
    pub nonfinite: bool,
    pub invalid_indices: bool,
}

impl Mesh {
    /// `validate_mesh_arrays`, in the reference's order.
    pub fn validate(&self) -> Result<()> {
        if self.nonfinite {
            return Err(Reason::NonfiniteGeometry.into());
        }
        if self.invalid_indices {
            return Err(Reason::InvalidFaces.into());
        }
        if self.triangles.is_empty() {
            return Err(Reason::DegenerateSurface.into());
        }
        Ok(())
    }
}

const INVALID: ReadError = ReadError::Rejected(Reason::Invalid3mf);
const CONTENT_TYPES_NS: &str = "http://schemas.openxmlformats.org/package/2006/content-types";

/// The resolver returns the raw xmlns value, including character references.
fn resolved_uri(resolved: ResolveResult<'_>) -> Result<Option<Cow<'_, str>>> {
    match resolved {
        ResolveResult::Bound(namespace) => unescape(namespace.0).map(Some).map_err(|_| INVALID),
        ResolveResult::Unbound => Ok(None),
        ResolveResult::Unknown(_) => Err(INVALID),
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ElementNamespace {
    Core,
    Relationships,
    ContentTypes,
    Other,
}

impl ElementNamespace {
    fn resolve(resolved: ResolveResult<'_>) -> Result<Self> {
        // Most mesh events use the literal Core URI. Classify it while it is
        // borrowed from the XML resolver instead of retaining a copy per event.
        if matches!(&resolved, ResolveResult::Bound(namespace) if namespace.0 == CORE_NS) {
            return Ok(Self::Core);
        }
        Ok(match resolved_uri(resolved)?.as_deref() {
            Some(CORE_NS) => Self::Core,
            Some(RELATIONSHIPS_NS) => Self::Relationships,
            Some(CONTENT_TYPES_NS) => Self::ContentTypes,
            _ => Self::Other,
        })
    }
}

// The parser consumes delimiters as well as payload. A BOM and the longest
// markup delimiters still fit before the exact event-size check.
const XML_EVENT_BYTES: usize = MAX_XML_TOKEN_BYTES + 16;

struct EventInput<'c, R> {
    inner: R,
    consumed: usize,
    window: usize,
    buffer_charge: Charge<'c>,
    failure: Option<ReadError>,
}

impl<R: BufRead> Read for EventInput<'_, R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let available = self.fill_buf()?;
        let count = buf.len().min(available.len());
        buf[..count].copy_from_slice(&available[..count]);
        self.consume(count);
        Ok(count)
    }
}

impl<R: BufRead> BufRead for EventInput<'_, R> {
    fn fill_buf(&mut self) -> io::Result<&[u8]> {
        if self.consumed == self.window {
            if self.inner.fill_buf()?.is_empty() {
                return Ok(&[]);
            }
            if self.window == XML_EVENT_BYTES {
                return Err(io::Error::other("XML event exceeds the token limit"));
            }
            let next = (self.window * 2).clamp(64, XML_EVENT_BYTES);
            // Until the event returns, quick-xml owns the Vec borrow. Bound
            // its geometric growth and an old allocation during reallocation
            // before making the next slice visible to the parser.
            if let Err(error) = self.buffer_charge.grow_to(3 * next) {
                self.failure = Some(error);
                return Err(io::Error::other("XML event exceeds the memory budget"));
            }
            self.window = next;
        }
        let available = self.inner.fill_buf()?;
        Ok(&available[..available.len().min(self.window - self.consumed)])
    }

    fn consume(&mut self, count: usize) {
        self.consumed += count;
        self.inner.consume(count);
    }
}

/// A bounded, well-formedness-checking event loop shared by every pass.
///
/// The caller owns the event buffer, so attributes are read in place without
/// copying each element; its growth is charged here.
struct Events<'c, R: BufRead> {
    reader: NsReader<EventInput<'c, R>>,
    depth: usize,
    roots: usize,
    control: &'c Control,
}

enum Step<'a> {
    Open {
        namespace: ElementNamespace,
        start: BytesStart<'a>,
        empty: bool,
    },
    Close,
    Skip,
    Done,
}

impl<'c, R: BufRead> Events<'c, R> {
    fn new(input: R, control: &'c Control) -> Result<Self> {
        let mut reader = NsReader::from_reader(EventInput {
            inner: input,
            consumed: 0,
            window: 0,
            buffer_charge: control.charge(0)?,
            failure: None,
        });
        let config = reader.config_mut();
        config.check_end_names = true;
        config.expand_empty_elements = false;
        Ok(Self {
            reader,
            depth: 0,
            roots: 0,
            control,
        })
    }

    /// Read exactly one event; callers loop and skip [`Step::Skip`].
    fn next<'b>(&mut self, buffer: &'b mut Vec<u8>) -> Result<Step<'b>> {
        self.control.tick()?;
        let input = self.reader.get_mut();
        input.consumed = 0;
        input.window = buffer.capacity().min(XML_EVENT_BYTES);
        buffer.clear();
        let (resolved, event) = match self.reader.read_resolved_event_into(buffer) {
            Ok(event) => event,
            Err(_) => return Err(self.reader.get_mut().failure.take().unwrap_or(INVALID)),
        };
        let token = match &event {
            Event::Start(text) | Event::Empty(text) => text.len(),
            Event::Text(text) | Event::Comment(text) | Event::DocType(text) => text.len(),
            Event::CData(text) => text.len(),
            Event::PI(text) => text.len(),
            _ => 0,
        };
        if token > MAX_XML_TOKEN_BYTES {
            return Err(INVALID);
        }
        let namespace = ElementNamespace::resolve(resolved)?;
        match event {
            Event::Start(start) => {
                self.open()?;
                self.depth += 1;
                if self.depth > MAX_XML_DEPTH {
                    return Err(INVALID);
                }
                return Ok(Step::Open {
                    namespace,
                    start,
                    empty: false,
                });
            }
            Event::Empty(start) => {
                self.open()?;
                return Ok(Step::Open {
                    namespace,
                    start,
                    empty: true,
                });
            }
            Event::End(_) => {
                self.depth = self.depth.checked_sub(1).ok_or(INVALID)?;
                return Ok(Step::Close);
            }
            Event::DocType(_) => return Err(Reason::XmlDoctypeForbidden.into()),
            Event::Text(text) => {
                if self.depth == 0 && !text.bytes().all(|byte| byte.is_ascii_whitespace()) {
                    return Err(INVALID);
                }
            }
            Event::CData(_) | Event::GeneralRef(_) => {
                if self.depth == 0 {
                    return Err(INVALID);
                }
            }
            Event::Decl(declaration) => {
                let encoding = declaration.encoding().transpose().map_err(|_| INVALID)?;
                if encoding.is_some_and(|value| !value.eq_ignore_ascii_case("UTF-8")) {
                    return Err(INVALID);
                }
            }
            Event::Comment(_) | Event::PI(_) => {}
            Event::Eof => {
                if self.depth != 0 || self.roots != 1 {
                    return Err(INVALID);
                }
                return Ok(Step::Done);
            }
        }
        Ok(Step::Skip)
    }

    fn open(&mut self) -> Result<()> {
        if self.depth == 0 {
            self.roots += 1;
            if self.roots > 1 {
                return Err(INVALID);
            }
        }
        Ok(())
    }

    /// Unprefixed and namespaced attribute values, normalised as XML requires.
    fn attributes(
        &self,
        start: &BytesStart<'_>,
        mut accept: impl FnMut(Option<&str>, &str, &str) -> Result<()>,
    ) -> Result<()> {
        for attribute in start.attributes() {
            let attribute = attribute.map_err(|_| INVALID)?;
            let key = attribute.key;
            if key.as_ref() == "xmlns" || key.prefix().is_some_and(|p| p.as_ref() == "xmlns") {
                continue;
            }
            let (resolved, local) = self.reader.resolver().resolve_attribute(key);
            let namespace = resolved_uri(resolved)?;
            let value = attribute
                .normalized_value(XmlVersion::Implicit1_0)
                .map_err(|_| INVALID)?;
            accept(namespace.as_deref(), local.as_ref(), &value)?;
        }
        Ok(())
    }
}

fn is_core(namespace: ElementNamespace, start: &BytesStart<'_>, local: &str) -> bool {
    namespace == ElementNamespace::Core && start.local_name().as_ref() == local
}

/// XML 1.0 Name characters, excluding ':' as required by OPC's xs:ID.
fn xml_ncname(value: &str) -> bool {
    fn start(ch: char) -> bool {
        matches!(
            ch,
            'A'..='Z' | 'a'..='z' | '_' | '\u{C0}'..='\u{D6}' | '\u{D8}'..='\u{F6}'
                | '\u{F8}'..='\u{2FF}' | '\u{370}'..='\u{37D}' | '\u{37F}'..='\u{1FFF}'
                | '\u{200C}'..='\u{200D}' | '\u{2070}'..='\u{218F}' | '\u{2C00}'..='\u{2FEF}'
                | '\u{3001}'..='\u{D7FF}' | '\u{F900}'..='\u{FDCF}' | '\u{FDF0}'..='\u{FFFD}'
                | '\u{10000}'..='\u{EFFFF}'
        )
    }

    let mut characters = value.chars();
    characters.next().is_some_and(start)
        && characters.all(|ch| {
            start(ch)
                || matches!(ch, '-' | '.' | '0'..='9' | '\u{B7}' | '\u{300}'..='\u{36F}' | '\u{203F}'..='\u{2040}')
        })
}

/// Root package relationship targets of the 3D model type, `None` when the
/// relationship has no target. An external target is refused here.
pub fn root_relationships(payload: &[u8], control: &Control) -> Result<Vec<Option<String>>> {
    let mut events = Events::new(payload, control)?;
    let mut buffer = Vec::new();
    let mut targets = Vec::new();
    let mut ids = HashSet::new();
    let mut held = control.charge(0)?;
    let mut id_bytes = 0;
    loop {
        match events.next(&mut buffer)? {
            Step::Open {
                namespace,
                start,
                empty,
            } => {
                let depth = if empty {
                    events.depth + 1
                } else {
                    events.depth
                };
                if depth == 1
                    && (namespace != ElementNamespace::Relationships
                        || start.local_name().as_ref() != "Relationships")
                {
                    return Err(Reason::Invalid3mfRelationship.into());
                }
                if depth != 2
                    || namespace != ElementNamespace::Relationships
                    || start.local_name().as_ref() != "Relationship"
                {
                    continue;
                }
                let mut id = None;
                let mut kind = None;
                let mut mode = None;
                let mut target = None;
                events.attributes(&start, |namespace, name, value| {
                    if namespace.is_none() {
                        match name {
                            "Id" => {
                                id = Some(value.trim_matches([' ', '\t', '\r', '\n']).to_owned())
                            }
                            "Type" => kind = Some(value.to_owned()),
                            "TargetMode" => mode = Some(value.to_owned()),
                            "Target" => target = Some(value.to_owned()),
                            _ => {}
                        }
                    }
                    Ok(())
                })?;
                let id = id
                    .filter(|value| xml_ncname(value))
                    .ok_or(Reason::Invalid3mfRelationship)?;
                id_bytes += id.capacity() + size_of::<String>() * 2;
                held.grow_to(id_bytes)?;
                if !ids.insert(id) {
                    return Err(Reason::Invalid3mfRelationship.into());
                }
                if kind.as_deref() == Some(MODEL_RELATIONSHIP) {
                    if mode.as_deref().unwrap_or("Internal") != "Internal" {
                        return Err(Reason::Invalid3mfRelationship.into());
                    }
                    targets.push(target);
                }
            }
            Step::Close | Step::Skip => {}
            Step::Done => return Ok(targets),
        }
    }
}

/// Validate the manifest's declarations and resolve the two types needed to
/// open the package root. Overrides take precedence over defaults.
pub fn declares_model_content_type(payload: &[u8], part: &str, control: &Control) -> Result<bool> {
    const MODEL: &str = "application/vnd.ms-package.3dmanufacturing-3dmodel+xml";
    const RELS: &str = "application/vnd.openxmlformats-package.relationships+xml";
    const BAD_TYPE: Reason = Reason::Invalid3mfRelationship;
    let mut defaults = HashMap::new();
    let mut overrides = HashMap::new();
    let mut retained = control.charge(0)?;
    let mut bytes = 0usize;
    let mut events = Events::new(payload, control)?;
    let mut buffer = Vec::new();
    loop {
        match events.next(&mut buffer)? {
            Step::Open {
                namespace,
                start,
                empty,
            } => {
                let depth = events.depth + usize::from(empty);
                let local = start.local_name();
                let local = local.as_ref();
                if depth == 1 && (namespace != ElementNamespace::ContentTypes || local != "Types") {
                    return Err(BAD_TYPE.into());
                }
                if depth != 2 || namespace != ElementNamespace::ContentTypes {
                    continue;
                }
                let (key, table) = match local {
                    "Override" => ("PartName", &mut overrides),
                    "Default" => ("Extension", &mut defaults),
                    _ => return Err(BAD_TYPE.into()),
                };
                let mut name = None;
                let mut mime = None;
                events.attributes(&start, |namespace, field, value| {
                    if namespace.is_none() {
                        if field == key {
                            let value = match local {
                                "Override" => value.strip_prefix('/').ok_or(BAD_TYPE)?,
                                _ => value,
                            };
                            name = Some(value.to_ascii_lowercase());
                        } else if field == "ContentType" {
                            mime = Some(value.to_ascii_lowercase());
                        }
                    }
                    Ok(())
                })?;
                let name = name.filter(|name| !name.is_empty()).ok_or(BAD_TYPE)?;
                let mime = mime.filter(|mime| !mime.is_empty()).ok_or(BAD_TYPE)?;
                // Strings plus the entry and its share of the hash buckets.
                bytes += name.capacity() + mime.capacity() + 2 * size_of::<(String, String)>();
                retained.grow_to(bytes)?;
                if table.insert(name, mime).is_some() {
                    return Err(BAD_TYPE.into());
                }
            }
            Step::Close | Step::Skip => {}
            Step::Done => break,
        }
    }

    let content_type = |name: &str| {
        let name = name.to_ascii_lowercase();
        overrides
            .get(&name)
            .or_else(|| {
                let filename = name.rsplit('/').next()?;
                let (_, extension) = filename.rsplit_once('.')?;
                defaults.get(extension)
            })
            .map(String::as_str)
    };
    Ok(content_type(part) == Some(MODEL)
        && content_type(crate::contract::PACKAGE_RELATIONSHIPS) == Some(RELS))
}

/// `_object_id`: ASCII decimal in `1..=2**31-1`.
pub fn object_id(value: Option<&str>) -> Result<u32> {
    let value = value.ok_or(Reason::InvalidResourceId)?;
    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
        return Err(Reason::InvalidResourceId.into());
    }
    let digits = value.trim_start_matches('0');
    if digits.len() > 10 {
        return Err(Reason::InvalidResourceId.into());
    }
    let parsed: u64 = if digits.is_empty() {
        0
    } else {
        digits.parse().map_err(|_| Reason::InvalidResourceId)?
    };
    if !(1..=i32::MAX as u64).contains(&parsed) {
        return Err(Reason::InvalidResourceId.into());
    }
    Ok(parsed as u32)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Role {
    Root,
    Resources,
    Object,
    Mesh,
    Vertices,
    Triangles,
    Components,
    Build,
    Ignored,
}

/// A part's index and the tracked memory it keeps alive.
pub struct Indexed<'c> {
    pub index: PartIndex,
    _charge: Charge<'c>,
}

/// The index pass: units, capabilities, object kinds and counts, build items.
///
/// Mesh contents are counted, never converted. The whole part is scanned
/// before semantic checks so a malformed document is refused as such first.
/// Only as many objects, children and build items are kept as the reference's
/// own limits can reach, so a part of millions of empty elements stays small
/// and still fails exactly where the reference fails.
pub fn index_part<'c>(
    input: &mut dyn BufRead,
    indexed_total: &mut usize,
    control: &'c Control,
) -> Result<Indexed<'c>> {
    struct Pending {
        id: Option<String>,
        kind: Option<ObjectKind>,
        has_property_group: bool,
        has_property_index: bool,
        has_components: bool,
        mesh: Option<(usize, usize)>,
        components: Vec<RawReference>,
    }
    let keep_objects = (MAX_INDEXED_OBJECTS + 1).saturating_sub(*indexed_total);
    let mut events = Events::new(input, control)?;
    let mut retained = control.charge(0)?;
    let mut retained_bytes = 0usize;
    let mut keep = |bytes: usize| {
        retained_bytes = retained_bytes.saturating_add(bytes);
        retained.grow_to(retained_bytes)
    };
    let mut buffer = Vec::new();
    let mut stack: Vec<Role> = Vec::new();
    let mut root_is_model = false;
    let mut unit: Option<String> = None;
    let mut required: Option<String> = None;
    let mut declarations: HashMap<String, String> = HashMap::new();
    let mut resources_seen = false;
    let mut objects: Vec<Pending> = Vec::new();
    // The object being read, when it is one of those kept.
    let mut current: Option<usize> = None;
    let mut build: Vec<RawReference> = Vec::new();
    let mut object_has_mesh = false;
    loop {
        let step = events.next(&mut buffer)?;
        let (namespace, start, empty) = match step {
            Step::Open {
                namespace,
                start,
                empty,
            } => (namespace, start, empty),
            Step::Close => {
                stack.pop();
                continue;
            }
            Step::Skip => continue,
            Step::Done => break,
        };
        let parent = stack.last().copied();
        let role = match parent {
            None => {
                root_is_model = is_core(namespace, &start, "model");
                for attribute in start.attributes() {
                    let attribute = attribute.map_err(|_| INVALID)?;
                    let key = attribute.key;
                    if key.prefix().is_some_and(|p| p.as_ref() == "xmlns") {
                        let value = attribute
                            .normalized_value(XmlVersion::Implicit1_0)
                            .map_err(|_| INVALID)?;
                        declarations
                            .insert(key.local_name().as_ref().to_owned(), value.into_owned());
                    }
                }
                events.attributes(&start, |namespace, name, value| {
                    if namespace == Some("http://www.w3.org/XML/1998/namespace") && name != "lang" {
                        return Err(INVALID);
                    }
                    if namespace.is_none() {
                        match name {
                            "unit" => unit = Some(value.to_owned()),
                            "requiredextensions" => required = Some(value.to_owned()),
                            _ => {}
                        }
                    }
                    Ok(())
                })?;
                Role::Root
            }
            Some(Role::Root) if is_core(namespace, &start, "resources") && !resources_seen => {
                resources_seen = true;
                Role::Resources
            }
            Some(Role::Root) if is_core(namespace, &start, "build") => Role::Build,
            Some(Role::Resources) if is_core(namespace, &start, "object") => {
                object_has_mesh = false;
                current = None;
                if objects.len() < keep_objects {
                    let mut id = None;
                    let mut kind = Some(ObjectKind::Model);
                    let mut has_property_group = false;
                    let mut has_property_index = false;
                    events.attributes(&start, |namespace, name, value| {
                        if namespace.is_none() {
                            match name {
                                "id" => id = Some(value.to_owned()),
                                "type" => kind = ObjectKind::parse(value),
                                "pid" => has_property_group = true,
                                "pindex" => has_property_index = true,
                                _ => {}
                            }
                        }
                        Ok(())
                    })?;
                    keep(size_of::<Pending>() + id.as_ref().map_or(0, String::capacity))?;
                    objects.push(Pending {
                        id,
                        kind,
                        has_property_group,
                        has_property_index,
                        has_components: false,
                        mesh: None,
                        components: Vec::new(),
                    });
                    current = Some(objects.len() - 1);
                }
                Role::Object
            }
            Some(Role::Object) if is_core(namespace, &start, "mesh") && !object_has_mesh => {
                object_has_mesh = true;
                if let Some(at) = current {
                    objects[at].mesh = Some((0, 0));
                }
                Role::Mesh
            }
            Some(Role::Object) if is_core(namespace, &start, "components") => {
                if let Some(at) = current {
                    objects[at].has_components = true;
                }
                Role::Components
            }
            Some(Role::Mesh) if is_core(namespace, &start, "vertices") => Role::Vertices,
            Some(Role::Mesh) if is_core(namespace, &start, "triangles") => Role::Triangles,
            Some(Role::Vertices) if is_core(namespace, &start, "vertex") => {
                if let Some(counts) = current.and_then(|at| objects[at].mesh.as_mut()) {
                    counts.0 += 1;
                }
                Role::Ignored
            }
            Some(Role::Triangles) if is_core(namespace, &start, "triangle") => {
                if let Some(counts) = current.and_then(|at| objects[at].mesh.as_mut()) {
                    counts.1 += 1;
                }
                Role::Ignored
            }
            Some(Role::Components) if is_core(namespace, &start, "component") => {
                if let Some(at) = current {
                    // One past the pending limit already fails as the
                    // reference fails, whatever follows.
                    if objects[at].components.len() <= MAX_PENDING_REFERENCES {
                        let reference = reference(&events, &start)?;
                        keep(reference.retained_bytes())?;
                        objects[at].components.push(reference);
                    }
                }
                Role::Ignored
            }
            Some(Role::Build) if is_core(namespace, &start, "item") => {
                if build.len() <= MAX_BUILD_ITEMS {
                    let item = reference(&events, &start)?;
                    if item.is_printable() {
                        keep(item.retained_bytes())?;
                        build.push(item);
                    }
                }
                Role::Ignored
            }
            _ => Role::Ignored,
        };
        if !empty {
            stack.push(role);
        }
    }
    if !root_is_model {
        return Err(Reason::Invalid3mfModel.into());
    }
    // Prefixes are document-local; only the URI they resolve to identifies a
    // capability, so an unknown namespace bound to "p" is still unsupported.
    for prefix in required.as_deref().unwrap_or("").split_whitespace() {
        let namespace = declarations
            .get(prefix)
            .ok_or(Reason::InvalidRequiredExtension)?;
        if namespace != CORE_NS && namespace != PRODUCTION_NS {
            return Err(ReadError::UnsupportedCapability(namespace.clone()));
        }
    }
    let unit =
        unit_scale(unit.as_deref().unwrap_or(DEFAULT_UNIT)).ok_or(Reason::UnsupportedUnit)?;
    let mut indexed = HashMap::with_capacity(objects.len());
    for pending in objects {
        let id = object_id(pending.id.as_deref())?;
        if indexed.contains_key(&id) {
            return Err(Reason::DuplicateResource.into());
        }
        let kind = pending.kind.ok_or(INVALID)?;
        // A property index needs a group; components carry neither.
        if (pending.has_property_index && !pending.has_property_group)
            || (pending.has_property_group && pending.has_components)
        {
            return Err(INVALID);
        }
        let object = match pending.mesh {
            Some((vertices, triangles)) => IndexedObject::Mesh {
                kind,
                vertices,
                triangles,
            },
            None => IndexedObject::Components {
                kind,
                references: pending.components,
            },
        };
        indexed.insert(id, object);
        *indexed_total += 1;
        if *indexed_total > MAX_INDEXED_OBJECTS {
            return Err(Reason::SceneResourceLimit.into());
        }
    }
    Ok(Indexed {
        index: PartIndex {
            unit,
            objects: indexed,
            build,
        },
        _charge: retained,
    })
}

fn reference<R: BufRead>(events: &Events<'_, R>, start: &BytesStart<'_>) -> Result<RawReference> {
    let mut found = RawReference::default();
    events.attributes(start, |namespace, name, value| {
        match (namespace, name) {
            (None, "objectid") => found.objectid = Some(value.to_owned()),
            (None, "transform") => found.transform = Some(value.to_owned()),
            (None, "printable") => found.printable = Some(value.to_owned()),
            (Some(PRODUCTION_NS), "path") => found.path = Some(value.to_owned()),
            _ => {}
        }
        Ok(())
    })?;
    Ok(found)
}

/// Capacity reserved for one wanted mesh, from counts the budget admitted.
#[derive(Debug, Clone, Copy)]
pub struct Wanted {
    pub vertices: usize,
    pub triangles: usize,
}

impl Wanted {
    /// Bytes the loaded arrays occupy.
    pub fn bytes(self) -> Result<usize> {
        let vertices = crate::control::bytes_for::<[f64; 3]>(self.vertices)?;
        let triangles = crate::control::bytes_for::<[u32; 3]>(self.triangles)?;
        Ok(vertices.saturating_add(triangles))
    }
}

fn number(value: &str) -> Result<f64> {
    value.trim().parse::<f64>().map_err(|_| INVALID)
}

fn index(value: &str) -> Result<i64> {
    value.trim().parse::<i64>().map_err(|_| INVALID)
}

/// The geometry pass: convert only the reached meshes of one part, scaled by
/// the part's unit, straight from text to `f64`.
///
/// The caller has charged [`Wanted::bytes`] for every wanted mesh; arrays are
/// allocated once at that size and never grow past it.
pub fn load_meshes(
    input: &mut dyn BufRead,
    unit: f64,
    wanted: &HashMap<u32, Wanted>,
    control: &Control,
) -> Result<HashMap<u32, Mesh>> {
    let mut events = Events::new(input, control)?;
    let mut buffer = Vec::new();
    let mut stack: Vec<Role> = Vec::new();
    let mut resources_seen = false;
    let mut current: Option<(u32, Wanted)> = None;
    let mut object_has_mesh = false;
    let mut loaded: HashMap<u32, Mesh> = HashMap::with_capacity(wanted.len());
    loop {
        let (namespace, start, empty) = match events.next(&mut buffer)? {
            Step::Open {
                namespace,
                start,
                empty,
            } => (namespace, start, empty),
            Step::Close => {
                if stack.pop() == Some(Role::Object) {
                    current = None;
                }
                continue;
            }
            Step::Skip => continue,
            Step::Done => break,
        };
        let role = match stack.last().copied() {
            None => Role::Root,
            Some(Role::Root) if is_core(namespace, &start, "resources") && !resources_seen => {
                resources_seen = true;
                Role::Resources
            }
            Some(Role::Resources) if is_core(namespace, &start, "object") => {
                let mut id = None;
                events.attributes(&start, |namespace, name, value| {
                    if namespace.is_none() && name == "id" {
                        id = Some(value.to_owned());
                    }
                    Ok(())
                })?;
                let id = object_id(id.as_deref())?;
                current = wanted.get(&id).map(|capacity| (id, *capacity));
                object_has_mesh = false;
                Role::Object
            }
            Some(Role::Object) if is_core(namespace, &start, "mesh") && !object_has_mesh => {
                object_has_mesh = true;
                match current {
                    Some((id, capacity)) => {
                        loaded.insert(
                            id,
                            Mesh {
                                vertices: Vec::with_capacity(capacity.vertices),
                                triangles: Vec::with_capacity(capacity.triangles),
                                nonfinite: false,
                                invalid_indices: false,
                            },
                        );
                        Role::Mesh
                    }
                    None => Role::Ignored,
                }
            }
            Some(Role::Mesh) if is_core(namespace, &start, "vertices") => Role::Vertices,
            Some(Role::Mesh) if is_core(namespace, &start, "triangles") => Role::Triangles,
            Some(Role::Vertices) if is_core(namespace, &start, "vertex") => {
                let (id, capacity) = current.ok_or(INVALID)?;
                let mut point = [None::<f64>; 3];
                events.attributes(&start, |namespace, name, value| {
                    if namespace.is_none() {
                        let axis = match name {
                            "x" => 0,
                            "y" => 1,
                            "z" => 2,
                            _ => return Ok(()),
                        };
                        point[axis] = Some(number(value)?);
                    }
                    Ok(())
                })?;
                let mesh = loaded.get_mut(&id).ok_or(INVALID)?;
                let [Some(x), Some(y), Some(z)] = point else {
                    return Err(INVALID);
                };
                // The index pass counted this part's vertices; more now means
                // the part is not the one indexed.
                if mesh.vertices.len() == capacity.vertices {
                    return Err(INVALID);
                }
                let scaled = [x * unit, y * unit, z * unit];
                mesh.nonfinite |= !scaled.iter().all(|value| value.is_finite());
                mesh.vertices.push(scaled);
                Role::Ignored
            }
            Some(Role::Triangles) if is_core(namespace, &start, "triangle") => {
                let (id, capacity) = current.ok_or(INVALID)?;
                let mut corners = [None::<i64>; 3];
                events.attributes(&start, |namespace, name, value| {
                    if namespace.is_none() {
                        let corner = match name {
                            "v1" => 0,
                            "v2" => 1,
                            "v3" => 2,
                            _ => return Ok(()),
                        };
                        corners[corner] = Some(index(value)?);
                    }
                    Ok(())
                })?;
                let mesh = loaded.get_mut(&id).ok_or(INVALID)?;
                let [Some(a), Some(b), Some(c)] = corners else {
                    return Err(INVALID);
                };
                if mesh.triangles.len() == capacity.triangles {
                    return Err(INVALID);
                }
                mesh.invalid_indices |= a == b || b == c || a == c;
                let mut triangle = [0u32; 3];
                for (slot, value) in triangle.iter_mut().zip([a, b, c]) {
                    match u32::try_from(value) {
                        Ok(value) if (value as usize) < capacity.vertices => *slot = value,
                        _ => mesh.invalid_indices = true,
                    }
                }
                mesh.triangles.push(triangle);
                Role::Ignored
            }
            _ => Role::Ignored,
        };
        if !empty {
            stack.push(role);
        }
    }
    for (id, capacity) in wanted {
        let mesh = loaded.get(id).ok_or(INVALID)?;
        if mesh.vertices.len() != capacity.vertices || mesh.triangles.len() != capacity.triangles {
            return Err(INVALID);
        }
    }
    Ok(loaded)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn indexed_part(xml: &str, total: &mut usize) -> Result<PartIndex> {
        index_part(&mut xml.as_bytes(), total, &Control::unlimited()).map(|indexed| indexed.index)
    }

    fn part(body: &str) -> Result<PartIndex> {
        let xml = format!(
            r#"<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" {body}"#
        );
        indexed_part(&xml, &mut 0)
    }

    #[test]
    fn object_ids_follow_the_reference_domain() {
        assert_eq!(object_id(Some("007")), Ok(7));
        assert_eq!(object_id(Some("2147483647")), Ok(2_147_483_647));
        for refused in [
            None,
            Some(""),
            Some("0"),
            Some("-1"),
            Some("2147483648"),
            Some("1.0"),
            Some(" 1"),
        ] {
            assert_eq!(object_id(refused), Err(Reason::InvalidResourceId.into()));
        }
    }

    #[test]
    fn refuses_a_document_type_declaration() {
        let xml = r#"<!DOCTYPE model [<!ENTITY a "b">]><model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"/>"#;
        assert_eq!(
            indexed_part(xml, &mut 0),
            Err(Reason::XmlDoctypeForbidden.into())
        );
    }

    #[test]
    fn refuses_nesting_beyond_the_parser_depth() {
        let mut xml = String::from(
            r#"<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">"#,
        );
        xml.push_str(&"<a>".repeat(MAX_XML_DEPTH));
        xml.push_str(&"</a>".repeat(MAX_XML_DEPTH));
        xml.push_str("</model>");
        assert_eq!(indexed_part(&xml, &mut 0), Err(INVALID));
    }

    #[test]
    fn refuses_mismatched_end_tags() {
        assert_eq!(part("><resources></build></model>"), Err(INVALID));
    }

    #[test]
    fn refuses_an_undeclared_prefix() {
        assert_eq!(part(r#"><q:extra/></model>"#), Err(INVALID));
    }

    #[test]
    fn resolves_required_extensions_by_uri_not_prefix() {
        let renamed = part(
            r#"xmlns:zz="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="zz"/>"#,
        );
        assert!(renamed.is_ok());
        let unknown = part(r#"xmlns:p="urn:unknown" requiredextensions="p"/>"#);
        assert_eq!(
            unknown,
            Err(ReadError::UnsupportedCapability("urn:unknown".into()))
        );
        let missing = part(r#"requiredextensions="p"/>"#);
        assert_eq!(missing, Err(Reason::InvalidRequiredExtension.into()));
    }

    #[test]
    fn refuses_a_root_outside_the_core_namespace() {
        let xml = r#"<model xmlns="urn:other"/>"#;
        assert_eq!(
            indexed_part(xml, &mut 0),
            Err(Reason::Invalid3mfModel.into())
        );
    }

    #[test]
    fn counts_only_the_first_mesh_of_an_object() {
        let index = part(
            r#"><resources><object id="1"><mesh><vertices><vertex x="0" y="0" z="0"/></vertices></mesh><mesh><vertices><vertex/><vertex/></vertices></mesh></object></resources></model>"#,
        )
        .unwrap();
        assert_eq!(
            index.objects[&1],
            IndexedObject::Mesh {
                kind: ObjectKind::Model,
                vertices: 1,
                triangles: 0
            }
        );
    }

    #[test]
    fn indexes_only_the_first_resources_element() {
        let index = part(r#"><resources><object id="1"/></resources><resources><object id="1"/><object id="2"/></resources></model>"#).unwrap();
        assert_eq!(index.objects.len(), 1);
    }

    #[test]
    fn refuses_duplicate_object_ids() {
        assert_eq!(
            part(r#"><resources><object id="1"/><object id="01"/></resources></model>"#),
            Err(Reason::DuplicateResource.into())
        );
    }

    #[test]
    fn refuses_an_object_count_beyond_the_index_limit() {
        let mut total = MAX_INDEXED_OBJECTS;
        let xml = r#"<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1"/></resources></model>"#;
        assert_eq!(
            indexed_part(xml, &mut total),
            Err(Reason::SceneResourceLimit.into())
        );
    }

    #[test]
    fn refuses_a_vertex_without_a_coordinate() {
        let xml = r#"<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1"><mesh><vertices><vertex x="0" y="0"/></vertices></mesh></object></resources></model>"#;
        let wanted = HashMap::from([(
            1,
            Wanted {
                vertices: 1,
                triangles: 0,
            },
        )]);
        assert_eq!(
            load_meshes(&mut xml.as_bytes(), 1.0, &wanted, &Control::unlimited()),
            Err(INVALID)
        );
    }

    #[test]
    fn records_an_out_of_range_index_for_later_validation() {
        let xml = r#"<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1"><mesh><vertices><vertex x="0" y="0" z="0"/></vertices><triangles><triangle v1="0" v2="-1" v3="9"/></triangles></mesh></object></resources></model>"#;
        let wanted = HashMap::from([(
            1,
            Wanted {
                vertices: 1,
                triangles: 1,
            },
        )]);
        let meshes = load_meshes(&mut xml.as_bytes(), 1.0, &wanted, &Control::unlimited()).unwrap();
        assert_eq!(meshes[&1].validate(), Err(Reason::InvalidFaces.into()));
    }

    #[test]
    fn scales_vertices_by_the_part_unit() {
        let xml = r#"<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1"><mesh><vertices><vertex x="1" y="2" z="3"/></vertices><triangles><triangle v1="0" v2="0" v3="0"/></triangles></mesh></object></resources></model>"#;
        let wanted = HashMap::from([(
            1,
            Wanted {
                vertices: 1,
                triangles: 1,
            },
        )]);
        let meshes =
            load_meshes(&mut xml.as_bytes(), 25.4, &wanted, &Control::unlimited()).unwrap();
        assert_eq!(meshes[&1].vertices, vec![[25.4, 50.8, 76.19999999999999]]);
    }
}

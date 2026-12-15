//! A negative proof shared by 3MF admission, scene and plate readers.
//! The bounded ZIP reader remains responsible for checking CRC at EOF.

use memchr::{memchr_iter, memmem};

/// No structural start, namespace prefix or DTD can hide behind these two
/// literal starts. Inspect every `<`, even inside malformed attribute text.
/// Everything else stays with the original readers, including declarations.
pub fn triangle_count(window: &[u8]) -> Option<usize> {
    for index in memchr_iter(b'<', window) {
        let start = &window[index..];
        if !start.starts_with(b"<vertex ") && !start.starts_with(b"<triangle ") {
            return None;
        }
    }
    // Admission deliberately counts *all* occurrences, including stray text.
    Some(memmem::find_iter(window, b"triangle").count())
}

/// One physical read. The pending prefix is empty or starts at the last
/// '<' of the preceding read. A word can cross that byte boundary, but
/// never the next '<'. Only the split tag needs a temporary contiguous copy.
#[derive(Debug, PartialEq, Eq)]
pub enum Split {
    Continue,
    Window {
        end: usize,
        triangles: Option<usize>,
    },
}

pub fn split(prefix: &[u8], chunk: &[u8]) -> Split {
    let end = match memchr::memrchr(b'<', chunk) {
        Some(i) => i,
        None if prefix.is_empty() => chunk.len(),
        None => return Split::Continue,
    };
    let body = &chunk[..end];
    let triangles = if prefix.is_empty() {
        triangle_count(body)
    } else {
        let start = memchr::memchr(b'<', body).unwrap_or(body.len());
        let (fragment, rest) = body.split_at(start);
        let tag = [prefix, fragment].concat();
        triangle_count(&tag).and_then(|a| triangle_count(rest).map(|b| a + b))
    };
    Split::Window { end, triangles }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_the_split_tag_across_native_chunks() {
        for tag in [
            b"<vertex x='triangle'/>".as_slice(),
            b"<triangle v1='1'/>triangle",
            b"<vertex:model id='triangle'/>",
            b"<!DOCTYPE x>",
            b"<item objectid='1'/>",
        ] {
            for i in 1..=tag.len() {
                let (prefix, rest) = tag.split_at(i);
                let body = [rest, b"<triangle v2='2'/>"].concat();
                let chunk = [body.as_slice(), b"<unfinished"].concat();
                let whole = [prefix, &body].concat();
                assert_eq!(
                    split(prefix, &chunk),
                    Split::Window {
                        end: body.len(),
                        triangles: triangle_count(&whole),
                    }
                );
            }
        }
        assert_eq!(
            split(b"", b"triangle"),
            Split::Window {
                end: 8,
                triangles: Some(1)
            }
        );
    }

    #[test]
    fn retains_unfinished_text_until_the_next_delimiter() {
        assert_eq!(split(b"<tri", b"angle "), Split::Continue);
        assert_eq!(split(b"<triangle ", b"v1='1'/>"), Split::Continue);
        assert_eq!(
            split(b"<triangle v1='1'/>", b"<item"),
            Split::Window {
                end: 0,
                triangles: Some(1)
            }
        );
        assert_eq!(
            split(b"<!DOC", b"TYPE x><item"),
            Split::Window {
                end: 7,
                triangles: None
            }
        );
    }

    #[test]
    fn counts_all_triangle_words_in_mesh_runs() {
        for (window, expected) in [
            (b"".as_slice(), 0),
            (b"<vertex x='1'/>", 0),
            (b"triangletriangle<triangle v1='1'/>", 3),
            (b"<vertex text='triangle'/><triangle v1='0'/>", 2),
        ] {
            assert_eq!(triangle_count(window), Some(expected));
        }
    }

    #[test]
    fn defers_every_ambiguous_start_to_the_structural_reader() {
        for tail in [
            b"<".as_slice(),
            b"<triangle:model>",
            b"<vertex:item/>",
            b"<triangle x='<object id=1>'/>",
            b"<m:component/>",
            b"<!DOCTYPE",
            b"<!ENTITY",
            b"<build>",
            b"</triangles>",
        ] {
            let input = [b"<triangle v1='1'/>".as_slice(), tail].concat();
            assert_eq!(triangle_count(&input), None);
        }
    }
}

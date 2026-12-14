//! A negative proof shared by 3MF admission, scene and plate readers.
//! Only complete windows from the bounded ZIP reader reach this kernel.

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

#[cfg(test)]
mod tests {
    use super::*;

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

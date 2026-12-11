# Slicer project conversion corpus

The test geometry, paint markings, placements, names and settings are
self-authored for PrintStash and released under CC0-1.0. Each committed archive
was written by the named Linux slicer using `--export-3mf`. The inputs were a
14 × 12 × 8 mm cuboid and an authored fixture project with a rotated block, a
second plate, a smaller assembly component, two filament colors and
temperatures, per-object wall and extruder overrides, support/seam/color paint
attributes, and designer and license metadata. Custom G-code fields are empty
or use a PrintStash-authored fixture comment.

| Archive | Slicer that saved it | Input |
| --- | --- | --- |
| `orca-2.3.0.3mf` | OrcaSlicer 2.3.0, Ubuntu 24.04 | One cuboid with named machine, process and filament presets |
| `orca-2.3.2.3mf` | OrcaSlicer 2.3.2, Ubuntu 24.04 | One cuboid with named machine, process and filament presets |
| `orca-2.4.0.3mf` | OrcaSlicer 2.4.0 | Two-plate fixture project |
| `orca-2.5.3.3mf` | OrcaSlicer 2.5.3 | Two-plate fixture project |
| `bambu-02.09.02.65.3mf` | Bambu Studio 02.09.02.65, Ubuntu 24.04 | Two-plate fixture project |
| `orca-inherited-2.5.3.3mf` | OrcaSlicer 2.5.3 | Two-plate fixture with named process, printer and filament parent presets |
| `bambu-inherited-02.09.02.65.3mf` | Bambu Studio 02.09.02.65, Ubuntu 24.04 | Two-plate fixture with the same parent names |
| `orca-resaved-by-bambu.3mf` | Bambu Studio 02.09.02.65, Ubuntu 24.04 | Converted Orca 2.5.3 fixture. The Bambu writer retained the Orca tag. |
| `bambu-resaved-by-orca.3mf` | OrcaSlicer 2.5.3 | Converted Bambu Studio fixture. Orca wrote its own compatibility and application tags. |

For acceptance, the destination slicer loaded the converted project with
`--arrange 0 --orient 0 --info --export-settings <file.json> --export-3mf <file.3mf>`.
OrcaSlicer 2.5.3 additionally required `--allow-newer-file` for the
02.09.02.65 source stamp. Re-exported project metadata lets the tests check
writer identity separately from the converter's preservation of the original
source. A saved paint marking alone does not establish a sliced toolpath.

The inherited fixtures and their target loads used matching base printer and
process profiles installed in the extracted AppImages' preset directories. This
exercises named-parent resolution where the base presets are available. The
plain fixtures exercise loading without those installed parents.

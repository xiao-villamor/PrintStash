"""Native process preset shared by file and settings tests."""

import struct

PROCESS = {
    "layer_height": "0.2",
    "seam_position": "aligned",
    "wall_generator": "classic",
    "enable_arc_fitting": "1",
    "wall_loops": "2",
    "top_shell_layers": "5",
    "bottom_shell_layers": "3",
    "sparse_infill_density": "15%",
    "sparse_infill_pattern": "crosshatch",
    "initial_layer_speed": ["50", "50"],
    "outer_wall_speed": ["200", "350"],
    "inner_wall_speed": ["300", "400"],
    "sparse_infill_speed": ["270", "370"],
    "enable_support": "0",
    "support_type": "tree(auto)",
    "support_threshold_angle": "30",
    "brim_type": "auto_brim",
    "brim_width": "5",
    "skirt_loops": "0",
}


FACES = [(0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)]


def mesh(width=10, depth=20, height=30):
    vertices = [(0, 0, 0), (width, 0, 0), (0, depth, 0), (0, 0, height)]
    payload = b"".join(
        struct.pack("<12fH", 0, 0, 0, *vertices[i], *vertices[j], *vertices[k], 0)
        for i, j, k in FACES
    )
    return struct.pack("<80sI", b"solid tetrahedron", len(FACES)) + payload


def ascii_mesh():
    vertices = ["0 0 0", "1e1 0 0", "0 20 0", "0 0 30"]
    faces = "".join(
        f"facet normal 0 0 0\nouter loop\nvertex {vertices[i]}\nvertex {vertices[j]}\nvertex {vertices[k]}\nendloop\nendfacet\n"
        for i, j, k in FACES
    )
    return f"solid part\n{faces}endsolid part\n".encode()

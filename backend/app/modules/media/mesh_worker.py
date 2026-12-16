"""One mesh derivative in a disposable process; see `mesh_isolation`.

The parent supplies the whole request as one JSON argument and reads basic
output frames followed by a terminal frame from stdout. Anything a native loader prints must not corrupt that frame,
so stdout is pointed at the null device once the real pipe has been duplicated.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.modules.media.mesh_contracts import (
    PreparedThumbnailResult,
    ThumbnailRequest,
    ViewsRequest,
)
from app.modules.media.mesh_isolation import (
    THREE_MF_PREFLIGHT,
    read_spec,
    worker_appearance,
)
from app.modules.media.mesh_protocol import BasicOutput, FingerprintFinal, encode_frame
from app.modules.media.render_context import background_render_scope
from app.modules.media.three_mf_native import AdmittedPreflight
from app.modules.media.thumbnail_engine import ThumbnailEngine


def main(argv: list[str]) -> int:
    output = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())
    spec = read_spec(argv)
    request = ThumbnailRequest(
        path=Path(spec["path"]),
        file_type=spec["file_type"],
        width=spec["width"],
        height=spec["height"],
        include_geometry=spec["include_geometry"],
        include_thumbnail=spec["include_thumbnail"],
        check_embedded_3mf_preview=spec["check_embedded_3mf_preview"],
        include_fingerprint=spec["include_fingerprint"],
        triangle_cap=spec["triangle_cap"],
        output_format=spec["output_format"],
        reason=spec["reason"],
        views=None if spec["views"] is None else ViewsRequest(**spec["views"]),
    )
    # Only the supervisor writes this key, from its own admission scan; the
    # reader still checks the answer against the file before using it.
    admitted = (
        None
        if THREE_MF_PREFLIGHT not in spec
        else AdmittedPreflight.decode(spec[THREE_MF_PREFLIGHT])
    )
    sequence = 0

    def emit(basic: BasicOutput) -> None:
        nonlocal sequence
        output.write(encode_frame(basic, sequence=sequence))
        sequence += 1

    try:
        # This worker produces asynchronous Artifact outputs. Its Job priority
        # is retained for admission, but renders can share one GPU submission.
        with background_render_scope(), worker_appearance(spec):
            directory = spec.get("prepare_directory")
            generated = (
                ThumbnailEngine().prepare(
                    request,
                    Path(directory),
                    deadline=float(spec["prepare_deadline"]),
                    on_output=emit,
                    admitted_preflight=admitted,
                )
                if directory is not None
                else ThumbnailEngine().generate(
                    request, on_output=emit, admitted_preflight=admitted
                )
            )
            result = (
                generated.metadata
                if isinstance(generated, PreparedThumbnailResult)
                else generated
            )
        output.write(
            encode_frame(
                FingerprintFinal(
                    result.fingerprint_result,
                    result.phase_stats,
                    result.duration_ms,
                    result.peak_rss_bytes,
                    result.coverage,
                ),
                sequence=sequence,
            )
        )
    finally:
        output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

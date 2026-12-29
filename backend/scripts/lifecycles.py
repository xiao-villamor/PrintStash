"""Write the statecharts in docs/lifecycles.md from the code that enforces them.

uv run python -m scripts.lifecycles
"""

from pathlib import Path

from app.db.models import ArtifactUploadSession, InboxItem, PrintJob
from app.modules.ingestion.artifact_uploads.state import ARTIFACT_UPLOAD
from app.modules.ingestion.inbox.lifecycle import PENDING_IMPORT
from app.modules.printing.job_lifecycle import PRINT_JOB

GUIDE = Path(__file__).parents[2] / "docs" / "lifecycles.md"
CHARTS = {
    PrintJob: PRINT_JOB,
    InboxItem: PENDING_IMPORT,
    ArtifactUploadSession: ARTIFACT_UPLOAD,
}
INTRODUCTION = """\
# Lifecycles

Each diagram shows the states of one kind of record and what moves it between
them. PrintStash refuses to move a record along a step that its diagram lacks,
and a query that moves several at once names the states it starts from. The
diagrams come from the code: after changing a lifecycle, run
`uv run python -m scripts.lifecycles` in `backend/`.
"""


def guide() -> str:
    sections = [
        f"## {chart.name}\n\n```mermaid\n{chart.diagram()}```\n"
        for chart in CHARTS.values()
    ]
    return "\n".join([INTRODUCTION, *sections])


if __name__ == "__main__":
    GUIDE.write_text(guide(), encoding="utf-8")

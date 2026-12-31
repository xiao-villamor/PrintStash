# Build the checked-in provider testkit once; optional emulator services then
# run without pip/npm downloads at container startup.
FROM python:3.14.10-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /build
RUN python -m venv /opt/venv
COPY backend/packages/printstash-core/pyproject.toml ./pyproject.toml
COPY backend/packages/printstash-core/src/printstash_core ./src/printstash_core
RUN /opt/venv/bin/pip install --no-cache-dir ".[testkit,testkit-camera]"

WORKDIR /app
COPY backend/packages/printstash-core/src/printstash_core_testkit/ ./printstash_core_testkit/
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin testkit
USER testkit
RUN python -c "from printstash_core_testkit import mock_camera, mock_creality, mock_duet, mock_flashforge, mock_octoprint, mock_printer, mock_prusalink, mock_raise3d, mock_ultimaker"

CMD ["python", "-m", "printstash_core_testkit.mock_printer", "--host", "0.0.0.0", "--port", "7125"]

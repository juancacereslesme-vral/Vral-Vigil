FROM python:3.11-slim AS base

RUN apt-get update && apt-get install -y --no-install-recommends \
    clang llvm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY api/requirements.txt ./api-requirements.txt
COPY vigil/requirements.txt ./vigil-requirements.txt
RUN pip install --no-cache-dir -r api-requirements.txt -r vigil-requirements.txt pytest

COPY pytest.ini ./pytest.ini
COPY vralc/ ./vralc/
COPY api/   ./api/
COPY vigil/ ./vigil/

FROM base AS test
RUN pytest vralc/tests/ api/tests/ -v
RUN python3 vralc/tools/verify_axioms.py
RUN python3 vralc/tests/fuzz_parser.py --manual 500

FROM base AS runtime
RUN useradd -r -u 1001 -m appuser && chown -R appuser /app
USER appuser
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8080"]

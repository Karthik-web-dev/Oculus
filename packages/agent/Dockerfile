FROM mcr.microsoft.com/playwright/python:v1.63.0-noble
WORKDIR /workspace
ENV PIP_DEFAULT_TIMEOUT=600 PIP_RETRIES=8
COPY packages/shared /workspace/packages/shared
COPY packages/agent /workspace/packages/agent
COPY scripts/artifact_archive.py /workspace/scripts/artifact_archive.py
COPY alembic.ini /workspace/alembic.ini
RUN python -m pip install --no-cache-dir "setuptools>=68" wheel packaging && \
    python -m pip install --no-cache-dir --no-build-isolation \
      -e /workspace/packages/shared -e /workspace/packages/agent
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn oculus.api:app --host 0.0.0.0 --port 8000"]

# Candidate execution image for DuckDB tasks: the runtime the public contracts
# promise (Python 3.12, DuckDB 1.5.5, Bash) and nothing else. No task files are
# baked in; the harness bind-mounts the workspace and public inputs at run time.
FROM python:3.12-slim
# Build with --build-arg UID=$(id -u) so that files written to bind mounts belong to you.
ARG UID=20005
RUN pip install --no-cache-dir duckdb==1.5.5 && useradd -m -u ${UID} candidate
USER candidate
WORKDIR /workspace

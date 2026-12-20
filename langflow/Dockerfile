# Pinned by digest in the FROM line itself, not through an ARG, so Dependabot's
# docker updater can see and move it.
FROM docker.io/langflowai/langflow:1.14.1@sha256:dc6cfd3439a5996644bfccc0a4ef6cc14c6a1006378a8ebb6a6b4d3353ae1f33
COPY --chown=1000:1000 langflow/components /app/kionga-components
ENV LANGFLOW_COMPONENTS_PATH=/app/kionga-components
ENV LANGFLOW_AGENTIC_EXPERIENCE=false

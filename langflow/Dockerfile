# Pinned by digest in the FROM line itself, not through an ARG, so Dependabot's
# docker updater can see and move it.
FROM docker.io/langflowai/langflow:1.13.5@sha256:9d27b8a0020b9220185abf1d521213616d0aef8fae6cc79dafbcd0fa93fead9e
COPY --chown=1000:1000 langflow/components /app/kionga-components
ENV LANGFLOW_COMPONENTS_PATH=/app/kionga-components
ENV LANGFLOW_AGENTIC_EXPERIENCE=false

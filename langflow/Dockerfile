# Pinned by digest in the FROM line itself, not through an ARG, so Dependabot's
# docker updater can see and move it.
FROM docker.io/langflowai/langflow:1.13.0@sha256:ff2716e017f4a4bbb9e83556bf66c3d5d70a1d3eb7cffd893312600ba84e303f
COPY --chown=1000:1000 langflow/components /app/kionga-components
ENV LANGFLOW_COMPONENTS_PATH=/app/kionga-components
ENV LANGFLOW_AGENTIC_EXPERIENCE=false

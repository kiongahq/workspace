# Pinned by digest in the FROM line itself, not through an ARG, so Dependabot's
# docker updater can see and move it.
FROM docker.io/langflowai/langflow:1.13.4@sha256:f5a4fbf51ad51dfcc1f93b238ef58de6578daf64342c0270ebc09c24c50cf70e
COPY --chown=1000:1000 langflow/components /app/kionga-components
ENV LANGFLOW_COMPONENTS_PATH=/app/kionga-components
ENV LANGFLOW_AGENTIC_EXPERIENCE=false

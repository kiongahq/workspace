# Pinned by digest in the FROM line itself, not through an ARG, so Dependabot's
# docker updater can see and move it.
FROM docker.io/langflowai/langflow:1.14.0@sha256:2f1bea9dc34afd818bdbe7bf6eca8a1e528459ae0422e3369816108357dcf90b
COPY --chown=1000:1000 langflow/components /app/kionga-components
ENV LANGFLOW_COMPONENTS_PATH=/app/kionga-components
ENV LANGFLOW_AGENTIC_EXPERIENCE=false

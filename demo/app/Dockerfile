# demo-app: the one application the agents may act on.
#
# Phase 5: the SAME file builds every version. docker-compose.yml passes
# different build arguments, giving three local images:
#   synagents-demo-app:v1          APP_VERSION=v1
#   synagents-demo-app:v2          APP_VERSION=v2
#   synagents-demo-app:v3-broken   APP_VERSION=v3-broken  SIMULATED_FAULT=broken-health
#                                  (SIMULATED FAULT: its /health answers 503 on purpose)
FROM python:3.13-slim

ARG APP_VERSION=dev
ARG SIMULATED_FAULT=
ENV APP_VERSION=${APP_VERSION} \
    SIMULATED_FAULT=${SIMULATED_FAULT}
LABEL org.opencontainers.image.version=${APP_VERSION}

WORKDIR /app
COPY app.py .
# Run as a normal user, not root.
RUN useradd --create-home demo
USER demo
EXPOSE 8080
CMD ["python", "-u", "app.py"]

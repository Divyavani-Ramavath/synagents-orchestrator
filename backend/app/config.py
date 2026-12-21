"""Settings, read from environment variables so no code change is needed."""

import os

# Where Prometheus is listening. Docker Compose publishes it on this address.
# 127.0.0.1 is used rather than "localhost" because on Windows "localhost" may
# try IPv6 first, while the Compose port is published on IPv4.
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://127.0.0.1:9090")

# How long to wait for Prometheus before reporting a timeout.
PROMETHEUS_TIMEOUT_SECONDS = float(os.getenv("PROMETHEUS_TIMEOUT_SECONDS", "4"))

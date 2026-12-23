"""All PromQL queries, in one place.

PromQL basics needed to read this file:
  metric{label="x"}   select a metric, filtered by its labels
  rate(counter[30s])  per-second increase of an ever-growing counter,
                      averaged over the last 30 seconds
  topk(1, v)          keep only the largest series
  a and b             keep series of a that also exist in b
"""

# Only read metrics scraped from Node Exporter (job name in prometheus.yml).
JOB = 'job="node"'

# Real disk filesystems only. This skips memory-backed ones such as tmpfs.
DISK = f'{JOB}, fstype=~"ext[234]|xfs|btrfs|zfs|ntfs.*"'

# Real network cards only (Ethernet, Wi-Fi, mobile). This skips loopback and
# Docker's virtual interfaces, which would count the same traffic twice.
NIC = f'{JOB}, device=~"(eth|en|wl|ww).*"'

# 1 = the last scrape of Node Exporter worked, 0 = it failed.
EXPORTER_UP = f"max(up{{{JOB}}})"

# Labels of this metric hold the hostname and kernel version.
HOST_INFO = f"node_uname_info{{{JOB}}}"

# The machine may have several disks. We report on the largest one.
_LARGEST_DISK = f"topk(1, node_filesystem_size_bytes{{{DISK}}})"
_MEM_TOTAL = f"max(node_memory_MemTotal_bytes{{{JOB}}})"
_MEM_AVAILABLE = f"max(node_memory_MemAvailable_bytes{{{JOB}}})"


def history_queries(window_seconds: int) -> dict[str, str]:
    """Queries drawn as line charts. `window_seconds` is the rate() window."""
    w = f"{window_seconds}s"
    return {
        # The kernel counts the seconds each core spends idle. Usage is the rest.
        "cpu_percent": (
            f'100 * (1 - avg(rate(node_cpu_seconds_total{{{JOB}, mode="idle"}}[{w}])))'
        ),
        # "Available" already includes cache that Linux can free when needed.
        "memory_percent": f"100 * (1 - {_MEM_AVAILABLE} / {_MEM_TOTAL})",
        "disk_percent": (
            f"max((100 * (1 - node_filesystem_avail_bytes{{{DISK}}}"
            f" / node_filesystem_size_bytes{{{DISK}}})) and {_LARGEST_DISK})"
        ),
        "network_receive_bytes_per_second": (
            f"sum(rate(node_network_receive_bytes_total{{{NIC}}}[{w}]))"
        ),
        "network_transmit_bytes_per_second": (
            f"sum(rate(node_network_transmit_bytes_total{{{NIC}}}[{w}]))"
        ),
    }


def current_queries() -> dict[str, str]:
    """Queries for the live cards: the history queries plus absolute sizes."""
    return {
        **history_queries(window_seconds=30),
        "memory_used_bytes": f"{_MEM_TOTAL} - {_MEM_AVAILABLE}",
        "memory_total_bytes": _MEM_TOTAL,
        "disk_used_bytes": (
            f"max((node_filesystem_size_bytes{{{DISK}}}"
            f" - node_filesystem_avail_bytes{{{DISK}}}) and {_LARGEST_DISK})"
        ),
        "disk_total_bytes": f"max({_LARGEST_DISK})",
        "uptime_seconds": f"time() - max(node_boot_time_seconds{{{JOB}}})",
        # 1-minute load average: how many tasks wanted a CPU core, on average.
        "load_1m": f"max(node_load1{{{JOB}}})",
    }


# --- Phase 4: containers ---------------------------------------------------------
# The demo-app reads its OWN cgroup (the kernel's per-container accounting) and
# exports two numbers. Prometheus adds the label container="<name>" from
# prometheus.yml. CPU percent = CPU seconds used per second / cores allowed.
# The 15s window is short on purpose: 30s after a restart it contains only
# readings from AFTER the restart, so verification sees the new state.
def container_cpu(container: str | None = None) -> str:
    where = f'{{container="{container}"}}' if container else ""
    return (
        f"100 * rate(synagents_container_cpu_usage_seconds_total{where}[15s])"
        f" / synagents_container_cpu_limit_cores{where}"
    )


# --- Phase 5: is a deployed version really being scraped? ------------------------
# 1 = Prometheus's last scrape of that container's /metrics worked, 0 = it
# failed, no result = Prometheus does not know the target (see prometheus.yml).
def container_up(container: str) -> str:
    return f'up{{job="containers", container="{container}"}}'

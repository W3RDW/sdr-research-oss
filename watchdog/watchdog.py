"""Bounded recovery for capture Deployments with stalled sample heartbeats."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin

from kubernetes import client, config

NAMESPACE = os.environ.get("WATCHDOG_NAMESPACE", "sdr-research")
API_URL = os.environ.get(
    "WATCHDOG_API_URL",
    "http://sdr-viewer-api.sdr-research.svc.cluster.local:8000/api/v1/admin/radio-status",
)
STATE_CONFIGMAP = os.environ.get("WATCHDOG_STATE_CM", "sdr-watchdog-state")
CYCLE_SECONDS = int(os.environ.get("WATCHDOG_CYCLE_SECONDS", "60"))
ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
DRY_RUN = os.environ.get("WATCHDOG_DRY_RUN", "").lower() in ("1", "true", "yes")
RESTART_GRACE_SECONDS = int(os.environ.get("WATCHDOG_RESTART_GRACE_SECONDS", "600"))
REQUEST_TIMEOUT = 10
FRESH_SECONDS = 90  # Match the capture readiness probes.


@dataclass(frozen=True)
class Radio:
    name: str  # Preserve the existing ConfigMap keys.
    band: str
    deployment: str
    restart_after: int


# Spot-only decoders have no independent sample heartbeat. A quiet band or a
# disabled mode can go indefinitely without a recording or spot.
RADIOS = (
    Radio("airspy-2m", "2m", "unified-sdr", 1800),
    Radio("rtl-70cm", "70cm", "unified-sdr-70cm", 3600),
    Radio("rtl-hf", "hf-rtl", "unified-sdr-hf-rtl", 3600),
)


@dataclass(frozen=True)
class Heartbeat:
    seen: datetime
    age: int


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _load_kube() -> tuple[client.AppsV1Api, client.CoreV1Api]:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    return client.AppsV1Api(), client.CoreV1Api()


def _load_state(core: client.CoreV1Api) -> tuple[dict, str]:
    """Never interpret unreadable state as a fresh restart budget."""
    try:
        cm = core.read_namespaced_config_map(STATE_CONFIGMAP, NAMESPACE, _request_timeout=REQUEST_TIMEOUT)
    except client.ApiException as exc:
        if exc.status != 404:
            raise
        if DRY_RUN:
            return {}, ""
        body = client.V1ConfigMap(
            metadata=client.V1ObjectMeta(name=STATE_CONFIGMAP, namespace=NAMESPACE),
            data={"state.json": "{}"},
        )
        cm = core.create_namespaced_config_map(NAMESPACE, body, _request_timeout=REQUEST_TIMEOUT)
    state = json.loads(cm.data["state.json"])
    if not isinstance(state, dict) or not cm.metadata.resource_version:
        raise ValueError("Invalid watchdog state")
    return state, cm.metadata.resource_version


def _save_state(core: client.CoreV1Api, state: dict, version: str) -> None:
    # On conflict or timeout, abandon the cycle before issuing any rollout.
    body = {
        "metadata": {"resourceVersion": version},
        "data": {"state.json": json.dumps(state, sort_keys=True)},
    }
    core.patch_namespaced_config_map(STATE_CONFIGMAP, NAMESPACE, body, _request_timeout=REQUEST_TIMEOUT)


def _fetch_heartbeat(band: str) -> Heartbeat | None:
    # Keep the existing API URL setting, including any path prefix. The
    # radio-status aggregate measures traffic and cannot prove a stall.
    url = urljoin(API_URL.rstrip("/"), f"sdr-health?band={band}")
    try:
        with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT) as resp:
            row = json.load(resp)
        if not isinstance(row, dict) or row.get("band") != band or row.get("source") != "heartbeat":
            return None
        age = row.get("last_seen_seconds")
        if type(age) is not int or age < 0:
            return None
        fresh = row.get("status") == "ok" and row.get("healthy") is True and age < FRESH_SECONDS
        stale = row.get("status") == "stale" and row.get("healthy") is False and age >= 300
        if fresh or stale:
            seen = datetime.fromisoformat(row["last_seen_at"])
            if seen.year > 1970:  # Reject unset sample clocks (epoch zero).
                return Heartbeat(seen, age)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[watchdog] {band}: health unavailable ({type(exc).__name__})", flush=True)
    return None


def _rollout_restart(apps: client.AppsV1Api, deployment: str, version: str) -> None:
    # A concurrent scale-down or rollout must invalidate our decision.
    body = {
        "metadata": {"resourceVersion": version},
        "spec": {"template": {"metadata": {"annotations": {"sdr-watchdog/restartedAt": _now_iso()}}}},
    }
    apps.patch_namespaced_deployment(deployment, NAMESPACE, body, _request_timeout=REQUEST_TIMEOUT)
    print(f"[watchdog] rollout restarted deploy/{deployment}", flush=True)


def _send_alert(radio: Radio, beat: Heartbeat) -> None:
    summary = (
        f"{radio.name}: sample heartbeat still stale ({beat.age}s) after one "
        "restart attempt. Check the receiver, capture logs and shared storage."
    )
    print(f"[watchdog] {summary}", flush=True)
    if not ALERT_WEBHOOK_URL:
        return
    payload = {
        "summary": summary,
        "kind": "sdr-watchdog",
        "severity": "critical",
        "radio": radio.name,
        "deployment": radio.deployment,
        "last_seen_seconds": beat.age,
        "last_seen_at": beat.seen.isoformat(),
        "restart_attempts": 1,
        "ts": _now_iso(),
    }
    req = urllib.request.Request(
        ALERT_WEBHOOK_URL, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT):
        pass


def _stalled_pod(core: client.CoreV1Api, radio: Radio) -> bool:
    """Leave Pending, terminating and recently restarted containers to Kubernetes."""
    pods = core.list_namespaced_pod(
        NAMESPACE, label_selector=f"app={radio.deployment}", _request_timeout=REQUEST_TIMEOUT
    ).items
    if len(pods) != 1:
        return False
    pod = pods[0]
    if pod.metadata.deletion_timestamp or pod.status.phase != "Running":
        return False
    for container in pod.status.container_statuses or []:
        if container.name == radio.deployment and container.ready is False:
            running = container.state.running
            return bool(
                running
                and running.started_at
                and time.time() - running.started_at.timestamp() >= RESTART_GRACE_SECONDS
            )
    return False


def _recover(apps, core, radio: Radio, beat: Heartbeat, deployment, state: dict, version: str) -> None:
    """At most one persisted attempt per outage, including ambiguous PATCH results."""
    status = deployment.status
    if (
        not deployment.metadata.resource_version
        or status.observed_generation != deployment.metadata.generation
        or status.replicas != 1
        or status.updated_replicas != 1
        or status.ready_replicas
        or status.unavailable_replicas != 1
    ):
        return

    previous = state.get(radio.name, {"stage": "green", "action_count": 0})
    if previous["stage"] == "red":
        return
    now = time.time()
    if previous["stage"] == "orange" or previous["action_count"] > 0:
        if now - previous["last_action_ts"] < RESTART_GRACE_SECONDS or DRY_RUN:
            return
        state[radio.name] = dict(previous, stage="red", last_alert_ts=now)
        _save_state(core, state, version)
        _send_alert(radio, beat)
        return

    if previous["stage"] not in ("green", "yellow") or not _stalled_pod(core, radio):
        return
    if DRY_RUN:
        print(f"[watchdog] DRY_RUN: would restart deploy/{radio.deployment}", flush=True)
        return
    state[radio.name] = {"stage": "orange", "action_count": 1, "last_action_ts": now}
    _save_state(core, state, version)
    _rollout_restart(apps, radio.deployment, deployment.metadata.resource_version)


def _cycle(apps, core, previous: dict[str, Heartbeat]) -> dict[str, Heartbeat]:
    # Confirmation is deliberately process-local. A watchdog restart, failed
    # poll or missing band cannot bridge two observations into a decision.
    current = {}
    advancing = set()
    stalled = []
    for radio in RADIOS:
        beat = _fetch_heartbeat(radio.band)
        if beat is None:
            continue
        current[radio.band] = beat
        old = previous.get(radio.band)
        if old is None:
            continue
        if max(old.age, beat.age) < FRESH_SECONDS and beat.seen > old.seen:
            advancing.add(radio.name)
        elif beat.age > old.age >= radio.restart_after and beat.seen == old.seen:
            stalled.append(radio)

    if not advancing:
        return current  # No independent evidence that shared storage is progressing.

    state, version = _load_state(core)
    recovered = advancing.intersection(state)
    if recovered:
        for name in recovered:
            del state[name]
        if not DRY_RUN:
            _save_state(core, state, version)
        return current  # Re-read state before reserving another action.

    # Any other enabled capture must also be advancing. This prevents a
    # storage outage or incomplete API response from triggering mass restarts.
    if not stalled:
        return current
    candidates = []
    active_peer = False
    for radio in RADIOS:
        try:
            deployment = apps.read_namespaced_deployment(
                radio.deployment, NAMESPACE, _request_timeout=REQUEST_TIMEOUT
            )
        except client.ApiException as exc:
            if exc.status == 404:
                continue
            raise
        if deployment.spec.replicas == 0 or deployment.spec.paused or deployment.metadata.deletion_timestamp:
            continue
        if radio.name in advancing:
            active_peer = True
        else:
            candidates.append((radio, deployment))
    if active_peer and len(candidates) == 1:
        radio, deployment = candidates[0]
        if radio in stalled and deployment.spec.replicas == 1:
            _recover(apps, core, radio, current[radio.band], deployment, state, version)
    return current


def _heartbeat() -> None:
    try:
        with open("/tmp/watchdog_heartbeat", "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def main() -> int:
    print(f"[watchdog] starting; cycle={CYCLE_SECONDS}s dry_run={DRY_RUN}", flush=True)
    apps, core = _load_kube()
    previous = {}
    while True:
        _heartbeat()
        try:
            previous = _cycle(apps, core, previous)
        except Exception as exc:  # noqa: BLE001 - isolate failed cycles, including client transport errors
            previous = {}
            # Avoid logging response bodies, credentials or webhook URLs.
            print(
                f"[watchdog] cycle error: {type(exc).__name__} status={getattr(exc, 'status', None)}",
                flush=True,
            )
        time.sleep(CYCLE_SECONDS)


if __name__ == "__main__":
    sys.exit(main() or 0)

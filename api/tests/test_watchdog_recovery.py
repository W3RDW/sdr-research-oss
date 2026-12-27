"""Synthetic API, Kubernetes and clock. No cluster, network or SDK required."""

import importlib.util
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest


class ApiError(Exception):
    def __init__(self, status):
        self.status = status


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    client = NS(ApiException=ApiError, V1ObjectMeta=NS, V1ConfigMap=NS)
    monkeypatch.setitem(sys.modules, "kubernetes", NS(client=client, config=NS()))
    path = Path(__file__).resolve().parents[2] / "watchdog/watchdog.py"
    spec = importlib.util.spec_from_file_location("test_watchdog_service", path)
    w = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, w)
    spec.loader.exec_module(w)
    w.API_URL = "http://test.invalid/prefix/admin/radio-status"
    w.DRY_RUN = False
    w.ALERT_WEBHOOK_URL = ""
    w.RESTART_GRACE_SECONDS = 600
    w._send_alert = Mock()
    now = 1_800_000_000
    w.time = NS(time=Mock(return_value=now))
    apps, core = Mock(), Mock()
    cm = NS(metadata=NS(resource_version="cm1"), data={"state.json": "{}"})
    core.read_namespaced_config_map.return_value = cm

    def save(name, namespace, body, **kwargs):
        assert body["metadata"]["resourceVersion"] == cm.metadata.resource_version
        cm.data = body["data"]
        cm.metadata.resource_version += "x"

    core.patch_namespaced_config_map.side_effect = save
    deployments = {
        radio.deployment: NS(
            metadata=NS(generation=3, resource_version="d3", deletion_timestamp=None),
            spec=NS(replicas=1, paused=False),
            status=NS(
                observed_generation=3,
                replicas=1,
                updated_replicas=1,
                ready_replicas=None,
                unavailable_replicas=1,
            ),
        )
        for radio in w.RADIOS
    }
    apps.read_namespaced_deployment.side_effect = lambda name, *a, **kw: deployments[name]
    container = NS(
        name="unified-sdr",
        ready=False,
        state=NS(running=NS(started_at=datetime.fromtimestamp(now - 1200, timezone.utc))),
    )
    pod = NS(metadata=NS(deletion_timestamp=None), status=NS(phase="Running", container_statuses=[container]))
    core.list_namespaced_pod.return_value = NS(items=[pod])
    rows = {}
    stalled = {"2m"}

    def fetch(url, timeout):
        parsed = urlsplit(url)
        assert parsed.path == "/prefix/admin/sdr-health" and timeout == 10
        band = parse_qs(parsed.query)["band"][0]
        stopped = band in stalled
        ts = now - 4000 if stopped else w.time.time() - 5
        row = dict(
            band=band,
            source="heartbeat",
            last_seen_seconds=w.time.time() - ts,
            last_seen_at=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
            healthy=not stopped,
            status="stale" if stopped else "ok",
        )
        override = rows.get(band, {})
        if isinstance(override, Exception):
            raise override
        row.update(override)
        return io.BytesIO(json.dumps(row).encode())

    monkeypatch.setattr(w.urllib.request, "urlopen", fetch)
    previous = {}

    def poll(seconds=60, restart=False):
        nonlocal previous
        w.time.time.return_value += seconds
        previous = w._cycle(apps, core, {} if restart else previous)

    return NS(
        w=w,
        apps=apps,
        core=core,
        cm=cm,
        pod=pod,
        container=container,
        poll=poll,
        rows=rows,
        stalled=stalled,
        deployments=deployments,
        target=deployments["unified-sdr"],
        patches=apps.patch_namespaced_deployment,
        alert=w._send_alert,
    )


@pytest.mark.parametrize(
    "band,expected",
    [
        ("2m", "unified-sdr"),
        ("70cm", "unified-sdr-70cm"),
        ("hf-rtl", "unified-sdr-hf-rtl"),
    ],
)
def test_one_reserved_rollout_per_stall_then_one_alert(lab, band, expected):
    lab.stalled.clear()
    lab.stalled.add(band)
    lab.container.name = expected
    lab.poll()
    lab.patches.assert_not_called()
    lab.poll()
    lab.patches.assert_called_once()
    name, _, patch = lab.patches.call_args.args
    assert name == expected
    assert patch["metadata"] == {"resourceVersion": "d3"}
    assert set(patch["spec"]) == {"template"}
    assert "sdr-watchdog/restartedAt" in patch["spec"]["template"]["metadata"]["annotations"]
    assert lab.core.list_namespaced_pod.call_args.kwargs["label_selector"] == f"app={expected}"
    lab.poll(restart=True)
    lab.poll(539)
    lab.alert.assert_not_called()
    lab.poll()
    lab.poll(3600)
    lab.alert.assert_called_once()
    lab.patches.assert_called_once()


@pytest.mark.parametrize(
    "row",
    [
        TimeoutError(),
        {"source": "recording"},
        {"source": None},
        {"band": "all"},
        {"status": "storage_unavailable"},
        {"status": "pod_running"},
        {"status": "pod_ready"},
        {"status": "error"},
        {"healthy": True},
        {"last_seen_seconds": None},
        {"last_seen_seconds": -1},
        {"last_seen_seconds": "3600"},
        {"last_seen_at": "invalid"},
        {"last_seen_seconds": 500},
        {"last_seen_at": None},
        {"last_seen_at": "1970-01-01T00:00:00"},
    ],
)
def test_api_gaps_or_untrusted_evidence_break_confirmation(lab, row):
    lab.poll()
    lab.rows["2m"] = row
    lab.poll()
    lab.rows.clear()
    lab.poll()
    lab.patches.assert_not_called()
    lab.poll()
    lab.patches.assert_called_once()


def test_quiet_bands_without_recordings_or_spots_are_healthy(lab):
    lab.stalled.clear()
    for _ in range(4):
        lab.poll(3600)
    lab.apps.read_namespaced_deployment.assert_not_called()
    lab.patches.assert_not_called()
    lab.alert.assert_not_called()


@pytest.mark.parametrize("situation", ["all", "two", "partial", "cached", "disabled_peers"])
def test_shared_or_unknown_failure_never_restarts(lab, situation):
    if situation == "all":
        lab.stalled.update(["70cm", "hf-rtl"])
    elif situation == "two":
        lab.stalled.add("70cm")
    elif situation == "partial":
        lab.rows["70cm"] = TimeoutError()
    elif situation == "cached":
        lab.rows["70cm"] = {"last_seen_at": "2026-12-01T03:00:00"}
    else:
        lab.deployments["unified-sdr-70cm"].spec.replicas = 0
        lab.deployments["unified-sdr-hf-rtl"].spec.replicas = 0
    for _ in range(3):
        lab.poll()
    lab.patches.assert_not_called()
    lab.alert.assert_not_called()


@pytest.mark.parametrize(
    "condition",
    [
        "disabled",
        "paused",
        "deleting",
        "rolling",
        "ready",
        "pending",
        "starting",
        "terminating",
        "multiple",
    ],
)
def test_deployment_and_pod_guards(lab, condition):
    if condition == "disabled":
        lab.target.spec.replicas = 0
    elif condition == "paused":
        lab.target.spec.paused = True
    elif condition == "deleting":
        lab.target.metadata.deletion_timestamp = 1
    elif condition == "rolling":
        lab.target.status.observed_generation = 2
    elif condition == "ready":
        lab.target.status.ready_replicas = 1
    elif condition == "pending":
        lab.pod.status.phase = "Pending"
    elif condition == "starting":
        lab.container.state.running.started_at = datetime.fromtimestamp(lab.w.time.time(), timezone.utc)
    elif condition == "terminating":
        lab.pod.metadata.deletion_timestamp = 1
    else:
        lab.core.list_namespaced_pod.return_value.items *= 2
    lab.poll()
    lab.poll()
    lab.patches.assert_not_called()
    lab.alert.assert_not_called()
    lab.core.patch_namespaced_config_map.assert_not_called()


def test_disabled_during_outage_blocks_escalation(lab):
    lab.poll()
    lab.poll()
    lab.target.spec.replicas = 0
    lab.poll(3600)
    lab.patches.assert_called_once()
    lab.alert.assert_not_called()


def test_dry_run_never_creates_or_mutates_state(lab):
    lab.w.DRY_RUN = True
    lab.core.read_namespaced_config_map.side_effect = ApiError(404)
    lab.poll()
    lab.poll()
    lab.core.create_namespaced_config_map.assert_not_called()
    lab.core.patch_namespaced_config_map.assert_not_called()
    lab.patches.assert_not_called()
    lab.alert.assert_not_called()


def test_conflicting_state_blocks_rollout(lab):
    lab.core.patch_namespaced_config_map.side_effect = ApiError(409)
    lab.poll()
    with pytest.raises(ApiError):
        lab.poll()
    lab.patches.assert_not_called()


def test_corrupt_state_does_not_restore_budget(lab):
    lab.cm.data["state.json"] = "{"
    lab.poll()
    with pytest.raises(ValueError):
        lab.poll()
    lab.patches.assert_not_called()


def test_ambiguous_patch_and_api_restart_do_not_repeat_action(lab):
    lab.patches.side_effect = TimeoutError()
    lab.poll()
    with pytest.raises(TimeoutError):
        lab.poll()
    assert json.loads(lab.cm.data["state.json"])["airspy-2m"]["action_count"] == 1
    lab.rows["2m"] = {"source": None}
    lab.poll(restart=True)
    lab.rows.clear()
    lab.poll(600)
    lab.poll()
    lab.alert.assert_called_once()
    lab.patches.assert_called_once()


def test_only_advancing_samples_rearm_recovery(lab):
    lab.poll()
    lab.poll()
    lab.stalled.clear()
    lab.poll(700)
    lab.stalled.add("2m")
    lab.poll()
    lab.poll()
    lab.patches.assert_called_once()
    lab.stalled.clear()
    lab.poll()
    lab.poll()
    assert json.loads(lab.cm.data["state.json"]) == {}
    lab.stalled.add("2m")
    lab.poll(4000)
    lab.poll()
    assert lab.patches.call_count == 2


def test_frozen_age_is_cached_evidence(lab):
    lab.rows["2m"] = {"last_seen_seconds": 4000}
    lab.poll()
    lab.poll()
    lab.patches.assert_not_called()


def test_previous_version_restart_budget_survives_upgrade(lab):
    lab.cm.data["state.json"] = json.dumps(
        {
            "airspy-2m": {"stage": "orange", "action_count": 1, "last_action_ts": lab.w.time.time() - 720},
            "ft8-wspr": {"stage": "yellow", "action_count": 0},
        }
    )
    lab.poll()
    lab.poll()
    lab.patches.assert_not_called()
    lab.alert.assert_called_once()
    assert json.loads(lab.cm.data["state.json"])["ft8-wspr"]["stage"] == "yellow"


def test_disabled_peer_does_not_block_active_receiver(lab):
    lab.deployments["unified-sdr-hf-rtl"].spec.replicas = 0
    lab.rows["hf-rtl"] = {"source": "unknown"}
    lab.poll()
    lab.poll()
    lab.patches.assert_called_once()

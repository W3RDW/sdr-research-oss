# SDR watchdog

The watchdog runs as a single replica in the capture namespace. It polls
`/api/v1/admin/sdr-health?band=…` for each capture every minute. It uses only
responses with the requested band and `source: heartbeat`. Quiet bands can
go hours without a recording or a decoded spot. Neither gap causes a rollout.
Older APIs without the heartbeat marker leave automatic recovery inactive.

| Band | Deployment | Minimum sample age for a restart |
|---|---|---|
| 2m | `unified-sdr` | 30 min |
| 70cm | `unified-sdr-70cm` | 60 min |
| hf-rtl | `unified-sdr-hf-rtl` | 60 min |

These mappings assume one replica per capture, an `app` label equal to the
Deployment name, and a container of the same name. FT8/WSPR and other
decoders without a sample heartbeat rely on their own recovery mechanisms.
The watchdog never scales a workload or restarts the API.

## Recovery checks

1. Two consecutive polls must show the same stale sample timestamp with
   increasing age above the band's threshold. A missed poll, API restart with
   missing data, pod fallback, or recording fallback breaks confirmation.
2. At least one other enabled capture must be present. Every other enabled
   capture must show advancing samples less than 90 seconds old on both polls.
   This guards against a shared storage stall. A failure affecting just one
   capture's storage path can still look like a receiver failure.
3. The target must have one updated, unavailable replica and one running,
   unready capture container past startup grace. Paused, deleting and
   scaled-down Deployments are skipped. Kubernetes handles normal liveness
   failures, pending pods and container restarts first.
4. The watchdog reserves one attempt in its state ConfigMap before patching
   the Deployment template's `sdr-watchdog/restartedAt` annotation. Both
   writes include the resource version read during the decision. A conflict,
   timeout or watchdog crash can consume the attempt without a rollout.
   This prevents uncertain writes from triggering restart loops.
5. A confirmed stall on the unavailable Deployment after grace produces one
   alert attempt. Two advancing fresh samples clear the persisted attempt.
   Missing telemetry cannot clear it. Keep the state ConfigMap across
   watchdog upgrades and outside any reconciliation that resets its contents.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `WATCHDOG_NAMESPACE` | `sdr-research` | Namespace for captures and state. |
| `WATCHDOG_API_URL` | `http://sdr-viewer-api.sdr-research.svc.cluster.local:8000/api/v1/admin/radio-status` | Existing endpoint URL. The watchdog resolves the sibling `sdr-health` endpoint from it. |
| `WATCHDOG_STATE_CM` | `sdr-watchdog-state` | ConfigMap created on first use. |
| `WATCHDOG_CYCLE_SECONDS` | `60` | Delay between polls. Allow for the API health cache (15 seconds). |
| `WATCHDOG_RESTART_GRACE_SECONDS` | `600` | Minimum container uptime before rollout and wait before escalation. |
| `ALERT_WEBHOOK_URL` | empty | Optional critical alert webhook. Alerts are also logged. |
| `WATCHDOG_DRY_RUN` | empty | Set to `1`, `true` or `yes` to log proposed rollouts without cluster writes or webhooks. |

The service account needs namespaced `get` and `patch` on Deployments,
`list` on pods, and `get`, `create` and `patch` on ConfigMaps. The watchdog
does not need access to hardware or a shared storage mount.

## Build and test

From the repository root, run the synthetic tests with pytest and build
the image with Docker.

```sh
python -m pytest api/tests/test_watchdog_recovery.py
docker build -t sdr-research-watchdog watchdog
```

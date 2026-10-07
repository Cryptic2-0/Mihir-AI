# Stage deployment (py-image-analysis.api.stage.buildyn.com)

The service is built and deployed by [`../../Jenkinsfile`](../../Jenkinsfile)
(`fastapiJenkinsBuildPipelineGraviton`): an arm64 image into ECR
`uzi-py-image-analysis`, then a force-new-deployment of the `py-image-analysis`
service in `ecs-ssml-stage`. Settings come from config-manager at boot, chosen by
`APP_ENV=stage` which the pipeline bakes into the image — see
[`../../app/core/config_manager.py`](../../app/core/config_manager.py) and
[`../db_scripts/global_config.sql`](../db_scripts/global_config.sql).

## Health and readiness

The ALB target group must check a path this app actually serves, with the
container port:

| Setting | Value |
|---|---|
| Target group protocol / port | HTTP / **8000** (`EXPOSE 8000`, `APP_PORT=8000`) |
| Health check path | **`/v1/health`** |
| Success codes | 200 |
| Interval / timeout | 30s / 5s |
| Healthy / unhealthy threshold | 2 / 3 |

`/v1/health` is deliberately shallow — process liveness only, no database work —
and answers in about 0.1s. The alternatives and why they are wrong for a target
group:

- `/v1/ready` opens a record-database connection. Good for a readiness gate, but
  a transient database blip would then cycle every task in the service.
- `/health?deep=true` probes all three databases. It is a diagnostic for a human
  ("why is this screen empty"), not something to run every 30 seconds.
- `/` is **404** here — the app serves no root route. A target group pointed at
  `/` marks every task unhealthy, and ECS then replaces tasks in a loop whose
  symptom is a service that answers fast for a minute, then times out, forever.

## Task sizing

Measured against this stage corpus (256 vectors, 280 URL rows), under continuous
polling of `/progress/floor-readings`, `/rules/stages` and `/v1/health`:

```
rss  74 MB   steady
cpu  1-5%    roughly 0.2s of CPU per 10s of requests
```

So 512 CPU units / 1024 MB is comfortable, and the floor is memory rather than
CPU: the image carries numpy, pillow and matplotlib, ~95 MB resident before any
request. A 256 MB limit will OOM-kill the container, which looks exactly like the
health-check loop above.

The image runs **one uvicorn worker on purpose** — the ingest queue and the auto
watcher are singletons started from a request, and a second worker would run a
second copy of each.

## nginx sidecar

Responses carry `server: nginx`, so a sidecar fronts the app. Its config must
proxy **every** path to `127.0.0.1:8000`. A config copied from one of the Java
services points at 8080 and/or prefixes a context path, which produces the
confusing symptom of some paths answering while others hang.

Its `proxy_read_timeout` also decides what the browser sees when the app is slow:
nginx's own 504 page carries no CORS headers, so an upstream timeout reaches the
console as a CORS error rather than as a timeout. Keep the app's own timeouts
(`RECORD_DB_CONNECT_TIMEOUT`, `DB_CONNECT_TIMEOUT`, both 20s by default) below it
so the app answers with its own JSON error, which does carry CORS headers.

## Diagnosing a cycling service

`uptime` in `/v1/health` is the process's own, so polling it says whether the
task is being replaced — a number that resets is a restart, not slowness:

```bash
curl -s https://py-image-analysis.api.stage.buildyn.com/v1/health
```

```bash
aws ecs describe-services --cluster ecs-ssml-stage --services py-image-analysis \
  --region ap-south-1 --query 'services[].events[0:5].message'
```

```bash
aws ecs describe-tasks --cluster ecs-ssml-stage --region ap-south-1 \
  --tasks $(aws ecs list-tasks --cluster ecs-ssml-stage --service-name py-image-analysis \
            --region ap-south-1 --desired-status STOPPED --query 'taskArns[0]' --output text) \
  --query 'tasks[].{stopped:stoppedReason,containers:containers[].{name:name,exit:exitCode,reason:reason}}'
```

`stoppedReason` distinguishes the two causes that look identical from outside:
`OutOfMemoryError: Container killed due to memory usage` (raise the limit) versus
a task killed after failing its ELB health check (fix the path above).

### What it actually was, on 2026-10-07

```
stopped: "Task failed ELB health checks in (target-group .../ecs-py-image-analysis/...)"
container app: exit 143      <- SIGTERM: ECS killed it, it did not crash
```

The target group was checking a path this app answers 404 for, so every task was
replaced a couple of minutes after starting. From outside it read as "the API is
slow": `/v1/health` by hand answered in 0.1s, while the console saw 40-60s waits
and nginx 504s — and, because an nginx 504 page carries no CORS headers, the
browser reported it as a CORS failure. Nothing was wrong with the service.

Read the current check, then correct it:

```bash
TG=arn:aws:elasticloadbalancing:ap-south-1:334129856939:targetgroup/ecs-py-image-analysis/2ddd3e0287ab3d5a
aws elbv2 describe-target-groups --target-group-arns "$TG" --region ap-south-1 \
  --query 'TargetGroups[].{Port:Port,Path:HealthCheckPath,HCPort:HealthCheckPort,Interval:HealthCheckIntervalSeconds,Timeout:HealthCheckTimeoutSeconds,Unhealthy:UnhealthyThresholdCount,Matcher:Matcher}'
```

```bash
aws elbv2 modify-target-group --target-group-arn "$TG" --region ap-south-1 \
  --health-check-protocol HTTP --health-check-port traffic-port \
  --health-check-path /v1/health --matcher HttpCode=200 \
  --health-check-interval-seconds 30 --health-check-timeout-seconds 5 \
  --healthy-threshold-count 2 --unhealthy-threshold-count 3
```

A grace period so a cold boot is never the reason a task is killed:

```bash
aws ecs update-service --cluster ecs-ssml-stage --service py-image-analysis \
  --region ap-south-1 --health-check-grace-period-seconds 120
```

Then uptime in `/v1/health` should climb past a few minutes and keep climbing.

## Logging can hang the service, and polling is what triggers it

The task definition logs with Docker's **fluentd** driver
(`fluentd-address: 172.17.0.1:24224`), and that driver **blocks the container's
writes by default** when the collector is unreachable, slow, or its buffer is
full. Uvicorn writes one access-log line per request, so a screen that polls is
feeding that pipe continuously.

Measured locally, running the real app with a stdout nobody drains — the same
condition a dead fluentd creates:

```
with access logs:     1010 requests at 12-18ms, then the app HANGS at #1011
                      (~64 KB of log lines: exactly one pipe buffer)
with --no-access-log: 1600 requests, 0 failures, same blocked stdout
```

It does not crash or use CPU — it stops answering, which is indistinguishable
from "the API is slow" until the ELB health check kills it. Two fixes, and the
first is the important one:

1. **Never let logging block the app.** In the container definition's
   `logConfiguration.options`, add `"mode": "non-blocking"` and
   `"max-buffer-size": "4m"`. Docker then drops log lines under pressure instead
   of stalling the process. `"fluentd-async": "true"` additionally lets the
   driver buffer and reconnect rather than failing when the collector is absent.
2. **Write fewer lines.** The ALB and the nginx in front already log requests, so
   uvicorn's per-request line is mostly duplicate volume; `--no-access-log` on the
   uvicorn command removes it.

Also worth confirming the collector is actually there, since a missing one both
loses every log and stalls the container — on the ECS host:

```bash
ss -ltnp | grep 24224 || docker ps --filter name=fluent
```

## Two inert things in the task definition

Neither breaks anything today, but both read as if they do something:

- **`cpu: 0`** is no CPU reservation, so on a busy host this container competes
  with its neighbours for every cycle. Harmless while the host is idle; it is the
  first thing to suspect if latency correlates with other services' load.
- The **`app-config` volume** mounts the host's
  `/uzi/config/py-image-analysis/config/config.env` at `/config`, following the
  Java and Node services, whose entrypoints source it. **This image never reads
  `/config`** — its settings come from config-manager and the environment. If the
  intent is to inject configuration, that file is going nowhere; put the value in
  config-manager (`setup/db_scripts/global_config.sql`) instead.

## Running it locally against stage config

This reproduces the deployed configuration exactly — same config-manager, same
databases — which is how the numbers above were taken. It needs the private
network (`.prv.` hosts), and `SEED_SAMPLE_IMAGE=false` keeps a boot-time Gemini
call from being spent on a corpus that already holds the sample:

```bash
APP_ENV=stage SEED_SAMPLE_IMAGE=false python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

The `[kvstore]` block it prints at boot names every key and the scope it came
from, with credential-like values masked.

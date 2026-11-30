#!/usr/bin/env python3
"""Writes the bench dashboards (Grafana JSON) next to this file: python3 gen.py. Edit the panels here, not in the JSON.

Four dashboards, each piece of information on one of them only: ArmoniK (tasks, agents, control planes, nodes),
PostgreSQL (Aurora, RDS Proxy, the Npgsql pools of Core), SQS and S3. No query on the database: CloudWatch for the
AWS services, Prometheus for Core and Kubernetes. The __PLACEHOLDERS__ are replaced by templates/dashboards.yaml with
the values of the release (bench-monitoring.tf).
"""
import json
from pathlib import Path

OUT = Path(__file__).parent
PROM = {"type": "prometheus", "uid": "PBFA97CFB590B2093"}  # the chart's datasource (grafana-datasource-armonik)
CW = {"type": "cloudwatch", "uid": "cloudwatch"}
MIXED = {"type": "datasource", "uid": "-- Mixed --"}

NS = "__NAMESPACE__"
# The steps that a bench script writes as Grafana annotations (tag bench), shown as regions on every dashboard
STEPS = {"name": "Bench steps", "enable": True, "iconColor": "rgba(0, 150, 255, 0.6)",
         "datasource": {"type": "grafana", "uid": "-- Grafana --"},
         "target": {"type": "tags", "tags": ["bench"], "matchAny": True, "limit": 200}}


class Board:
    def __init__(self, uid, title, description, refresh="30s"):
        self.uid, self.title, self.description, self.refresh = uid, title, description, refresh
        self.panels, self.y, self.x, self.row_h, self.next_id = [], 0, 0, 0, 1
        self.templating, self.links = [], []

    def _place(self, w, h):
        if self.x + w > 24:
            self.x, self.y = 0, self.y + self.row_h
            self.row_h = 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def _id(self):
        self.next_id += 1
        return self.next_id

    def panel(self, kind, title, ds, targets, w=12, h=8, unit=None, description=None, options=None, field=None,
              overrides=None):
        # Every target carries its datasource: the panel takes the common one, or Mixed
        if ds is None:
            uids = {t["datasource"]["uid"] for t in targets}
            ds = targets[0]["datasource"] if len(uids) == 1 else MIXED
        p = {"type": kind, "title": title, "id": self._id(), "datasource": ds, "gridPos": self._place(w, h),
             "targets": [dict(t, refId=chr(65 + i), datasource=t.get("datasource", ds)) for i, t in enumerate(targets)],
             "fieldConfig": {"defaults": dict({"unit": unit} if unit else {}, **(field or {})),
                             "overrides": [{"matcher": {"id": "byName", "options": name},
                                            "properties": [{"id": k, "value": v} for k, v in props.items()]}
                                           for name, props in (overrides or {}).items()]},
             "options": options or {}}
        if description:
            p["description"] = description
        self.panels.append(p)

    def ts(self, title, targets, **kw):
        kw.setdefault("options", {"legend": {"displayMode": "list", "placement": "bottom"},
                                  "tooltip": {"mode": "multi"}})
        self.panel("timeseries", title, kw.pop("ds", None), targets, **kw)

    def stat(self, title, targets, **kw):
        self.panel("stat", title, kw.pop("ds", None), targets, w=kw.pop("w", 6), h=kw.pop("h", 4), **kw)

    def dump(self):
        return {"uid": self.uid, "title": self.title, "description": self.description, "tags": ["armonik", "bench"],
                "timezone": "utc", "schemaVersion": 39, "editable": True, "refresh": self.refresh,
                "time": {"from": "now-1h", "to": "now"}, "templating": {"list": self.templating},
                "annotations": {"list": [STEPS]}, "links": self.links, "panels": self.panels}


def prom(expr, legend="__auto"):
    return {"expr": expr, "legendFormat": legend, "range": True, "instant": False, "datasource": PROM}


# CloudWatch: SEARCH expressions in code mode, which read only the exact dimension set of the schema and match the
# queues of the stack by name token. One point per minute (the standard resolution of these services), so the Sum
# statistics divided by 60 are rates per second.
def cw(schema, metric, filters, stat="Average", label="", per_second=False, total=False, period=60):
    expr = f"SEARCH('{{{schema}}} MetricName=\"{metric}\" {filters}', '{stat}', {period})"
    if total:
        expr = f"SUM({expr})"
    if per_second:
        expr = f"{expr} / {period}"
    return {"queryMode": "Metrics", "metricQueryType": 0, "metricEditorMode": 1, "expression": expr, "id": "",
            "region": "default", "label": label, "datasource": CW}


# Aurora: the writer is instance 0 of the cluster (aurora module of ArmoniK.Infra, one instance in the bench)
def rds(metric, stat="Average", label=None, **kw):
    return cw("AWS/RDS,DBInstanceIdentifier", metric, 'DBInstanceIdentifier="__AURORA_INSTANCE__"', stat,
              label if label is not None else metric, **kw)


def proxy(metric, stat="Average", label=None, **kw):
    return cw("AWS/RDS,ProxyName", metric, 'ProxyName="__PROXY__"', stat, label if label is not None else metric, **kw)


# Core names the queue of a partition <prefix>-<partition>[-<priority>]: the prefix is a name token of every queue.
# Summed over the queues of the stack.
def sqs(metric, stat="Sum", label="", **kw):
    return cw("AWS/SQS,QueueName", metric, "QueueName=__QUEUE_PREFIX__", stat, label, total=True, **kw)


# S3 request metrics of the bucket of Core (aws_s3_bucket_metric of bench-monitoring.tf, filter EntireBucket)
def s3(metric, stat="Sum", label=None, **kw):
    return cw("AWS/S3,BucketName,FilterId", metric, 'BucketName="__BUCKET__" FilterId="EntireBucket"', stat,
              label if label is not None else metric, **kw)


# A plane label from the pod name: main and events control planes, agents of the compute plane
def plane(expr):
    return (f'label_replace(label_replace(label_replace({expr}, '
            f'"plane", "main", "pod", "armonik-control-plane-[a-z0-9]+-[a-z0-9]+"), '
            f'"plane", "events", "pod", "armonik-control-plane-events-.+"), '
            f'"plane", "agents", "pod", "armonik-compute-plane-.+")')


# Both control planes, without the metrics exporter and the pod deletion cost Deployments (one more name segment)
CPP = f'namespace="{NS}",pod=~"armonik-control-plane-(events-)?[a-z0-9]+-[a-z0-9]+"'
# The Core pods with an Npgsql pool: both control planes and the agents
CORE = f'namespace="{NS}",pod=~"armonik-control-plane-(events-)?[a-z0-9]+-[a-z0-9]+|armonik-compute-plane-.+"'
RIGHT = {"custom.axisPlacement": "right"}

# ---------------------------------------------------------------------------------------------------------------------
# ArmoniK: the screen to watch during a run. Does the completion follow the submission, does the queue stay flat,
# how long a task spends in each phase, do the control planes and the nodes keep up
# ---------------------------------------------------------------------------------------------------------------------
a = Board("armonik-bench-armonik", "Bench - ArmoniK",
          "Tasks of a partition, phases of a task in the agent, control planes and nodes. The managed services are in "
          "the PostgreSQL, SQS and S3 dashboards.")
# From the Deployments, which exist at 0 pod too, so that the variable is never empty
a.templating.append({"name": "partition", "label": "Partition", "type": "query", "datasource": PROM,
                     "query": {"query": f'label_values(kube_deployment_spec_replicas{{namespace="{NS}",deployment=~"armonik-compute-plane-.+"}}, deployment)',
                               "refId": "partition"},
                     "regex": "/armonik-compute-plane-(.+)/", "refresh": 2, "sort": 1,
                     "current": {"text": "htcmock", "value": "htcmock"}})
pods = f'sum(kube_deployment_status_replicas_available{{namespace="{NS}",deployment="armonik-compute-plane-$partition"}})'
# Recording rules of the chart (templates/prometheusrule.yaml), from the TaskHandler histograms of the agents
phase = 'armonik:task_phase_milliseconds_%s:rate1m{partition="$partition"%s}'
ended = f"sum({phase % ('count', ',phase=\"PostProcessing\"')})"
queued = 'sum({__name__="armonik_${partition}_tasks_queued"})'
dispatched = 'sum({__name__="armonik_${partition}_tasks_dispatched"})'
processing = 'sum({__name__="armonik_${partition}_tasks_processing"})'
workers = 'count(kube_node_labels{label_karpenter_sh_nodepool="workers"}) or vector(0)'

a.stat("Completed tasks/s", [prom(ended)], unit="reqps",
       description="Tasks through the post-processing of an agent of the partition")
a.stat("Waiting tasks", [prom(f"{queued} + {dispatched}")],
       description="Queued and dispatched (taken by an agent, not started): growing through a step, the platform does "
                   "not keep up")
a.stat("Busy agents", [prom(f"{processing} / {pods}")], unit="percentunit")
a.stat("Workers nodes", [prom(workers)])

a.ts("Submitted and completed tasks/s", [
    prom(ended, "completed"),
    sqs("NumberOfMessagesSent", label="submitted (SQS, 1 point/min)", per_second=True)], ds=MIXED, unit="reqps",
     description="Submitted: messages sent to the queues of the stack, one per task (CloudWatch, a few minutes late)")
a.ts("Tasks of the partition", [prom(queued, "queued"), prom(dispatched, "dispatched"),
                                prom(processing, "processing"), prom(pods, "agents")],
     description="Core metrics exporter. Processing at the agents line: every agent busy")
a.ts("Mean duration per phase (ms per task)", [prom(f"{phase % ('sum', '')} / {phase % ('count', '')}", "{{phase}}")],
     unit="ms", description="AcquireTask: from the message to the task acquired. ExecuteTask includes RequestExecution, "
                            "the worker's part. PostProcessing: results and subtasks created, task ended. DisposeAsync: "
                            "task released, message deleted")
post = phase % ("bucket", ',phase="PostProcessing"')
a.ts("Post-processing duration (ms)", [prom(f"histogram_quantile({x}, sum by (le) ({post}))", label)
                                       for x, label in [(0.5, "p50"), (0.95, "p95"), (0.99, "p99")]], unit="ms",
     description="Results and subtasks created in the database and the object storage, task ended. Interpolated in the "
                 "buckets of Core (5, 10, 25, 50, 75, 100, 250, 500, 750 ms, 1 s...)")

DEPLOYS = f'namespace="{NS}",deployment=~"armonik-control-plane(-events)?"'
CPU = f'{CPP},container="control-plane"'
a.ts("Control planes: replicas and CPU", [
    prom(f'sum by (deployment) (kube_deployment_status_replicas_available{{{DEPLOYS}}})', "{{deployment}} replicas"),
    prom(f'sum by (plane) ({plane(f"rate(container_cpu_usage_seconds_total{{{CPU}}}[1m])")}) / '
         f'sum by (plane) ({plane(f"kube_pod_container_resource_requests{{{CPU},resource=\"cpu\"}}")})', "{{plane}} CPU / request")],
     overrides={f"{pl} CPU / request": {"unit": "percentunit", **RIGHT} for pl in ["main", "events"]},
     description="The KEDA HPA adds a replica above 70 % of the request")
a.ts("Nodes by Karpenter pool", [prom(
    'count by (label_karpenter_sh_nodepool, label_karpenter_sh_capacity_type) (kube_node_labels{label_karpenter_sh_nodepool!=""})',
    "{{label_karpenter_sh_nodepool}} {{label_karpenter_sh_capacity_type}}")],
     description="A drop of the spot workers during a step: interruptions, the step is not valid")
a.ts("Restarts and OOM kills", [
    prom(f'sum by (container) (increase(kube_pod_container_status_restarts_total{{namespace="{NS}"}}[5m])) > 0', "{{container}} restarts"),
    prom(f'sum by (container) (kube_pod_container_status_last_terminated_reason{{namespace="{NS}",reason="OOMKilled"}}) > 0',
         "{{container}} OOM killed")],
     description="Containers of the namespace that restarted in the last 5 minutes. Empty is good")

# ---------------------------------------------------------------------------------------------------------------------
# PostgreSQL: Aurora and RDS Proxy as CloudWatch sees them, the Npgsql pools as Core sees them
# ---------------------------------------------------------------------------------------------------------------------
p = Board("armonik-bench-postgresql", "Bench - PostgreSQL",
          "Aurora writer and RDS Proxy (CloudWatch, 1 point per minute), Npgsql pools of Core (Prometheus). The most "
          "expensive statements: Database Insights, link at the top.")
p.links.append({"title": "Database Insights (top SQL, waits)", "type": "link", "targetBlank": True, "icon": "external link",
                "url": "https://__REGION__.console.aws.amazon.com/rds/home?region=__REGION__#database:id=__AURORA_INSTANCE__;is-cluster=false;tab=monitoring"})
p.ts("Capacity and CPU", [rds("ServerlessDatabaseCapacity", label="ACU"), rds("CPUUtilization", label="CPU %")],
     overrides={"CPU %": {"unit": "percent", **RIGHT}},
     description="Serverless v2: 1 ACU is about 2 GiB of memory with its CPU. CPU is a share of the current capacity: "
                 "high CPU at low ACU only means a scale-up is due")
p.ts("Database load (active sessions)", [rds("DBLoadCPU", label="on CPU"), rds("DBLoadNonCPU", label="waiting")],
     field={"custom": {"stacking": {"mode": "normal"}, "fillOpacity": 30}},
     description="Sessions running a statement. Waiting: locks, I/O, commits. Which statements and which waits: "
                 "Database Insights (link at the top)")
p.ts("Commits", [rds("CommitThroughput", label="commits/s"), rds("CommitLatency", label="latency")], w=8,
     unit="reqps", overrides={"latency": {"unit": "ms", **RIGHT}},
     description="Aurora commits on 4 of 6 copies of the storage, in 3 zones")
p.ts("RDS Proxy connections", [proxy("ClientConnections", label="clients (Core)"),
                               proxy("DatabaseConnections", label="to the database"),
                               proxy("DatabaseConnectionsCurrentlyBorrowed", label="in use"),
                               proxy("MaxDatabaseConnectionsAllowed", label="max")], w=8,
     description="In use at the max: the clients queue for a connection of the proxy (borrow latency)")
p.ts("RDS Proxy latency", [proxy("DatabaseConnectionsBorrowLatency", label="borrow"),
                           proxy("QueryDatabaseResponseLatency", label="query (database)")], w=8, unit="µs",
     description="Borrow: wait for a connection of the proxy. Query: response time of the database behind the proxy")
pool = plane(f"db_client_connections_usage{{{CORE},state=\"used\"}}")
pool_max = plane(f"db_client_connections_max{{{CORE}}}")
p.ts("Core pools: connections in use", [prom(f"sum by (plane) ({pool})", "{{plane}}"),
                                        prom(f"sum by (plane) ({pool_max})", "{{plane}} max")], w=8,
     description="Npgsql pools of Core. main and agents connect through the proxy, events to the writer. In use at the "
                 "max: the calls wait for a connection")
cmd = plane(f"rate(db_client_commands_duration_seconds_bucket{{{CORE}}}[1m])")
p.ts("Core commands: duration p95", [prom(f"histogram_quantile(0.95, sum by (le, plane) ({cmd}))", "{{plane}}")],
     w=8, unit="s", description="As Core sees them: the database time plus the network and, through the proxy, the proxy")
p.ts("Replication slots (GetEvents)", [rds("OldestReplicationSlotLag", label="oldest slot lag"),
                                       rds("TransactionLogsGeneration", label="WAL generated/s")], w=8, unit="bytes",
     overrides={"WAL generated/s": {"unit": "Bps", **RIGHT}},
     description="The lag must stay flat: a growing lag keeps WAL on the volume")

# ---------------------------------------------------------------------------------------------------------------------
# SQS and S3: CloudWatch, 1 point per minute, a few minutes late
# ---------------------------------------------------------------------------------------------------------------------
q = Board("armonik-bench-sqs", "Bench - SQS",
          "Queues of the partitions, summed (CloudWatch: 1 point per minute, a few minutes late).")
q.ts("Messages/s", [sqs("NumberOfMessagesSent", label="sent", per_second=True),
                    sqs("NumberOfMessagesReceived", label="received", per_second=True),
                    sqs("NumberOfMessagesDeleted", label="deleted", per_second=True)], unit="reqps",
     description="One message per task. Deleted: the task acknowledged. Received above deleted: messages received again "
                 "(released, or visibility timeout passed)")
q.ts("Messages in the queues", [sqs("ApproximateNumberOfMessagesVisible", "Maximum", "waiting"),
                                sqs("ApproximateNumberOfMessagesNotVisible", "Maximum", "held by an agent")],
     description="A standard queue holds at most 120,000 messages in flight")
q.ts("Oldest message age", [cw("AWS/SQS,QueueName", "ApproximateAgeOfOldestMessage", "QueueName=__QUEUE_PREFIX__",
                               "Maximum", "${PROP('Dim.QueueName')}")], unit="s",
     description="Growing steadily: the agents do not keep up with the submission")
q.ts("Empty receives/s", [sqs("NumberOfEmptyReceives", label="empty receives", per_second=True)], unit="reqps",
     description="Long polls that returned nothing: grows with the idle agents. Each one is a billed request")

s = Board("armonik-bench-s3", "Bench - S3",
          "Bucket of the payloads and results (S3 request metrics, CloudWatch: 1 point per minute, a few minutes late).")
s.ts("Requests/s by type", [s3(m, label=m.replace("Requests", ""), per_second=True)
                            for m in ["GetRequests", "PutRequests", "HeadRequests", "DeleteRequests", "ListRequests"]],
     unit="reqps", description="About 2 writes per task: its payload and its result")
s.ts("Latency", [s3("FirstByteLatency", "p50", "first byte p50"), s3("FirstByteLatency", "p99", "first byte p99"),
                 s3("TotalRequestLatency", "p50", "total p50"), s3("TotalRequestLatency", "p99", "total p99")],
     unit="ms", description="Measured by S3, without the network to the client")
s.ts("Errors/s", [s3("4xxErrors", label="4xx", per_second=True), s3("5xxErrors", label="5xx", per_second=True)],
     unit="reqps", description="5xx: mostly 503 SlowDown while S3 adapts to the load. 4xx: missing objects, denied access")
s.ts("Bytes/s", [s3("BytesDownloaded", label="read", per_second=True),
                 s3("BytesUploaded", label="written", per_second=True)], unit="Bps")

for path in OUT.glob("*.json"):
    path.unlink()
for b, name in [(a, "bench-armonik"), (p, "bench-postgresql"), (q, "bench-sqs"), (s, "bench-s3")]:
    (OUT / f"{name}.json").write_text(json.dumps(b.dump(), indent=2) + "\n")
    print(name, len(b.panels), "panels")

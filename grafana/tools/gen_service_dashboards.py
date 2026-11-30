#!/usr/bin/env python3
"""Sinh dashboard Grafana "chi tiết" cho từng service (grafana/provisioning/dashboards/<service>-dashboard.json)
và nối phần tài nguyên / log vào cuối dashboard Crawler.

Mỗi service chỉ có các nhóm panel ứng với thành phần nó thật sự dùng (xem PROFILES). Metric đã đối chiếu với
/actuator/prometheus thật của từng service. Sửa PROFILES rồi chạy lại:

    python3 infras-deployment/grafana/tools/gen_service_dashboards.py

Không sửa tay các file JSON sinh ra (sẽ bị ghi đè), trừ phần nghiệp vụ đầu dashboard Crawler.
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "provisioning" / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}

# http:  "mvc" (theo endpoint) | "gateway" (theo route) | "eureka" (heartbeat/đăng ký) | None (không phục vụ HTTP)
# mq:    "publish" | "consume" | None
# cdc: pipeline Debezium Postgres → Elasticsearch của Sync (metric sync_*, xem SyncMetrics ở Jobbeacon-sync).
# parent: nối các nhóm của service này vào cuối dashboard của service cha (tiêu đề nhóm có tiền tố tên service).
# Các cờ còn lại: db (HikariCP), repo (Spring Data repository), scheduled (@Scheduled), sse (kết nối SSE)
PROFILES = {
    "backend": dict(title="Backend", http="mvc", db=True, repo=True, mq="publish", scheduled=True),
    "gateway": dict(title="Gateway", http="gateway"),
    "discovery": dict(title="Discovery", http="eureka"),
    # Notification: service riêng (cổng 8084, DB job_notification), nhận sự kiện từ backend qua RabbitMQ.
    "notification": dict(title="Notification", http="mvc", db=True, repo=True, mq="consume", scheduled=True, sse=True,
                         sse_uri="/api/v1/me/notifications/stream"),
    # DB pool của Sync chỉ dùng khi rebuild index; lúc stream Debezium tự kết nối Postgres nên không có metric Hikari.
    "sync": dict(title="Sync", http=None, cdc=True),
    "recommendation": dict(title="Recommendation", http="mvc", db=True, repo=True, scheduled=True),
    # Crawler: chỉ sinh phần tài nguyên / log để nối vào dashboard Crawler sẵn có.
    "crawler": dict(title="Crawler", http=None, db=True, repo=True, mq="publish", overview=False),
}

STAT = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
        "colorMode": "background", "graphMode": "area", "textMode": "value", "justifyMode": "center"}
STAT_PLAIN = {**STAT, "colorMode": "none"}
BAR = {"displayMode": "gradient", "orientation": "horizontal", "showUnfilled": True,
       "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
LOGS = {"showTime": True, "showLabels": False, "showCommonLabels": False, "wrapLogMessage": True,
        "prettifyLogMessage": False, "enableLogDetails": True, "sortOrder": "Descending", "dedupStrategy": "none"}


def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}


class Board:
    def __init__(self):
        self.panels = []
        self.y = 0
        self.x = 0
        self.row_h = 0

    def row(self, title):
        self.newline()
        self.panels.append({"type": "row", "title": title, "collapsed": False, "panels": [],
                            "gridPos": {"h": 1, "w": 24, "x": 0, "y": self.y}})
        self.y += 1

    def newline(self):
        self.y += self.row_h
        self.x = 0
        self.row_h = 0

    def panel(self, kind, title, w, h, targets, unit=None, desc=None, options=None, field=None, ds=PROM):
        if self.x + w > 24:
            self.newline()
        p = {"type": kind, "title": title, "gridPos": {"h": h, "w": w, "x": self.x, "y": self.y},
             "datasource": ds, "targets": targets,
             "fieldConfig": {"defaults": dict(field or {}), "overrides": []}, "options": options or {}}
        if unit:
            p["fieldConfig"]["defaults"]["unit"] = unit
        if desc:
            p["description"] = desc
        self.panels.append(p)
        self.x += w
        self.row_h = max(self.row_h, h)


def tgt(expr, legend=None, ref="A", ds=PROM, **extra):
    t = {"datasource": ds, "expr": expr, "refId": ref}
    if legend:
        t["legendFormat"] = legend
    t.update(extra)
    return t


def refs(*items):
    return [tgt(e, l, ref=chr(65 + i)) for i, (e, l) in enumerate(items)]


def build(service, prof):
    b = Board()
    prefix = f'{prof["title"]} · ' if prof.get("parent") else ""
    S = f'job="{service}"'
    http = prof.get("http")
    if http == "gateway":
        # Gateway chỉ chuyển tiếp nên http_server_requests có uri="UNKNOWN"; dùng metric theo route.
        M, SEL, ST, BY, LEG, NOUN, MTH = ("spring_cloud_gateway_requests_seconds", S, "httpStatusCode", "routeId",
                                          "{{routeId}}", "Route", "httpMethod")
    else:
        M, SEL, ST, BY, LEG, NOUN, MTH = ("http_server_requests_seconds", f'{S},uri!~".*actuator.*"', "status",
                                          "method, uri", "{{method}} {{uri}}", "Endpoint", "method")
    TOP = f'{SEL},{MTH}!="OPTIONS"'  # bảng top bỏ preflight CORS

    # ---- Tổng quan
    if prof.get("overview", True):
        b.row(prefix + "Tổng quan")
        b.panel("stat", "Trạng thái", 4, 4, [tgt(f'max(up{{{S}}})')], options=STAT, field={
            "mappings": [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                                       "1": {"text": "UP", "color": "green"}}},
                         {"type": "special", "options": {"match": "null",
                                                         "result": {"text": "Không có dữ liệu", "color": "orange"}}}],
            "thresholds": thresholds(("red", None), ("green", 1))})
        b.panel("stat", "Uptime", 4, 4, [tgt(f'max(process_uptime_seconds{{{S}}})')], "s",
                "Thời gian từ lần khởi động gần nhất. Tụt về 0 nghĩa là service vừa restart.",
                options=STAT_PLAIN, field={"decimals": 0})
        if http in ("mvc", "gateway"):
            b.panel("stat", "Request/s", 4, 4, [tgt(f'sum(rate({M}_count{{{SEL}}}[5m])) or vector(0)')], "reqps",
                    options=STAT_PLAIN)
            b.panel("stat", "Lỗi 5xx (5 phút)", 4, 4, [tgt(
                f'100 * (sum(rate({M}_count{{{SEL},{ST}=~"5.."}}[5m])) or vector(0))'
                f' / clamp_min(sum(rate({M}_count{{{SEL}}}[5m])), 0.001)')], "percent", options=STAT,
                field={"decimals": 1, "thresholds": thresholds(("green", None), ("orange", 1), ("red", 5))})
            b.panel("stat", "Độ trễ p95", 4, 4, [tgt(f'histogram_quantile(0.95, sum by (le) (rate({M}_bucket{{{SEL}}}[5m])))')],
                    "s", "Có số liệu sau khi service chạy bản có bật percentiles-histogram.", options=STAT,
                    field={"decimals": 2, "thresholds": thresholds(("green", None), ("orange", 0.5), ("red", 2))})
        else:
            b.panel("stat", "CPU", 4, 4, [tgt(f'100 * max(process_cpu_usage{{{S}}})')], "percent", options=STAT,
                    field={"decimals": 0, "thresholds": thresholds(("green", None), ("orange", 70), ("red", 90))})
            b.panel("stat", "Log ERROR (5 phút)", 4, 4,
                    [tgt(f'sum(increase(logback_events_total{{{S},level="error"}}[5m])) or vector(0)')], "short",
                    options=STAT, field={"decimals": 0, "thresholds": thresholds(("green", None), ("orange", 1), ("red", 10))})
            b.panel("stat", "Thread", 4, 4, [tgt(f'max(jvm_threads_live_threads{{{S}}})')], "short", options=STAT_PLAIN)
        b.panel("stat", "Heap đang dùng", 4, 4, [tgt(
            f'100 * sum(jvm_memory_used_bytes{{{S},area="heap"}}) / sum(jvm_memory_max_bytes{{{S},area="heap"}} > 0)')],
            "percent", options=STAT,
            field={"decimals": 0, "thresholds": thresholds(("green", None), ("orange", 75), ("red", 90))})

    # ---- Đồng bộ CDC (Sync)
    if prof.get("cdc"):
        b.row(prefix + "Đồng bộ Postgres → Elasticsearch")
        b.panel("stat", "CDC", 6, 4, [tgt(f'max(sync_cdc_running{{{S}}})')], options=STAT, field={
            "mappings": [{"type": "value", "options": {"0": {"text": "Đang dừng / retry", "color": "red"},
                                                       "1": {"text": "Đang stream", "color": "green"}}}],
            "thresholds": thresholds(("red", None), ("green", 1))})
        b.panel("stat", "Độ trễ đồng bộ", 6, 4, [tgt(f'time() - max(sync_cdc_last_source_timestamp_seconds{{{S}}} > 0)')],
                "s", "Từ lúc thay đổi được commit ở Postgres tới khi đã ghi sang Elasticsearch. Debezium gửi heartbeat "
                     "10 giây/lần nên lúc rảnh vẫn ~10-20 giây; tăng liên tục nghĩa là đồng bộ đang kẹt.",
                options=STAT, field={"decimals": 0, "thresholds": thresholds(("green", None), ("orange", 60), ("red", 300))})
        b.panel("stat", "Tin đã đồng bộ", 6, 4, [tgt(
            f'sum(increase(sync_index_operations_total{{{S}}}[$__range])) or vector(0)')], "short",
            "Số tin được index / xoá trên Elasticsearch trong khoảng thời gian đang xem.",
            options=STAT_PLAIN, field={"decimals": 0})
        b.panel("stat", "Batch lỗi", 6, 4, [tgt(
            f'sum(increase(sync_cdc_batches_total{{{S},outcome="failure"}}[$__range])) or vector(0)')], "short",
            "Số batch không ghi được sang Elasticsearch trong khoảng thời gian đang xem (engine sẽ tự chạy lại sau 5 giây).",
            options=STAT, field={"decimals": 0, "thresholds": thresholds(("green", None), ("red", 1))})
        b.panel("timeseries", "Tin index / xoá mỗi phút", 12, 8, [tgt(
            f'60 * sum by (action) (rate(sync_index_operations_total{{{S}}}[5m]))', "{{action}}")], "short")
        b.panel("timeseries", "Độ trễ đồng bộ", 12, 8, [tgt(
            f'time() - max(sync_cdc_last_source_timestamp_seconds{{{S}}} > 0)', "độ trễ")], "s",
            field={"thresholds": thresholds(("green", None), ("orange", 60), ("red", 300)),
                   "custom": {"thresholdsStyle": {"mode": "line"}}})
        b.panel("timeseries", "Thời gian bulk sang Elasticsearch", 12, 8, refs(
            (f'histogram_quantile(0.95, sum by (le) (rate(sync_index_bulk_seconds_bucket{{{S}}}[5m])))', "p95"),
            (f'sum(rate(sync_index_bulk_seconds_sum{{{S}}}[5m])) / sum(rate(sync_index_bulk_seconds_count{{{S}}}[5m]))', "trung bình")), "s")
        b.panel("timeseries", "Batch và restart mỗi phút", 12, 8, refs(
            (f'60 * sum(rate(sync_cdc_batches_total{{{S},outcome="success"}}[5m]))', "batch thành công"),
            (f'60 * sum(rate(sync_cdc_batches_total{{{S},outcome="failure"}}[5m]))', "batch lỗi"),
            (f'60 * sum(rate(sync_cdc_restarts_total{{{S}}}[5m]))', "engine restart")), "short",
            "Batch gồm cả heartbeat của Debezium nên lúc rảnh vẫn có vài batch mỗi phút.")

    # ---- HTTP / Route
    if http in ("mvc", "gateway"):
        b.row(prefix + ("Route" if http == "gateway" else "HTTP"))
        if http == "gateway":
            b.panel("timeseries", "Request/s theo route", 12, 8,
                    [tgt(f'sum by (routeId) (rate({M}_count{{{TOP}}}[1m]))', "{{routeId}}")], "reqps")
        else:
            b.panel("timeseries", "Request/s theo status", 12, 8,
                    [tgt(f'sum by (status) (rate({M}_count{{{SEL}}}[1m]))', "{{status}}")], "reqps")
        b.panel("timeseries", "Độ trễ", 12, 8, refs(
            (f'histogram_quantile(0.50, sum by (le) (rate({M}_bucket{{{SEL}}}[5m])))', "p50"),
            (f'histogram_quantile(0.95, sum by (le) (rate({M}_bucket{{{SEL}}}[5m])))', "p95"),
            (f'histogram_quantile(0.99, sum by (le) (rate({M}_bucket{{{SEL}}}[5m])))', "p99"),
            (f'sum(rate({M}_sum{{{SEL}}}[5m])) / sum(rate({M}_count{{{SEL}}}[5m]))', "trung bình")), "s",
            "p50/p95/p99 có sau khi service chạy bản có bật percentiles-histogram; trung bình luôn có.")
        b.panel("bargauge", f"{NOUN} nhiều request nhất", 8, 9, [tgt(
            f'topk(10, sum by ({BY}) (increase({M}_count{{{TOP}}}[$__range])))', LEG, instant=True)],
            "short", "Trong khoảng thời gian đang xem, không tính OPTIONS (preflight CORS).", options=BAR,
            field={"decimals": 0})
        b.panel("bargauge", f"{NOUN} chậm nhất (trung bình)", 8, 9, [tgt(
            f'topk(10, sum by ({BY}) (increase({M}_sum{{{TOP}}}[$__range]))'
            f' / (sum by ({BY}) (increase({M}_count{{{TOP}}}[$__range])) > 0))', LEG, instant=True)],
            "s", "Trong khoảng thời gian đang xem.", options=BAR,
            field={"thresholds": thresholds(("green", None), ("orange", 0.5), ("red", 2))})
        b.panel("bargauge", f"{NOUN} lỗi 4xx/5xx", 8, 9, [tgt(
            f'topk(10, sum by ({BY}, {ST}) (increase({M}_count{{{SEL},{ST}=~"[45].."}}[$__range])) > 0)',
            "{{" + ST + "}} " + LEG, instant=True)], "short",
            "Trong khoảng thời gian đang xem. Trống nghĩa là không có lỗi.", options=BAR,
            field={"decimals": 0, "thresholds": thresholds(("orange", None), ("red", 50))})
        if http == "gateway":
            b.panel("timeseries", "Lỗi ngay tại gateway / phút", 12, 8, [tgt(
                f'60 * sum by (status, exception) (rate(http_server_requests_seconds_count{{{S},status=~"404|429|5.."}}[5m]))',
                "{{status}} {{exception}}")], "short",
                "Lỗi trước khi tới service phía sau: 404 NoResourceFoundException = không khớp route nào; "
                "503 NotFoundException = service đích không có instance trên Eureka (đang down / chưa đăng ký).")
            b.panel("timeseries", "Preflight CORS (OPTIONS) / s", 12, 8, [tgt(
                f'sum(rate(http_server_requests_seconds_count{{{S},method="OPTIONS"}}[1m]))', "OPTIONS")], "reqps",
                "Trình duyệt tự gửi trước request khác domain. Nhiều ngang request thật là bình thường.")
        if prof.get("sse"):
            uri = prof["sse_uri"]
            b.panel("timeseries", "Kết nối SSE", 12, 8, refs(
                (f'sum(http_server_requests_active_seconds_gcount{{{S}}})', "request đang mở (chủ yếu SSE)"),
                (f'60 * sum(rate(http_server_requests_seconds_count{{{S},uri="{uri}"}}[5m]))', "kết nối đóng / phút")),
                "short", "SSE là request mở lâu: \"đang mở\" ~ số tab trình duyệt đang nhận thông báo realtime. (Metric _gcount vì đã bật percentiles-histogram cho http.server.requests.)")

    if http == "eureka":
        # Eureka server (Jersey) không có pattern nên uri="UNKNOWN": phân biệt theo method.
        E = f'{S},uri="UNKNOWN"'
        b.row(prefix + "Eureka")
        b.panel("timeseries", "Hoạt động registry / phút", 12, 8, refs(
            (f'60 * sum(rate(http_server_requests_seconds_count{{{E},method="PUT",status="200"}}[5m]))', "heartbeat (PUT)"),
            (f'60 * sum(rate(http_server_requests_seconds_count{{{E},method="POST"}}[5m]))', "đăng ký (POST)"),
            (f'60 * sum(rate(http_server_requests_seconds_count{{{E},method="DELETE"}}[5m]))', "huỷ đăng ký (DELETE)"),
            (f'60 * sum(rate(http_server_requests_seconds_count{{{E},method="GET"}}[5m]))', "lấy registry (GET)")), "short",
            "Mỗi instance gửi heartbeat 30 giây/lần: heartbeat/phút ≈ 2 × số instance đang sống. Tụt đột ngột = có service mất kết nối.")
        b.panel("timeseries", "Heartbeat bị từ chối / phút", 12, 8, [tgt(
            f'60 * sum(rate(http_server_requests_seconds_count{{{S},method="PUT",status="404"}}[5m])) or vector(0)',
            "404")], "short",
            "Heartbeat của instance mà Eureka không biết (vừa restart Eureka hoặc instance bị loại do quá hạn); instance sẽ tự đăng ký lại.")

    # ---- Database
    if prof.get("db"):
        b.row(prefix + "Database (HikariCP)")
        b.panel("timeseries", "Kết nối DB", 12, 8, refs(
            (f'sum(hikaricp_connections_active{{{S}}})', "đang dùng"),
            (f'sum(hikaricp_connections_idle{{{S}}})', "rảnh"),
            (f'sum(hikaricp_connections_pending{{{S}}})', "đang chờ"),
            (f'sum(hikaricp_connections_max{{{S}}})', "tối đa")), "short",
            "\"Đang chờ\" > 0 kéo dài: pool cạn, truy vấn chậm hoặc rò kết nối.")
        b.panel("timeseries", "Thời gian lấy / giữ kết nối", 12, 8, refs(
            (f'sum(rate(hikaricp_connections_acquire_seconds_sum{{{S}}}[5m])) / sum(rate(hikaricp_connections_acquire_seconds_count{{{S}}}[5m]))', "lấy kết nối"),
            (f'sum(rate(hikaricp_connections_usage_seconds_sum{{{S}}}[5m])) / sum(rate(hikaricp_connections_usage_seconds_count{{{S}}}[5m]))', "giữ kết nối"),
            (f'sum(increase(hikaricp_connections_timeout_total{{{S}}}[5m]))', "timeout / 5 phút")), "s")
    if prof.get("repo"):
        b.panel("bargauge", "Truy vấn repository nhiều nhất", 12, 9, [tgt(
            f'topk(10, sum by (repository, method) (increase(spring_data_repository_invocations_seconds_count{{{S}}}[$__range])))',
            "{{repository}}.{{method}}", instant=True)], "short", "Trong khoảng thời gian đang xem.", options=BAR,
            field={"decimals": 0})
        b.panel("bargauge", "Truy vấn repository chậm nhất (trung bình)", 12, 9, [tgt(
            f'topk(10, sum by (repository, method) (increase(spring_data_repository_invocations_seconds_sum{{{S}}}[$__range]))'
            f' / (sum by (repository, method) (increase(spring_data_repository_invocations_seconds_count{{{S}}}[$__range])) > 0))',
            "{{repository}}.{{method}}", instant=True)], "s", "Trong khoảng thời gian đang xem.", options=BAR,
            field={"thresholds": thresholds(("green", None), ("orange", 0.2), ("red", 1))})

    # ---- RabbitMQ
    mq = prof.get("mq")
    if mq:
        b.row(prefix + "RabbitMQ")
        if mq == "publish":
            b.panel("timeseries", "Message gửi đi / phút", 12, 8, refs(
                (f'60 * sum(rate(rabbitmq_published_total{{{S}}}[5m]))', "publish"),
                (f'60 * sum(rate(rabbitmq_acknowledged_published_total{{{S}}}[5m]))', "broker xác nhận"),
                (f'60 * sum(rate(rabbitmq_not_acknowledged_published_total{{{S}}}[5m]))', "broker từ chối"),
                (f'60 * sum(rate(rabbitmq_unrouted_published_total{{{S}}}[5m]))', "không có queue nhận"),
                (f'60 * sum(rate(rabbitmq_failed_to_publish_total{{{S}}}[5m]))', "publish lỗi")), "short",
                "Service này chỉ gửi message. \"Không có queue nhận\" > 0: exchange/binding sai hoặc service nhận chưa tạo queue.")
        else:
            b.panel("timeseries", "Message nhận / phút", 12, 8, refs(
                (f'60 * sum(rate(rabbitmq_consumed_total{{{S}}}[5m]))', "nhận"),
                (f'60 * sum(rate(rabbitmq_acknowledged_total{{{S}}}[5m]))', "xử lý xong (ack)"),
                (f'60 * sum(rate(rabbitmq_rejected_total{{{S}}}[5m]))', "lỗi, chuyển DLQ (reject)")), "short",
                "Service này chỉ nhận message. Reject > 0: message lỗi sau khi retry đã vào dead-letter queue, xem log.")
        b.panel("timeseries", "Kết nối / channel", 12, 8, refs(
            (f'sum(rabbitmq_connections{{{S}}})', "connection"),
            (f'sum(rabbitmq_channels{{{S}}})', "channel")), "short",
            "Connection về 0 nghĩa là service mất kết nối tới RabbitMQ.")

    # ---- Job định kỳ
    if prof.get("scheduled"):
        b.row(prefix + "Job định kỳ (@Scheduled)")
        b.panel("timeseries", "Số lần chạy / phút", 12, 8, [tgt(
            f'60 * sum by (code_namespace, code_function, outcome) (rate(tasks_scheduled_execution_seconds_count{{{S}}}[5m]))',
            "{{code_namespace}}.{{code_function}} ({{outcome}})")], "short",
            "outcome=ERROR nghĩa là lần chạy đó ném exception, xem log.")
        b.panel("timeseries", "Thời gian chạy trung bình", 12, 8, [tgt(
            f'sum by (code_namespace, code_function) (rate(tasks_scheduled_execution_seconds_sum{{{S}}}[5m]))'
            f' / sum by (code_namespace, code_function) (rate(tasks_scheduled_execution_seconds_count{{{S}}}[5m]))',
            "{{code_namespace}}.{{code_function}}")], "s")

    # ---- JVM
    b.row(prefix + "Tài nguyên (JVM)")
    b.panel("timeseries", "Heap", 8, 8, refs(
        (f'sum(jvm_memory_used_bytes{{{S},area="heap"}})', "đang dùng"),
        (f'sum(jvm_memory_committed_bytes{{{S},area="heap"}})', "committed"),
        (f'sum(jvm_memory_max_bytes{{{S},area="heap"}} > 0)', "max")), "bytes")
    b.panel("timeseries", "CPU", 8, 8, refs(
        (f'100 * max(process_cpu_usage{{{S}}})', "process"),
        (f'100 * max(system_cpu_usage{{{S}}})', "toàn container/máy")), "percent")
    b.panel("timeseries", "GC", 8, 8, refs(
        (f'sum(rate(jvm_gc_pause_seconds_sum{{{S}}}[1m]))', "thời gian dừng / giây"),
        (f'max(jvm_gc_overhead{{{S}}})', "tỉ lệ CPU cho GC")), "percentunit",
        "Cao kéo dài là dấu hiệu thiếu heap.")
    b.panel("timeseries", "Thread theo trạng thái", 12, 8, [tgt(
        f'sum by (state) (jvm_threads_states_threads{{{S}}})', "{{state}}")], "short")
    b.panel("timeseries", "Non-heap (metaspace, code cache)", 12, 8, [tgt(
        f'sum by (id) (jvm_memory_used_bytes{{{S},area="nonheap"}})', "{{id}}")], "bytes")

    # ---- Log
    b.row(prefix + "Log")
    b.panel("timeseries", "Log WARN / ERROR mỗi phút", 12, 8, [tgt(
        f'60 * sum by (level) (rate(logback_events_total{{{S},level=~"warn|error"}}[5m]))', "{{level}}")], "short",
        field={"custom": {"drawStyle": "bars", "fillOpacity": 60}})
    b.panel("bargauge", "Logger ghi ERROR nhiều nhất", 12, 8, [tgt(
        f'topk(10, sum by (logger) (count_over_time({{service="{service}"}} |= " ERROR [" '
        r'| regexp " ERROR \\[[^\\]]*\\] (?P<logger>\\S+)" [$__range])))',
        "{{logger}}", ds=LOKI, queryType="instant")], "short", "Từ Loki, trong khoảng thời gian đang xem.",
        options=BAR, field={"decimals": 0, "thresholds": thresholds(("orange", None), ("red", 50))}, ds=LOKI)
    # Mọi dashboard (kể cả Crawler) có biến "Mức log" và "Tìm trong log" (LOG_VARIABLES).
    b.panel("logs", "Log", 24, 14, [tgt(
        f'{{service="{service}"}} |~ " (${{level:regex}}) +\\\\[" |~ "(?i)$search"', ds=LOKI)],
        desc="Lọc theo mức log và từ khoá ở thanh biến phía trên.", options=LOGS, ds=LOKI)
    b.newline()
    return b


def log_variables():
    """Biến lọc log dùng chung: mức log (mặc định ERROR + WARN) và từ khoá."""
    return [
        {"name": "level", "label": "Mức log", "type": "custom", "query": "ERROR,WARN,INFO,DEBUG",
         "multi": True, "includeAll": True, "allValue": "ERROR|WARN|INFO|DEBUG|TRACE",
         "current": {"text": ["ERROR", "WARN"], "value": ["ERROR", "WARN"]},
         "options": [{"text": v, "value": v, "selected": v in ("ERROR", "WARN")}
                     for v in ["ERROR", "WARN", "INFO", "DEBUG"]]},
        {"name": "search", "label": "Tìm trong log", "type": "textbox", "query": "",
         "current": {"text": "", "value": ""}},
    ]


def dashboard(service, prof, b):
    return {
        "annotations": {"list": []}, "editable": True, "fiscalYearStartMonth": 0, "graphTooltip": 1, "id": None,
        "links": [], "refresh": "30s", "schemaVersion": 39, "tags": ["service", service],
        "templating": {"list": log_variables()},
        "time": {"from": "now-3h", "to": "now"}, "timezone": "", "title": prof["title"],
        "uid": f"{service}-detail", "version": 1, "panels": b.panels,
    }


def append_to_crawler(b):
    path = OUT / "crawler-dashboard.json"
    dash = json.loads(path.read_text())
    # Giữ phần nghiệp vụ (trước row "Database (HikariCP)" đầu tiên do script này thêm), thay phần còn lại.
    keep = []
    for p in dash["panels"]:
        if p.get("type") == "row" and p.get("title") in {"Database (HikariCP)", "Tài nguyên (JVM)"}:
            break
        keep.append(p)
    start = max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in keep)
    for p in b.panels:
        p["gridPos"]["y"] += start
    dash["panels"] = keep + b.panels
    # Thêm biến lọc log (giữ biến nghiệp vụ sẵn có như "domain").
    variables = [v for v in dash.get("templating", {}).get("list", []) if v.get("name") not in {"level", "search"}]
    dash["templating"] = {"list": variables + log_variables()}
    path.write_text(json.dumps(dash, ensure_ascii=False, indent=2) + "\n")


def main():
    boards = {}
    for service, prof in PROFILES.items():
        b = build(service, prof)
        parent = prof.get("parent")
        if parent:
            # Nối vào dưới dashboard cha (cha phải đứng trước trong PROFILES).
            pb = boards[parent][1]
            pb.newline()
            for p in b.panels:
                p["gridPos"]["y"] += pb.y
            pb.panels += b.panels
            pb.y += b.y
            print(f"{parent}-dashboard.json: +{len(b.panels)} panel của {service}")
            continue
        boards[service] = (prof, b)
    for service, (prof, b) in boards.items():
        if service == "crawler":
            append_to_crawler(b)
            print(f"crawler-dashboard.json: +{len(b.panels)} panel")
            continue
        (OUT / f"{service}-dashboard.json").write_text(
            json.dumps(dashboard(service, prof, b), ensure_ascii=False, indent=2) + "\n")
        print(f"{service}-dashboard.json: {len(b.panels)} panel")


if __name__ == "__main__":
    main()

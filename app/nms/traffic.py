"""Cacti-style interface traffic: byte counters -> bits/s -> AVERAGE/MAX round-robin buckets, and SVG graphs."""

import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from nms.models import TrafficPoint

RESOLUTIONS = (300, 1800, 7200, 86400)
DAY_TZ = ZoneInfo("Asia/Karachi")  # 1-day buckets are calendar days in Pakistan, not UTC days
RETENTION = {300: timedelta(days=2), 1800: timedelta(weeks=2), 7200: timedelta(days=62), 86400: timedelta(days=400)}
MAX_GAP = timedelta(minutes=10)

# (name, subtitle, resolution, period shown, time-label unit, every n units, strftime)
GRAPHS = [
    ("Daily", "5-minute average", 300, timedelta(days=1), "hours", 3, "%H:%M"),
    ("Weekly", "30-minute average", 1800, timedelta(days=7), "days", 1, "%a %d"),
    ("Monthly", "2-hour average", 7200, timedelta(days=30), "days", 5, "%d %b"),
    ("Yearly", "1-day average", 86400, timedelta(days=365), "months", 1, "%b"),
]
UNITS = [(1e9, "Gbps"), (1e6, "Mbps"), (1e3, "Kbps"), (1, "bps")]

# SVG geometry (viewBox units)
W, H = 720, 250
LEFT, RIGHT, TOP, BOTTOM = 72, 704, 34, 214


def bucket_start(ts, resolution):
    """Bucket start aligned to the Unix epoch (UTC), like an RRD archive; 1-day buckets start at PKT midnight."""
    if resolution == 86400:
        return ts.astimezone(DAY_TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    epoch = int(ts.timestamp())
    return datetime.fromtimestamp(epoch - epoch % resolution, tz=UTC)


def rate(prev_bytes, cur_bytes, seconds):
    """bits/s between two counter readings; None on a counter reset (reboot) or a bad interval."""
    if prev_bytes is None or cur_bytes is None or seconds <= 0 or cur_bytes < prev_bytes:
        return None
    return round((cur_bytes - prev_bytes) * 8 / seconds)


def _upsert(graph, resolution, ts, rx, tx):
    point, created = TrafficPoint.objects.get_or_create(
        graph=graph, resolution=resolution, ts=bucket_start(ts, resolution),
        defaults={"rx_avg": rx, "tx_avg": tx, "rx_max": rx, "tx_max": tx, "samples": 1},
    )
    if not created:  # running average weighted by sample count, plus MAX
        n = point.samples
        point.rx_avg = round((point.rx_avg * n + rx) / (n + 1))
        point.tx_avg = round((point.tx_avg * n + tx) / (n + 1))
        point.rx_max, point.tx_max = max(point.rx_max, rx), max(point.tx_max, tx)
        point.samples = n + 1
        point.save(update_fields=["rx_avg", "tx_avg", "rx_max", "tx_max", "samples"])


def record(graph, counters, at):
    """Feed one poll's counters {name: (rx_bytes, tx_bytes)} for this graph. Returns (rx_bps, tx_bps) or None."""
    cur = counters.get(graph.interface)
    prev_rx, prev_tx, prev_at = graph.last_rx_bytes, graph.last_tx_bytes, graph.last_sample_at
    # Interface missing: forget the counter so its return starts a fresh first sample.
    graph.last_rx_bytes, graph.last_tx_bytes = cur if cur else (None, None)
    graph.last_sample_at = at if cur else None
    graph.save(update_fields=["last_rx_bytes", "last_tx_bytes", "last_sample_at"])
    if not cur or prev_at is None or at - prev_at > MAX_GAP:
        return None
    seconds = (at - prev_at).total_seconds()
    rx, tx = rate(prev_rx, cur[0], seconds), rate(prev_tx, cur[1], seconds)
    if rx is None or tx is None:
        return None
    for resolution in RESOLUTIONS:
        _upsert(graph, resolution, at, rx, tx)
    return rx, tx


def purge(now=None):
    """Drop buckets older than each archive's retention. Returns rows deleted."""
    now = now or timezone.now()
    return sum(TrafficPoint.objects.filter(resolution=res, ts__lt=now - keep).delete()[0]
               for res, keep in RETENTION.items())


# ---- rendering ----


def unit_for(value):
    return next(((div, name) for div, name in UNITS if value >= div), UNITS[-1])


def fmt_bps(value):
    if value is None:
        return "n/a"
    div, name = unit_for(value)
    return f"{value / div:.2f} {name}"


def nice_scale(top):
    """(axis max, tick step) with 4-5 round ticks, e.g. 87 Mbps -> (100 Mbps, 25 Mbps)."""
    if top <= 0:
        return 1000, 250
    raw = top / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return step * math.ceil(top / step), step


def _tick_label(value, div):
    return f"{value / div:.2f}".rstrip("0").rstrip(".")


def time_ticks(start, end, unit, every, fmt):
    """Local-time (Asia/Karachi) grid lines between start and end: [(datetime, label)]."""
    t = timezone.localtime(start).replace(minute=0, second=0, microsecond=0)
    if unit != "hours":
        t = t.replace(hour=0)
    if unit == "months":
        t = t.replace(day=1)
    out = []
    while t <= end:
        keep = (unit == "hours" and t.hour % every == 0) or (unit == "days" and t.toordinal() % every == 0) \
            or unit == "months"
        if keep and t >= start:
            out.append((t, t.strftime(fmt)))
        t = t.replace(year=t.year + t.month // 12, month=t.month % 12 + 1) if unit == "months" \
            else t + timedelta(**{unit: 1})
    return out


def _segments(points, resolution):
    """Split into runs of consecutive buckets so missing data shows as a gap, not a slope."""
    runs = []
    for p in points:
        if runs and (p.ts - runs[-1][-1].ts).total_seconds() == resolution:
            runs[-1].append(p)
        else:
            runs.append([p])
    return runs


def build_graph(graph, name, subtitle, resolution, period, unit, every, fmt, now=None):
    """Context for one server-rendered SVG graph and its Cacti legend."""
    end = now or timezone.now()
    start = end - period
    points = list(TrafficPoint.objects.filter(graph=graph, resolution=resolution, ts__gte=start).order_by("ts"))
    top, step = nice_scale(max([max(p.rx_avg, p.tx_avg) for p in points], default=0))
    div, unit_name = unit_for(top)
    span, width, height = period.total_seconds(), RIGHT - LEFT, BOTTOM - TOP

    def x(ts):
        return LEFT + (ts - start).total_seconds() / span * width

    def y(value):
        return BOTTOM - value / top * height

    area, line = [], []
    for run in _segments(points, resolution):
        rx = " L".join(f"{x(p.ts):.1f},{y(p.rx_avg):.1f}" for p in run)
        area.append(f"M{x(run[0].ts):.1f},{BOTTOM} L{rx} L{x(run[-1].ts):.1f},{BOTTOM} Z")
        line.append("M" + " L".join(f"{x(p.ts):.1f},{y(p.tx_avg):.1f}" for p in run))
    yticks = [(round(y(v), 1), _tick_label(v, div)) for v in _frange(0, top, step)]
    xticks = [(round(x(t), 1), label) for t, label in time_ticks(start, end, unit, every, fmt)]

    def stats(avg, peak):
        if not points:
            return {"current": "n/a", "average": "n/a", "maximum": "n/a"}
        return {"current": fmt_bps(getattr(points[-1], avg)),
                "average": fmt_bps(round(sum(getattr(p, avg) for p in points) / len(points))),
                "maximum": fmt_bps(max(getattr(p, peak) for p in points))}

    legend = {"inbound": stats("rx_avg", "rx_max"), "outbound": stats("tx_avg", "tx_max")}
    title = f"{graph.nas.name} – {graph.interface}"
    if points:
        summary = (f"{title}, {name.lower()} graph: inbound average {legend['inbound']['average']}, maximum "
                   f"{legend['inbound']['maximum']}; outbound average {legend['outbound']['average']}, maximum "
                   f"{legend['outbound']['maximum']}")
    else:
        summary = f"{title}, {name.lower()} graph: no data yet"
    return {
        "name": name, "subtitle": subtitle, "title": title, "summary": summary, "unit": unit_name,
        "area": " ".join(area), "line": " ".join(line), "yticks": yticks, "xticks": xticks, "legend": legend,
        "has_data": bool(points), "w": W, "h": H, "left": LEFT, "right": RIGHT, "top": TOP, "bottom": BOTTOM,
        "mid_x": (LEFT + RIGHT) / 2, "label_x": LEFT - 6, "time_y": BOTTOM + 16, "unit_y": (TOP + BOTTOM) / 2,
    }


def _frange(start, stop, step):
    out, v = [], start
    while v <= stop + step / 1e6:
        out.append(v)
        v += step
    return out


def graphs_for(graph, now=None):
    return [build_graph(graph, *spec, now=now) for spec in GRAPHS]


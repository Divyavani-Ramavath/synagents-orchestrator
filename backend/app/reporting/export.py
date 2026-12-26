"""A stored report as CSV, or as a PDF with charts.

Both are drawn ONLY from the report's saved `data`: no new database query is
made here. That is why a download always shows the same numbers as the
preview on the dashboard, even if more data has arrived since.

Times are shown in the report's own time zone, with the offset written out
(for example 2026-12-21T23:30:00+05:30), so nobody has to guess.
"""

import csv
import io
from datetime import datetime, timedelta
from typing import Any
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.legends import Legend
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, Line, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .builder import NO_DATA
from .periods import zone

# Two colours that stay apart for colour-blind readers (blue / orange).
BLUE, ORANGE, GREY = colors.HexColor("#1f6fb2"), colors.HexColor("#d9822b"), colors.HexColor("#888888")
RED = colors.HexColor("#b3261e")


def _local(iso: str | None, tz_name: str, fmt: str | None = None) -> str:
    if not iso:
        return ""
    when = datetime.fromisoformat(iso).astimezone(zone(tz_name))
    return when.strftime(fmt) if fmt else when.isoformat(timespec="seconds")


def _num(value: Any, digits: int = 1) -> str:
    if value is None:
        return NO_DATA
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


# --- CSV ----------------------------------------------------------------------


def to_csv(row: dict[str, Any]) -> bytes:
    """One table: section, item, value, unit, note. Opens in Excel as it is."""
    data, tz = row["data"], row["timezone"]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["section", "item", "value", "unit", "note"])
    w.writerow(["report", "id", row["id"], "", row["type"]])
    w.writerow(["report", "title", row["title"], "", ""])
    w.writerow(["report", "period start", _local(data["period"]["start"], tz), "", tz])
    w.writerow(["report", "period end", _local(data["period"]["end"], tz), "", tz])
    w.writerow(["report", "partial", data["period"].get("partial"), "",
                "True = the period had not ended when this was generated"])
    w.writerow(["report", "generated at", _local(data["generated_at"], tz), "", tz])
    w.writerow(["report", "summary", row["summary"], "", ""])
    for note in data.get("simulated", []):
        w.writerow(["simulated", "note", note, "", ""])

    if data["type"] == "incident":
        _csv_incident(w, data, tz)
    else:
        _csv_period(w, data, tz)

    for rec in data["recommendations"]:
        w.writerow(["recommendation", rec["rule"], rec["text"], rec["level"],
                    "; ".join(f"{k}={v}" for k, v in rec["evidence"].items())])
    for point in data["series"]["points"]:
        w.writerow(["series", _local(point["t"], tz),
                    *[f"cpu={_num(point['cpu'])}; memory={_num(point['memory'])}; "
                      f"disk={_num(point['disk'])}; network={_num(point['network'], 0)}"],
                    "", f"average over {data['series']['bucket_minutes']} minute(s)"])
    # utf-8-sig: Excel on Windows then reads accents and symbols correctly.
    return out.getvalue().encode("utf-8-sig")


def _csv_period(w, data: dict, tz: str) -> None:
    for name, m in data["metrics"]["metrics"].items():
        if m["no_data"]:
            w.writerow(["metrics", m["label"], NO_DATA, m["unit"], ""])
            continue
        w.writerow(["metrics", f"{m['label']} average", _num(m["average"], 3), m["unit"],
                    f"{m['readings']} readings"])
        w.writerow(["metrics", f"{m['label']} peak", _num(m["peak"], 3), m["unit"],
                    f"at {_local(m['peak_at'], tz)}"])
    mon = data["monitoring"]
    w.writerow(["monitoring", "readings", mon["snapshots"], "", ""])
    w.writerow(["monitoring", "coverage", _num(mon["coverage_percent"], 2), "%", ""])
    w.writerow(["monitoring", "time without readings", _num(mon["gap_seconds"] / 60, 1),
                "minutes", f"{mon.get('gaps_total', len(mon['gaps']))} gap(s)"])
    w.writerow(["monitoring", "failed monitoring runs", mon["failed_runs"], "",
                mon["most_common_error"] or ""])
    for gap in mon["gaps"]:
        w.writerow(["monitoring gap", _local(gap["from"], tz), _local(gap["to"], tz), "",
                    f"{gap['seconds'] / 60:.1f} minutes"])

    inc = data["incidents"]
    if inc["no_data"]:
        w.writerow(["incidents", "total", 0, "", NO_DATA])
    else:
        w.writerow(["incidents", "total", inc["total"], "", ""])
        for sev, n in inc["by_severity"].items():
            w.writerow(["incidents", sev, n, "", ""])
        w.writerow(["incidents", "resolved", inc["resolved"], "", ""])
        w.writerow(["incidents", "still open", inc["still_open"], "", ""])
        w.writerow(["incidents", "mean time to resolve",
                    _num(None if inc["mean_time_to_resolve_seconds"] is None
                         else inc["mean_time_to_resolve_seconds"] / 60, 2), "minutes", ""])
        for i in inc["list"]:
            w.writerow(["incident", f"#{i['id']} {i['metric']}"
                        + (f" ({i['target']})" if i["target"] else ""), i["severity"],
                        i["status"], ("SIMULATED FAULT target; " if i["simulated"] else "")
                        + f"opened {_local(i['opened_at'], tz)}"])

    pred = data["predictions"]
    w.writerow(["predictions", "predicted failures", pred["opened"], "", pred["no_data"] or ""])
    w.writerow(["predictions", "followed by a real incident", pred["followed_by_incident"], "",
                f"within {pred['window_minutes']} minutes"])
    w.writerow(["predictions", "incidents without a prediction",
                pred["incidents_without_warning"], "", ""])
    w.writerow(["predictions", "risk scores computed", pred["risk_scores"]["scores"], "", ""])

    rem = data["remediation"]
    for key in ("total", "approved", "rejected", "expired", "succeeded", "failed", "dry_run",
                "not_needed"):
        w.writerow(["remediation", key, rem[key], "", rem["no_data"] or ""])
    dep = data["deployments"]
    for key in ("total", "deployments", "manual_rollbacks", "automatic_rollbacks",
                "blocked_requests", "simulated_fault_versions"):
        w.writerow(["deployments", key.replace("_", " "), dep[key], "", dep["no_data"] or ""])
    for status, n in dep["by_status"].items():
        if n:
            w.writerow(["deployments", f"status {status}", n, "", ""])
    _csv_sla(w, data.get("sla"))
    _csv_resources(w, data.get("resources"))


def _csv_resources(w, section: dict | None) -> None:
    """Phase 10. Reports made before Phase 10 have no resource section."""
    if not section:
        return
    w.writerow(["resources", "note", section["advice_only"], "", ""])
    if section["no_data"]:
        w.writerow(["resources", "services", 0, "", section["no_data"]])
        return
    for s in section["services"]:
        win = s["windows"]["period"]
        w.writerow(["resources", s["name"], s["result"], s["importance"],
                    f"measured {win['measured_hours']:g} h; {s['left_out']['samples']} fault "
                    "sample(s) left out"])
        for resource, unit in (("cpu", "cores"), ("memory", "bytes")):
            fig, per = win[resource], s["per_resource"].get(resource)
            if fig is None or per is None:
                continue
            w.writerow([f"resources {resource}", s["name"],
                        f"avg {fig['average']:.4g}; p95 {fig['p95']:.4g}; max {fig['highest']:.4g}",
                        unit, f"limit {per['limit'] if per['limit'] is not None else 'no limit set'}"
                              f"; suggested {per['suggested']:.4g}; {per['verdict']}"])


def _uptime_text(u: dict) -> str:
    """'99.950% of 98.2% measured', or why there is no number."""
    if u.get("uptime_percent") is None:
        if u["status"] == "not measured":
            return "not measured"
        return f"{u['status']} (no data)" if u.get("period_seconds") else u["status"]
    return f"{u['uptime_percent']:.3f}% of {u['measured_percent']:.1f}% measured"


def _csv_sla(w, section: dict | None) -> None:
    """Phase 9. Reports made before Phase 9 have no SLA section."""
    if not section:
        return
    if section["no_data"]:
        w.writerow(["sla", "services", 0, "", section["no_data"]])
        return
    if section["uptime_error"]:
        w.writerow(["sla", "uptime", "unavailable", "", section["uptime_error"]])
    for s in section["services"]:
        u = s["uptime"]["period"]
        f = s["fix_times"]["counts"]
        w.writerow(["sla", s["name"], s["status"], s["importance"], s["status_basis"]])
        w.writerow(["sla uptime", s["name"], _uptime_text(u), "%",
                    f"target {s['uptime_target_percent']:g}%; no data "
                    f"{_num(u.get('no_data_seconds'), 0)} s; down {_num(u.get('down_seconds'), 0)} s"
                    if u.get("period_seconds") else f"target {s['uptime_target_percent']:g}%"])
        w.writerow(["sla fix times", s["name"], s["fix_times"]["total"], "incidents",
                    f"met {f['met']}; missed {f['missed']}; open within target "
                    f"{f['open, within target']}; close to target {f['close to target']}; "
                    f"past target {f['past target']}"])


def _csv_incident(w, data: dict, tz: str) -> None:
    inc, d = data["incident"], data["durations"]
    for key in ("id", "metric", "target", "severity", "status", "threshold", "first_value",
                "value"):
        w.writerow(["incident", key, inc[key], "", ""])
    w.writerow(["incident", "opened at", _local(inc["opened_at"], tz), "", tz])
    w.writerow(["incident", "resolved at", _local(inc["resolved_at"], tz), "", tz])
    for key, value in d.items():
        w.writerow(["durations", key.replace("_seconds", "").replace("_", " "),
                    _num(value, 0), "seconds", ""])
    m = data["metric_during_incident"]
    if m.get("no_data"):
        w.writerow(["metric during incident", m["metric"], NO_DATA, "", m.get("note", "")])
    else:
        w.writerow(["metric during incident", f"{m['metric']} average",
                    _num(m["average"], 3), m["unit"], f"{m['readings']} readings"])
        w.writerow(["metric during incident", f"{m['metric']} peak", _num(m["peak"], 3),
                    m["unit"], f"at {_local(m['peak_at'], tz)}"])
    for e in data["timeline"]:
        w.writerow(["timeline", _local(e["at"], tz), e["stage"], "", e["text"]])
    logs = data.get("logs")  # Phase 13
    if logs:
        if logs["message"] and not logs["total"]:
            w.writerow(["logs", "lines", "", "", logs["message"]])
        else:
            for level, n in sorted(logs["counts"].items()):
                w.writerow(["logs", level, n, "lines", "5 minutes before the incident"])
            for line in logs["lines"]:
                w.writerow(["log line", _local(line["at"], tz), line["level"],
                            line.get("service") or "", _csv_safe(line["line"])])
    s = data.get("sla")
    if s:
        if s["no_data"]:
            w.writerow(["sla", "service", s["service"] or "none", "", s["no_data"]])
        else:
            spent = s["fix_seconds"] if s["fix_seconds"] is not None else s["open_seconds"]
            w.writerow(["sla", "service", s["service"], s["importance"], f"owner {s['owner']}"])
            w.writerow(["sla", "fix time", _num(spent, 0), "seconds",
                        f"target {s['target_minutes']} min ({s['severity']}): {s['result']}"])


def _csv_safe(text: str) -> str:
    """Untrusted text (a log line) must not run as a spreadsheet formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


# --- PDF ----------------------------------------------------------------------


def _line_chart(points: list[dict], series: list[tuple[str, str, Any]], tz: str,
                title: str, limit: float | None = None) -> Drawing:
    """CPU/memory (or one metric) over time, from the stored chart points."""
    width, height = 170 * mm, 70 * mm
    drawing = Drawing(width, height)
    drawing.add(String(0, height - 10, title, fontName="Helvetica-Bold", fontSize=10))
    start = datetime.fromisoformat(points[0]["t"])
    minutes = lambda p: (datetime.fromisoformat(p["t"]) - start).total_seconds() / 60  # noqa: E731
    lines = [[(minutes(p), p[key]) for p in points if p[key] is not None]
             for key, _label, _colour in series]
    plot = LinePlot()
    plot.x, plot.y, plot.width, plot.height = 30, 25, width - 130, height - 45
    plot.data = [line or [(0, 0)] for line in lines]
    for i, (_key, _label, colour) in enumerate(series):
        plot.lines[i].strokeColor = colour
        plot.lines[i].strokeWidth = 1.5
    plot.yValueAxis.valueMin, plot.yValueAxis.valueMax = 0, 100
    plot.yValueAxis.valueStep = 25
    plot.xValueAxis.valueMin = 0
    plot.xValueAxis.valueMax = max(minutes(points[-1]), 1)
    plot.xValueAxis.labelTextFormat = lambda m: _local(
        (start + timedelta(minutes=m)).isoformat(), tz, "%H:%M")
    drawing.add(plot)
    if limit is not None:
        y = plot.y + plot.height * limit / 100
        drawing.add(Line(plot.x, y, plot.x + plot.width, y, strokeColor=RED,
                         strokeDashArray=[3, 2]))
        drawing.add(String(plot.x + plot.width + 4, y - 3, f"limit {limit:g}%", fontSize=7,
                           fillColor=RED))
    legend = Legend()
    legend.x, legend.y = width - 90, height - 25
    legend.colorNamePairs = [(colour, f"{label} (%)") for _k, label, colour in series]
    legend.fontSize = 8
    drawing.add(legend)
    return drawing


def _bar_chart(title: str, labels: list[str], values: list[int]) -> Drawing:
    width, height = 170 * mm, 55 * mm
    drawing = Drawing(width, height)
    drawing.add(String(0, height - 10, title, fontName="Helvetica-Bold", fontSize=10))
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 30, 20, width - 50, height - 40
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontSize = 7
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max(max(values, default=0), 1) + 1
    chart.valueAxis.valueStep = max(1, (max(values, default=0) + 1) // 5)
    chart.bars[0].fillColor = BLUE
    chart.barLabelFormat = "%d"
    chart.barLabels.fontSize = 7
    chart.barLabels.nudge = 7
    drawing.add(chart)
    return drawing


def _table(rows: list[list[Any]], widths: list[float] | None = None) -> Table:
    styles = getSampleStyleSheet()
    cell = styles["BodyText"].clone("cell", fontSize=8, leading=10)
    body = [[Paragraph(escape(str(c)), cell) for c in r] for r in rows]
    table = Table(body, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef5")),
        ("GRID", (0, 0), (-1, -1), 0.25, GREY),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


def to_pdf(row: dict[str, Any], compress: bool = True) -> bytes:
    """An A4 PDF. `compress=False` keeps the text readable in the file (tests)."""
    data, tz = row["data"], row["timezone"]
    styles = getSampleStyleSheet()
    h2, body = styles["Heading2"], styles["BodyText"]
    note = body.clone("note", textColor=colors.HexColor("#7a4b00"))
    story: list[Any] = [
        Paragraph(escape(row["title"]), styles["Title"]),
        Paragraph(escape(f"Report #{row['id']} - generated {_local(data['generated_at'], tz)} "
                         f"- times in {tz} - trigger: {row['trigger']}"), body),
        Spacer(1, 4 * mm),
        Paragraph(escape(row["summary"]), body),
        Spacer(1, 3 * mm),
    ]
    for text in data.get("simulated", []):
        story.append(Paragraph(escape(text), note))
    if data["period"].get("partial"):
        story.append(Paragraph("This period had not ended when the report was made, so its "
                               "numbers are partial.", note))

    if data["type"] == "incident":
        _pdf_incident(story, data, tz, h2, body)
    else:
        _pdf_period(story, data, tz, h2, body)

    story.append(Paragraph("Recommendations", h2))
    story.append(_table([["Level", "Recommendation", "Data behind it"]] + [
        [r["level"], r["text"], "; ".join(f"{k} = {v}" for k, v in r["evidence"].items())]
        for r in data["recommendations"]], [18 * mm, 85 * mm, 67 * mm]))
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Every figure in this report was read from the SynAgents "
                           "PostgreSQL database when the report was generated, except "
                           "uptime, which was read from Prometheus at the same time.", body))

    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4, title=row["title"], author="SynAgents Reporting Agent",
                      leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                      bottomMargin=16 * mm, pageCompression=1 if compress else 0
                      ).build(story)
    return buffer.getvalue()


def _pdf_period(story: list, data: dict, tz: str, h2, body) -> None:
    story.append(Paragraph("Metrics", h2))
    rows = [["Metric", "Average", "Peak", "Peak at", "Readings"]]
    for m in data["metrics"]["metrics"].values():
        if m["no_data"]:
            rows.append([m["label"], NO_DATA, "", "", "0"])
        else:
            digits = 0 if m["unit"] == "B/s" else 1
            rows.append([m["label"], f"{_num(m['average'], digits)} {m['unit']}",
                         f"{_num(m['peak'], digits)} {m['unit']}",
                         _local(m["peak_at"], tz, "%Y-%m-%d %H:%M"), str(m["readings"])])
    story.append(_table(rows))
    points = data["series"]["points"]
    if points:
        story.append(Spacer(1, 3 * mm))
        story.append(_line_chart(points, [("cpu", "CPU", BLUE), ("memory", "Memory", ORANGE)],
                                 tz, f"CPU and memory (average per "
                                     f"{data['series']['bucket_minutes']} min)"))
    else:
        story.append(Paragraph(f"Chart: {NO_DATA}.", body))

    mon = data["monitoring"]
    story.append(Paragraph("Monitoring gaps", h2))
    if mon["snapshots"]:
        story.append(Paragraph(escape(
            f"{mon['snapshots']:,} readings; coverage {mon['coverage_percent']:.1f}%; "
            f"{mon.get('gaps_total', len(mon['gaps']))} gap(s) totalling "
            f"{mon['gap_seconds'] / 60:.1f} minutes; {mon['failed_runs']} failed monitoring "
            "run(s)."), body))
    else:
        story.append(Paragraph(f"{NO_DATA}: no metrics were collected at all.", body))
    if mon["gaps"]:
        story.append(_table([["From", "To", "Minutes"]] + [
            [_local(g["from"], tz, "%Y-%m-%d %H:%M:%S"), _local(g["to"], tz, "%Y-%m-%d %H:%M:%S"),
             f"{g['seconds'] / 60:.1f}"] for g in mon["gaps"][:15]]))

    inc = data["incidents"]
    story.append(Paragraph("Incidents", h2))
    if inc["no_data"]:
        story.append(Paragraph(f"{NO_DATA}: no incidents opened.", body))
    else:
        mttr = inc["mean_time_to_resolve_seconds"]
        story.append(Paragraph(escape(
            f"{inc['total']} incident(s): {inc['by_severity']['critical']} critical, "
            f"{inc['by_severity']['warning']} warning; {inc['resolved']} resolved, "
            f"{inc['still_open']} still open. Mean time to resolve: "
            + ("n/a" if mttr is None else f"{mttr / 60:.1f} minutes") + "."), body))
        story.append(_table([["#", "Metric", "Severity", "Opened", "Status", "Minutes"]] + [
            [i["id"], i["metric"] + (f" ({i['target']})" if i["target"] else "")
             + (" SIMULATED" if i["simulated"] else ""), i["severity"],
             _local(i["opened_at"], tz, "%m-%d %H:%M"), i["status"],
             "" if i["seconds_to_resolve"] is None else f"{i['seconds_to_resolve'] / 60:.1f}"]
            for i in inc["list"][:25]]))

    pred, rem, dep = data["predictions"], data["remediation"], data["deployments"]
    story.append(Paragraph("Predictions", h2))
    story.append(Paragraph(escape(
        f"{pred['opened']} predicted failure(s); {pred['followed_by_incident']} followed by a "
        f"real incident within {pred['window_minutes']} minutes; "
        f"{pred['incidents_without_warning']} incident(s) with no prediction before them; "
        f"{pred['risk_scores']['scores']:,} risk scores computed."
        if not pred["no_data"] else NO_DATA), body))

    story.append(Paragraph("Remediation and deployments", h2))
    story.append(_bar_chart(
        "Remediation actions (proposed in this period)",
        ["approved", "rejected", "expired", "succeeded", "failed", "not needed"],
        [rem["approved"], rem["rejected"], rem["expired"], rem["succeeded"], rem["failed"],
         rem["not_needed"]]))
    if rem["no_data"]:
        story.append(Paragraph(f"Remediation: {NO_DATA}.", body))
    story.append(_bar_chart(
        "Deployments and rollbacks (requested in this period)",
        ["succeeded", "auto rollback", "manual rollback", "failed", "rejected", "expired"],
        [dep["by_status"]["succeeded"], dep["automatic_rollbacks"], dep["manual_rollbacks"],
         dep["by_status"]["failed"], dep["by_status"]["rejected"], dep["by_status"]["expired"]]))
    if dep["no_data"]:
        story.append(Paragraph(f"Deployments: {NO_DATA}.", body))
    elif dep["list"]:
        story.append(_table([["#", "Kind", "From", "To", "Status", "Requested"]] + [
            [d["id"], d["kind"], d["from_version"] or "-",
             d["to_version"] + (" SIMULATED FAULT" if d["simulated"] else ""), d["status"],
             _local(d["requested_at"], tz, "%m-%d %H:%M")] for d in dep["list"][:25]]))
    _pdf_sla(story, data.get("sla"), h2, body)
    _pdf_resources(story, data.get("resources"), h2, body)


def _mib(value: float | None) -> str:
    return "no limit" if value is None else f"{value / 1048576:.0f} MiB"


def _cores(value: float | None) -> str:
    return "no limit" if value is None else f"{value:.2f}"


def _pdf_resources(story: list, section: dict | None, h2, body) -> None:
    """Phase 10: CPU and memory per service. Reports made before Phase 10 have none."""
    if not section:
        return
    story.append(Paragraph("Resources (advice only)", h2))
    story.append(Paragraph(escape(
        "Advice only. Nothing is changed automatically. CPU is in cores, memory without file "
        "cache; p95 = 95th percentile. Suggested = p95 + "
        f"{section['rules']['headroom_percent']:g}% headroom "
        f"({section['rules']['high_importance_headroom_percent']:g}% for high importance), "
        f"rounded up; at least {section['rules']['min_hours']:g} h of samples needed."), body))
    if section["no_data"]:
        story.append(Paragraph(escape(f"{section['no_data']}."), body))
        return
    rows = [["Service", "Measured", "CPU avg / p95 / max", "CPU limit -> suggested",
             "Memory avg / p95 / max", "Memory limit -> suggested", "Result"]]
    for s in section["services"]:
        w = s["windows"]["period"]
        cpu, mem = s["per_resource"].get("cpu", {}), s["per_resource"].get("memory", {})
        c, m = w["cpu"], w["memory"]
        rows.append([
            f"{s['name']} ({s['importance']})", f"{w['measured_hours']:g} h",
            f"{c['average']:.3f} / {c['p95']:.3f} / {c['highest']:.3f}" if c else NO_DATA,
            f"{_cores(s['limits']['cpu_cores'])} -> "
            + (_cores(cpu["suggested"]) if cpu else "none") if s["containers"] else "",
            f"{_mib(m['average'])} / {_mib(m['p95'])} / {_mib(m['highest'])}" if m else NO_DATA,
            f"{_mib(s['limits']['memory_bytes'])} -> "
            + (_mib(mem["suggested"]) if mem else "none") if s["containers"] else "",
            s["result"]])
    story.append(_table(rows, [26 * mm, 16 * mm, 28 * mm, 24 * mm, 30 * mm, 26 * mm, 22 * mm]))
    if section.get("left_out_samples"):
        story.append(Paragraph(escape(
            f"{section['left_out_samples']} sample(s) taken during SIMULATED FAULT incidents "
            "were left out."), body))


def _pdf_sla(story: list, section: dict | None, h2, body) -> None:
    """Phase 9: one row per service. Reports made before Phase 9 have no section."""
    if not section:
        return
    story.append(Paragraph("Service levels (SLA)", h2))
    if section["no_data"]:
        story.append(Paragraph(escape(f"{section['no_data']}."), body))
        return
    story.append(Paragraph(escape(
        "Uptime is measured only for services Prometheus scrapes; time with no scrape at all "
        "(computer or Prometheus off) is no data, neither up nor down. Fix time = resolved "
        "minus opened, for incidents that opened in this period."
        + (f" Uptime unavailable: {section['uptime_error']}" if section["uptime_error"] else "")),
        body))
    rows = [["Service", "Importance", "Uptime (measured share)", "Target", "Fix times",
             "Status"]]
    for s in section["services"]:
        f = s["fix_times"]["counts"]
        fixes = ("none" if not s["fix_times"]["total"] else
                 f"met {f['met']}, missed {f['missed']}, open {f['open, within target']}, "
                 f"close {f['close to target']}, past {f['past target']}")
        rows.append([s["name"], s["importance"], _uptime_text(s["uptime"]["period"]),
                     f"{s['uptime_target_percent']:g}% / {s['fix_target_critical_minutes']} min "
                     f"crit / {s['fix_target_warning_minutes']} min warn", fixes,
                     f"{s['status']} ({s['status_basis']})"])
    story.append(_table(rows, [24 * mm, 18 * mm, 34 * mm, 30 * mm, 30 * mm, 34 * mm]))


def _pdf_incident(story: list, data: dict, tz: str, h2, body) -> None:
    inc, d = data["incident"], data["durations"]
    story.append(Paragraph("Incident", h2))
    story.append(_table([
        ["Metric", "Severity", "Limit", "First value", "Opened", "Resolved"],
        [inc["metric"] + (f" ({inc['target']})" if inc["target"] else ""), inc["severity"],
         f"{inc['threshold']:g}%", _num(inc["first_value"]),
         _local(inc["opened_at"], tz, "%Y-%m-%d %H:%M:%S"),
         _local(inc["resolved_at"], tz, "%Y-%m-%d %H:%M:%S") or "still open"]]))
    story.append(Paragraph("Timeline", h2))
    story.append(_table([["Time", "Stage", "What happened"]] + [
        [_local(e["at"], tz, "%H:%M:%S"), e["stage"], e["text"]] for e in data["timeline"]],
        [22 * mm, 25 * mm, 123 * mm]))
    story.append(Paragraph(escape(
        "Durations: to resolve " + _num(d["time_to_resolve_seconds"], 0) + " s; to first fix "
        "proposal " + _num(d["time_to_first_proposal_seconds"], 0) + " s; to a human decision "
        + _num(d["time_to_decision_seconds"], 0) + " s."), body))
    s = data.get("sla")
    if s:
        story.append(Paragraph("Service level (SLA)", h2))
        if s["no_data"]:
            story.append(Paragraph(escape(f"{s['no_data']}."), body))
        else:
            spent = s["fix_seconds"] if s["fix_seconds"] is not None else s["open_seconds"]
            story.append(Paragraph(escape(
                f"Service {s['service']} (importance {s['importance']}, owner {s['owner']}). "
                f"{'Fix time' if s['fix_seconds'] is not None else 'Open for'} "
                f"{_num(spent / 60, 1)} min against a {s['target_minutes']}-minute target for a "
                f"{s['severity']} incident: {s['result']}."), body))
    logs = data.get("logs")  # Phase 13: the incident's own log lines, as evidence
    if logs:
        story.append(Paragraph("Log lines (5 minutes before it opened)", h2))
        if logs["message"] and not logs["total"]:
            story.append(Paragraph(escape(logs["message"] + "."), body))
        else:
            story.append(Paragraph(escape(
                ", ".join(f"{k}: {v}" for k, v in sorted(logs["counts"].items()))
                + f". {logs['total']} line(s) in all"
                + ("; only the newest are kept" if logs["truncated"] else "") + "."), body))
            story.append(_table([["Time", "Level", "Line (plain text)"]] + [
                [_local(x["at"], tz, "%H:%M:%S"), x["level"], x["line"][:200]]
                for x in logs["lines"][:10]], [22 * mm, 20 * mm, 128 * mm]))
    m = data["metric_during_incident"]
    story.append(Paragraph("The metric during the incident", h2))
    if m.get("no_data"):
        story.append(Paragraph(escape(f"{NO_DATA}. {m.get('note', '')}"), body))
    else:
        story.append(Paragraph(escape(
            f"{m['label']}: average {m['average']:.1f}%, peak {m['peak']:.1f}% over "
            f"{m['readings']} readings."), body))
    points = data["series"]["points"]
    if points:
        story.append(_line_chart(points, [(inc["metric"], inc["metric"].upper(), BLUE)], tz,
                                 f"{inc['metric']} from 5 minutes before to 5 minutes after",
                                 limit=inc["threshold"]))

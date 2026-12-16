"""The dashboard's inference timeline: what the local model host did over the
last two weeks — when, with which model, for what, and (for an admin only) for
whom.

Data: `services.inference_activity.history()` (one line per finished request,
written by `track` in the app and the worker alike). `summarize` is pure and
tested; `open_dialog` draws it — a 24-hour track per day (one bar per burst of
requests, the model's colour), a legend, and the same numbers as tables, which
are the chart's text view.

Colour is the model's identity (as on the benchmark page): five validated slots
(`SLOTS`) for the five busiest models, ordered by name so a model keeps its
colour while the others' times change; the rest share "Other" in grey.
"""

from __future__ import annotations

import html
import statistics
import time
from datetime import date, datetime, timedelta

from i18n import N_

#: Requests of one model closer than this are one bar on the timeline.
MERGE_GAP_S = 120
SLOTS = 5
DAYS = 14

PURPOSE_LABELS = {
    "chat": N_("Chat"),
    "ingest": N_("Ingest"),
    "werkbank": N_("Deep research"),
    "proactive": N_("Proactive"),
    "benchmark": N_("Benchmark"),
    "background": N_("Background task"),
}

CSS = """
:root { --pb-tl-1: #338ced; --pb-tl-2: #e76624; --pb-tl-3: #00a888; --pb-tl-4: #9887ef;
        --pb-tl-5: #e24d8b; --pb-tl-0: var(--c-text-muted); }
body.body--light { --pb-tl-1: #257de0; --pb-tl-2: #f47230; --pb-tl-3: #00b894;
                   --pb-tl-4: #6a4ce2; --pb-tl-5: #ee7fac; }
.pb-tl { width: 100%; min-width: 0; }
.pb-tl-row { display: grid; grid-template-columns: 5.5rem 1fr 3.2rem; align-items: center;
             gap: 8px; height: 20px; }
.pb-tl-day { font-size: .72rem; color: var(--c-text-2); white-space: nowrap; }
.pb-tl-day.is-today { color: var(--c-text); font-weight: 600; }
.pb-tl-sum { font-size: .7rem; color: var(--c-text-muted); text-align: right;
             font-variant-numeric: tabular-nums; }
.pb-tl-track { position: relative; height: 12px; border-radius: 3px;
               background: var(--c-surface-2); }
.pb-tl-grid { position: absolute; top: 0; bottom: 0; width: 1px; background: var(--c-border);
              opacity: .6; }
.pb-tl-seg { position: absolute; top: 1px; bottom: 1px; min-width: 3px; border-radius: 2px;
             box-shadow: 0 0 0 1px var(--c-surface); cursor: default; }
.pb-tl-seg:hover { outline: 2px solid var(--c-text); outline-offset: 1px; z-index: 2; }
.pb-tl-axis { display: grid; grid-template-columns: 5.5rem 1fr 3.2rem; gap: 8px; }
.pb-tl-ticks { position: relative; height: 14px; font-size: .65rem; color: var(--c-text-muted); }
.pb-tl-ticks span { position: absolute; transform: translateX(-50%); }
.pb-tl-ticks span:first-child { transform: none; }
.pb-tl-ticks span:last-child { transform: translateX(-100%); }
.pb-tl-legend { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-top: 8px;
                font-size: .75rem; color: var(--c-text-2); }
.pb-tl-legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px;
                  margin-right: 5px; vertical-align: -1px; }
.pb-tl-table { width: 100%; border-collapse: collapse; font-size: .78rem; }
.pb-tl-table th { text-align: left; font-weight: 600; color: var(--c-text-muted);
                  padding: 4px 8px 4px 0; border-bottom: 1px solid var(--c-border); }
.pb-tl-table td { padding: 4px 8px 4px 0; color: var(--c-text-2);
                  border-bottom: 1px solid var(--c-border); overflow-wrap: anywhere; }
.pb-tl-table td.num, .pb-tl-table th.num { text-align: right; white-space: nowrap;
                                           font-variant-numeric: tabular-nums; }
.pb-tl-wrap { overflow-x: auto; max-width: 100%; }
.pb-tl-wrap .pb-tl-table { min-width: 520px; }
.pb-tl-table td.nm { overflow-wrap: normal; word-break: normal; }
@media (max-width: 600px) {
  .pb-tl-row, .pb-tl-axis { grid-template-columns: 4.3rem 1fr 2.6rem; gap: 6px; }
  .pb-tl-day { font-size: .68rem; }
  .pb-tl-ticks .minor { display: none; }
}
"""


def _fmt_dur(secs: float) -> str:
    secs = int(round(max(secs, 0)))
    if secs < 60:
        return f"{secs} s"
    if secs < 3600:
        return f"{secs // 60} min"
    return f"{secs // 3600} h {secs % 3600 // 60:02d} min"


def _thousands(n: int) -> str:
    return f"{int(n):,}".replace(",", "\u202f")


def summarize(entries: list[dict], now: float | None = None, days: int = DAYS) -> dict:
    """Group the history for drawing.

    Returns `{"models": [name, …] (slot order), "slot": {model: 1..SLOTS or 0},
    "days": [{"date": date, "busy": s, "n": requests, "bars": [bar, …]}, …]
    newest first, "by_model": [...], "by_purpose": [...], "by_user": [...],
    "total": {"n", "busy", "tok"}}`. A bar is `{"start", "end"}` (fractions of
    the day), `"model"`, `"slot"`, `"n"`, `"t0"`, `"t1"` (epoch), `"purposes"`,
    `"users"`, `"tok"`.
    """
    now = now or time.time()
    today = datetime.fromtimestamp(now).date()
    first_day = today - timedelta(days=days - 1)
    start_ts = datetime.combine(first_day, datetime.min.time()).timestamp()
    rows = [e for e in entries if float(e.get("t") or 0) >= start_ts]

    busy: dict[str, float] = {}
    for e in rows:
        m = str(e.get("model") or "?")
        busy[m] = busy.get(m, 0.0) + float(e.get("d") or 0)
    top = sorted(sorted(busy, key=lambda m: -busy[m])[:SLOTS])
    slot = {m: (top.index(m) + 1 if m in top else 0) for m in busy}

    # Bursts: one model's requests close together are one bar.
    bars_by_day: dict[date, list[dict]] = {}
    open_bar: dict[str, dict] = {}
    for e in sorted(rows, key=lambda e: e.get("t") or 0):
        m = str(e.get("model") or "?")
        t0 = float(e.get("t") or 0)
        t1 = t0 + max(float(e.get("d") or 0), 0.0)
        b = open_bar.get(m)
        same_day = b is not None and datetime.fromtimestamp(b["t0"]).date() == datetime.fromtimestamp(t0).date()
        if b is not None and same_day and t0 - b["t1"] <= MERGE_GAP_S:
            b["t1"] = max(b["t1"], t1)
            b["n"] += 1
            b["tok"] += int(e.get("tok") or 0)
            b["purposes"].add(str(e.get("purpose") or "background"))
            if e.get("user"):
                b["users"].add(str(e["user"]))
            continue
        b = {"model": m, "slot": slot.get(m, 0), "t0": t0, "t1": t1, "n": 1,
             "tok": int(e.get("tok") or 0), "purposes": {str(e.get("purpose") or "background")},
             "users": {str(e["user"])} if e.get("user") else set()}
        open_bar[m] = b
        bars_by_day.setdefault(datetime.fromtimestamp(t0).date(), []).append(b)

    out_days = []
    for i in range(days):
        d = today - timedelta(days=i)
        midnight = datetime.combine(d, datetime.min.time()).timestamp()
        next_midnight = datetime.combine(d + timedelta(days=1), datetime.min.time()).timestamp()
        span = next_midnight - midnight  # 23 or 25 h on a DST day
        bars = []
        for b in bars_by_day.get(d, []):
            end = min(b["t1"], next_midnight)
            bars.append({**b, "start": (b["t0"] - midnight) / span, "end": (end - midnight) / span,
                         "purposes": sorted(b["purposes"]), "users": sorted(b["users"])})
        day_rows = [e for e in rows if datetime.fromtimestamp(float(e.get("t") or 0)).date() == d]
        out_days.append({"date": d, "bars": bars, "n": len(day_rows),
                         "busy": sum(float(e.get("d") or 0) for e in day_rows)})

    def group(key) -> list[dict]:
        acc: dict[str, dict] = {}
        for e in rows:
            k = key(e)
            g = acc.setdefault(k, {"key": k, "n": 0, "busy": 0.0, "tok": 0, "tps": [], "failed": 0})
            g["n"] += 1
            g["busy"] += float(e.get("d") or 0)
            g["tok"] += int(e.get("tok") or 0)
            if e.get("tps"):
                g["tps"].append(float(e["tps"]))
            if e.get("ok") is False:
                g["failed"] += 1
        res = []
        for g in acc.values():
            g["tps"] = round(statistics.median(g["tps"]), 1) if g["tps"] else None
            res.append(g)
        return sorted(res, key=lambda g: -g["busy"])

    return {
        "models": top,
        "slot": slot,
        "days": out_days,
        "by_model": group(lambda e: str(e.get("model") or "?")),
        "by_purpose": group(lambda e: str(e.get("purpose") or "background")),
        "by_user": group(lambda e: str(e.get("user") or "")),
        "total": {"n": len(rows), "busy": sum(busy.values()),
                  "tok": sum(int(e.get("tok") or 0) for e in rows)},
    }


def _purpose(_, key: str) -> str:
    return _(PURPOSE_LABELS.get(key, PURPOSE_LABELS["background"]))


def timeline_html(_, data: dict, weekday) -> str:
    """The day tracks, axis and legend. `weekday(d)` names a date's weekday."""
    out = ['<div class="pb-tl">']
    ticks = "".join(
        f'<span{" class=minor" if h in (6, 18) else ""} style="left:{h / 24 * 100:.3f}%">{h:02d}:00</span>'
        for h in (0, 6, 12, 18, 24)
    )
    grid = "".join(f'<div class="pb-tl-grid" style="left:{h / 24 * 100:.3f}%"></div>' for h in (6, 12, 18))
    today = data["days"][0]["date"] if data["days"] else None
    for day in data["days"]:
        d = day["date"]
        label = f"{weekday(d)} {d.strftime('%d.%m.')}"
        segs = []
        for b in day["bars"]:
            left = max(0.0, min(b["start"], 1.0)) * 100
            width = max(0.0, min(b["end"], 1.0) - max(b["start"], 0.0)) * 100
            t0 = datetime.fromtimestamp(b["t0"]).strftime("%H:%M")
            t1 = datetime.fromtimestamp(b["t1"]).strftime("%H:%M")
            tip = [f"{t0}–{t1}" if t0 != t1 else t0, b["model"],
                   ", ".join(_purpose(_, p) for p in b["purposes"]),
                   _("{n} requests").format(n=b["n"])]  # TODO i18n-plural
            if b["users"]:
                tip.append(", ".join(b["users"]))
            if b["tok"]:
                tip.append(_("{n} tokens").format(n=_thousands(b["tok"])))
            segs.append(
                f'<div class="pb-tl-seg" style="left:{left:.3f}%;width:{width:.3f}%;'
                f'background:var(--pb-tl-{b["slot"]})" title="{html.escape(" · ".join(tip))}"></div>'
            )
        cls = "pb-tl-day is-today" if d == today else "pb-tl-day"
        out.append(
            f'<div class="pb-tl-row"><div class="{cls}">{html.escape(label)}</div>'
            f'<div class="pb-tl-track">{grid}{"".join(segs)}</div>'
            f'<div class="pb-tl-sum">{_fmt_dur(day["busy"]) if day["n"] else ""}</div></div>'
        )
    out.append(f'<div class="pb-tl-axis"><div></div><div class="pb-tl-ticks">{ticks}</div><div></div></div>')
    legend = [f'<span><i style="background:var(--pb-tl-{data["slot"][m]})"></i>{html.escape(m)}</span>'
              for m in data["models"]]
    if any(v == 0 for v in data["slot"].values()):
        legend.append(f'<span><i style="background:var(--pb-tl-0)"></i>{html.escape(_("Other models"))}</span>')
    out.append(f'<div class="pb-tl-legend">{"".join(legend)}</div></div>')
    return "".join(out)


def table_html(_, rows: list[dict], head: str, name) -> str:
    """One summary table: name, requests, busy time, tokens, median tok/s."""
    body = []
    for g in rows:
        tps = f"{g['tps']:.0f}" if g["tps"] else "–"
        failed = f" ({_('{n} failed').format(n=g['failed'])})" if g["failed"] else ""
        body.append(
            f"<tr><td class='nm'>{name(g['key'])}</td><td class='num'>{g['n']}{html.escape(failed)}</td>"
            f"<td class='num'>{_fmt_dur(g['busy'])}</td>"
            f"<td class='num'>{_thousands(g['tok'])}</td><td class='num'>{tps}</td></tr>"
        )
    return (
        '<div class="pb-tl-wrap"><table class="pb-tl-table"><thead><tr>'
        f"<th>{html.escape(head)}</th><th class='num'>{html.escape(_('Requests'))}</th>"
        f"<th class='num'>{html.escape(_('Busy'))}</th><th class='num'>{html.escape(_('Tokens'))}</th>"
        f"<th class='num'>{html.escape(_('Median tok/s'))}</th></tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def for_viewer(entries: list[dict], admin: bool) -> list[dict]:
    """The history as a viewer may see it: who sent a request is the admin's
    to know only — everyone else gets the entries without their user."""
    if admin:
        return entries
    return [{k: v for k, v in e.items() if k != "user"} for e in entries]


def open_dialog(_) -> None:
    """Build and open the timeline dialog (a child of the page, not the card).
    Per-user detail (tooltips, "By user") only for an admin (`ADMIN_USERS`)."""
    from nicegui import ui

    from services import inference_activity
    from services.admin import current_is_admin

    admin = current_is_admin()
    data = summarize(for_viewer(inference_activity.history(DAYS), admin))

    def weekday(d: date) -> str:
        return [_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")][d.weekday()]

    ui.add_css(CSS)
    with ui.context.client.content:
        dlg = ui.dialog()
    with dlg, ui.card().classes("w-full").style("max-width:920px;width:100%;"):
        with ui.row().classes("items-center w-full no-wrap"):
            ui.label(_("Local inference — last {n} days").format(n=DAYS)).classes(
                "text-base font-semibold flex-1 min-w-0")
            ui.button(icon="close", on_click=dlg.close).props("flat round dense")
        tot = data["total"]
        if not tot["n"]:
            ui.label(_("No requests recorded yet. Every request the app or the worker sends to a "
                       "local model from now on shows up here.")).classes("text-sm").style(
                "color:var(--c-text-2)")
        else:
            ui.label(_("{n} requests · busy {busy} · {tok} tokens").format(
                n=tot["n"], busy=_fmt_dur(tot["busy"]), tok=_thousands(tot["tok"]),
            )).classes("text-sm").style("color:var(--c-text-2)")
        ui.html(timeline_html(_, data, weekday)).classes("w-full")
        ui.label(_("One bar is one burst of requests to one model; hover for details. "
                   "Times are the server's.")).classes("text-xs").style("color:var(--c-text-muted)")
        if tot["n"]:
            views = {
                "model": (_("By model"), lambda: table_html(_, data["by_model"], _("Model"), html.escape)),
                "use": (_("By use"), lambda: table_html(
                    _, data["by_purpose"], _("Use"), lambda k: html.escape(_purpose(_, k)))),
            }
            if admin:
                views["user"] = (_("By user"), lambda: table_html(
                    _, data["by_user"], _("User"), lambda k: html.escape(k or _("System"))))
            shown = {"v": "model"}

            @ui.refreshable
            def table_view() -> None:
                ui.html(views[shown["v"]][1]()).classes("w-full")

            def pick(e) -> None:
                shown["v"] = e.value
                table_view.refresh()

            ui.toggle({k: v[0] for k, v in views.items()}, value="model", on_change=pick).props(
                "dense no-caps unelevated")
            table_view()
    dlg.open()

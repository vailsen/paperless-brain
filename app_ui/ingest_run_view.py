"""The reading run, drawn: what each lane does now, the activity of the last
minutes, and every document's reading and embedding on one time axis
(`pipelines.ingest_job`: `docs`, `samples`).

Pure HTML/SVG strings, redrawn by the card's poll; no colour carries identity
— the lanes and bars are named, the bars differ by shade and pattern.
"""

from __future__ import annotations

import html
import time

#: The two kinds of bar: reading (Docling + model, on the model host) and
#: embedding (this server). Hatched = embedding, so they differ without colour.
_READ_BG = "var(--c-text-2)"
_EMBED_BG = ("repeating-linear-gradient(135deg,var(--c-text-2) 0 3px,"
             "transparent 3px 6px)")


def _fmt_s(secs: float | None) -> str:
    if secs is None:
        return ""
    secs = max(0, int(round(secs)))
    return f"{secs // 60}:{secs % 60:02d}" if secs >= 60 else f"{secs} s"


def activity_svg(_, samples: list, *, span: int = 300, width: int = 640, compact: bool = False,
                 now: float | None = None) -> str:
    """Three lanes over the last `span` seconds: Docling (model host's CPU),
    model (requests in flight on the model host), embedding (this server)."""
    now = now or time.time()
    lanes = [(_("Docling"), lambda s: s[1] == "docling"),
             (_("Model"), lambda s: (s[3] or 0) > 0),
             (_("Embedding"), lambda s: bool(s[2]))]
    lane_h = 9 if compact else 14
    gap = 4 if compact else 6
    label_w = 0 if compact else 78
    h = len(lanes) * (lane_h + gap)
    plot_w = width - label_w
    out = [f'<svg viewBox="0 0 {width} {h + (0 if compact else 14)}" width="100%" '
           f'preserveAspectRatio="none" style="display:block">']
    recent = [s for s in samples if now - s[0] <= span]
    for k, (name, busy) in enumerate(lanes):
        y = k * (lane_h + gap)
        out.append(f'<rect x="{label_w}" y="{y}" width="{plot_w}" height="{lane_h}" rx="2" '
                   'fill="var(--c-border)" opacity="0.45"/>')
        if not compact:
            out.append(f'<text x="0" y="{y + lane_h - 3}" font-size="10" '
                       f'fill="var(--c-text-muted)">{html.escape(name)}</text>')
        start = None
        for i, s in enumerate(recent + [None]):
            on = s is not None and busy(s)
            if on and start is None:
                start = s[0]
            if not on and start is not None:
                end = recent[i - 1][0] + 1.0
                x0 = label_w + plot_w * max(0.0, 1 - (now - start) / span)
                x1 = label_w + plot_w * min(1.0, 1 - (now - end) / span)
                out.append(f'<rect x="{x0:.1f}" y="{y}" width="{max(1.0, x1 - x0):.1f}" '
                           f'height="{lane_h}" rx="2" fill="var(--c-text-2)"/>')
                start = None
    if not compact:
        for frac, lab in ((0, f"−{span // 60} min"), (1, _("now"))):
            x = label_w + plot_w * frac
            anchor = "start" if frac == 0 else "end"
            out.append(f'<text x="{x:.0f}" y="{h + 11}" font-size="9" text-anchor="{anchor}" '
                       f'fill="var(--c-text-muted)">{html.escape(lab)}</text>')
    out.append("</svg>")
    return "".join(out)


def lanes_html(_, j: dict) -> str:
    """The two workers now: what is being read (and at which step), what is
    being embedded, and how many read documents wait between them."""
    docs = j.get("docs") or []
    reading = next((d for d in docs if d["state"] == "reading"), None)
    embedding = next((d for d in docs if d["state"] == "embedding"), None)
    queued = sum(1 for d in docs if d["state"] == "queued")
    now = time.time()

    def card(title: str, sub: str, d: dict | None, line: str, since: float | None) -> str:
        body = (f'<div class="pb-rv-doc">#{d["id"]} {html.escape(d.get("title") or "")}</div>'
                f'<div class="pb-rv-step">{html.escape(line)}'
                + (f' · {_fmt_s(now - since)}' if since else "") + "</div>"
                if d else f'<div class="pb-rv-step">{html.escape(_("idle"))}</div>')
        return (f'<div class="pb-rv-lane"><div class="pb-rv-h">{html.escape(title)}'
                f'<span>{html.escape(sub)}</span></div>{body}</div>')

    tps = j.get("tps")
    read_line = (reading or {}).get("step") or _("starting")
    left = card(_("Reading"), _("model host") + (f" · {tps:.0f} tok/s" if tps else ""),
                reading, read_line, (reading or {}).get("read_start"))
    mid = (f'<div class="pb-rv-q"><div class="pb-rv-arrow">→</div>'
           f'<div>{html.escape(_("{n} waiting").format(n=queued))}</div></div>')
    right = card(_("Embedding"), _("this server"), embedding,
                 _("{n} chunks").format(n=(embedding or {}).get("chunks") or "?"),
                 (embedding or {}).get("embed_start"))
    return f'<div class="pb-rv-lanes">{left}{mid}{right}</div>'


def docs_html(_, docs: list[dict], now: float | None = None) -> str:
    """Every document of the run on one time axis: its reading bar, the wait,
    its embedding bar; the times and what came out beside it."""
    now = now or time.time()
    starts = [d["read_start"] for d in docs if d.get("read_start")]
    if not starts:
        return f'<div class="pb-rv-empty">{html.escape(_("Nothing read yet."))}</div>'
    t0 = min(starts)
    ends = [d.get("embed_end") or d.get("read_end") or now for d in docs if d.get("read_start")]
    running = any(d["state"] in ("reading", "queued", "embedding") for d in docs)
    t1 = max(ends + ([now] if running else [])) or (t0 + 1)
    span = max(1.0, t1 - t0)

    def pct(t: float) -> float:
        return max(0.0, min(100.0, (t - t0) / span * 100))

    names = {"docling": _("PDF text"), "docling_ocr": _("OCR"), "vision": _("vision"), "empty": _("blank")}
    rows = []
    for d in docs:
        bars = ""
        rs, re_ = d.get("read_start"), d.get("read_end") or (now if d["state"] == "reading" else None)
        es, ee = d.get("embed_start"), d.get("embed_end") or (now if d["state"] == "embedding" else None)
        if rs and re_:
            bars += (f'<div class="pb-rv-bar" style="left:{pct(rs):.2f}%;width:{max(0.4, pct(re_) - pct(rs)):.2f}%;'
                     f'background:{_READ_BG}"></div>')
        if re_ and es and d.get("read_end"):
            bars += (f'<div class="pb-rv-wait" style="left:{pct(re_):.2f}%;'
                     f'width:{max(0.0, pct(es) - pct(re_)):.2f}%"></div>')
        elif d["state"] == "queued" and d.get("read_end"):
            bars += (f'<div class="pb-rv-wait" style="left:{pct(d["read_end"]):.2f}%;'
                     f'width:{max(0.0, pct(now) - pct(d["read_end"])):.2f}%"></div>')
        if es and ee:
            bars += (f'<div class="pb-rv-bar" style="left:{pct(es):.2f}%;width:{max(0.4, pct(ee) - pct(es)):.2f}%;'
                     f'background:{_EMBED_BG};border:1px solid var(--c-text-2)"></div>')
        st = d["state"]
        if st == "done":
            routes = d.get("routes") or {}
            how = ", ".join(f"{names.get(k, k)} {v}" for k, v in sorted(routes.items()))
            info = (f'✓ {_fmt_s((d.get("read_end") or 0) - (d.get("read_start") or 0))} + '
                    f'{_fmt_s((d.get("embed_end") or 0) - (d.get("embed_start") or 0))}'
                    f' · {_("{n} chunks").format(n=d.get("chunks") or 0)}' + (f" · {how}" if how else ""))
        elif st == "failed":
            info = "✗ " + (d.get("error") or "")
        elif st == "reading":
            info = d.get("step") or _("reading")
        elif st == "queued":
            info = _("read, waiting for embedding")
        elif st == "embedding":
            info = _("embedding {n} chunks").format(n=d.get("chunks") or "?")
        else:
            info = _("waiting")
        rows.append(
            f'<div class="pb-rv-row is-{st}"><div class="pb-rv-name" title="{html.escape(d.get("title") or "")}">'
            f'#{d["id"]} {html.escape(d.get("title") or "")}</div>'
            f'<div class="pb-rv-track">{bars}</div>'
            f'<div class="pb-rv-info" title="{html.escape(info)}">{html.escape(info)}</div></div>')
    legend = (f'<div class="pb-rv-legend"><span><i style="background:{_READ_BG}"></i>{html.escape(_("reading"))}</span>'
              f'<span><i class="w"></i>{html.escape(_("waiting"))}</span>'
              f'<span><i style="background:{_EMBED_BG};border:1px solid var(--c-text-2)"></i>'
              f'{html.escape(_("embedding"))}</span><span class="t">{_fmt_s(span)}</span></div>')
    return legend + "".join(rows)


RUN_VIEW_CSS = """
.pb-rv-lanes{display:flex;gap:10px;align-items:stretch;flex-wrap:wrap}
.pb-rv-lane{flex:1 1 220px;min-width:0;border:1px solid var(--c-border);border-radius:8px;padding:8px 10px}
.pb-rv-h{font-size:.8rem;font-weight:600;color:var(--c-text);display:flex;gap:6px;align-items:baseline}
.pb-rv-h span{font-weight:400;color:var(--c-text-muted);font-size:.72rem}
.pb-rv-doc{font-size:.8rem;color:var(--c-text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:4px}
.pb-rv-step{font-size:.72rem;color:var(--c-text-2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pb-rv-q{display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:.72rem;
  color:var(--c-text-muted);min-width:64px}
.pb-rv-arrow{font-size:1.2rem;color:var(--c-text-2)}
.pb-rv-legend{display:flex;gap:14px;font-size:.7rem;color:var(--c-text-muted);margin:2px 0 6px}
.pb-rv-legend i{display:inline-block;width:14px;height:8px;border-radius:2px;margin-right:4px;vertical-align:middle}
.pb-rv-legend i.w{height:2px;background:var(--c-text-muted)}
.pb-rv-legend .t{margin-left:auto}
.pb-rv-row{display:grid;grid-template-columns:minmax(8rem,14rem) 1fr minmax(8rem,18rem);gap:10px;
  align-items:center;padding:3px 0;border-top:1px solid var(--c-surface)}
.pb-rv-name,.pb-rv-info{font-size:.75rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.pb-rv-name{color:var(--c-text)}
.pb-rv-info{color:var(--c-text-2)}
.pb-rv-row.is-waiting .pb-rv-name,.pb-rv-row.is-waiting .pb-rv-info{color:var(--c-text-muted)}
.pb-rv-row.is-failed .pb-rv-info{color:var(--c-warn)}
.pb-rv-track{position:relative;height:12px;background:color-mix(in srgb,var(--c-border) 40%,transparent);border-radius:3px}
.pb-rv-bar{position:absolute;top:1px;bottom:1px;border-radius:2px}
.pb-rv-wait{position:absolute;top:5px;height:2px;background:var(--c-text-muted)}
.pb-rv-empty{font-size:.8rem;color:var(--c-text-muted);padding:8px 0}
@media (max-width:600px){.pb-rv-row{grid-template-columns:7rem 1fr}.pb-rv-info{grid-column:1/-1}}
"""

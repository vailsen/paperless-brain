"""The reading run, drawn: what each lane does now and how far it is, the
activity of the last minutes, and every document's Docling / LLM / embedding
phases on one time axis (`pipelines.ingest_job`: `docs`, `samples`).

Pure HTML/SVG strings, redrawn by the card's poll. The three kinds of work
have a colour each, as the user asked — and always a name beside it, and the
embedding a hatch, so nothing rests on colour alone.
"""

from __future__ import annotations

import html
import time

KINDS = ("docling", "llm", "embed")
_FILL = {"docling": "var(--rv-docling)", "llm": "var(--rv-llm)",
         "embed": "repeating-linear-gradient(135deg,var(--rv-embed) 0 3px,"
                  "color-mix(in srgb,var(--rv-embed) 35%,transparent) 3px 6px)"}


def _e(s) -> str:
    return html.escape(str(s or ""))


def doc_link(doc_id, title) -> str:
    """"#12 Title" as a link: a click opens the document dialog
    (`ingest_control.ingestion_section` listens for `data-pb-open`)."""
    return (f'<a class="pb-doc-link" href="#" data-pb-open="{int(doc_id)}">'
            f'#{int(doc_id)} {_e(title)}</a>')


def _fmt_s(secs: float | None) -> str:
    if secs is None:
        return ""
    secs = max(0, int(round(secs)))
    return f"{secs // 60}:{secs % 60:02d}" if secs >= 60 else f"{secs} s"


def lane_names(_, j: dict) -> dict[str, str]:
    """"LLM (qwen3.8)", "Embedding (e5-large)": the lanes by what runs them."""
    llm, emb = j.get("llm") or "", (j.get("embedder") or "").split("/")[-1]
    return {"docling": "Docling",
            "llm": _("LLM ({name})").format(name=llm) if llm else _("LLM"),
            "embed": _("Embedding ({name})").format(name=emb) if emb else _("Embedding")}


def sub_text(_, sub: dict | None) -> str:
    """Where the step stands, in the user's language."""
    if not sub:
        return ""
    s, done, total = sub.get("step"), sub.get("done") or 0, sub.get("total") or 0
    if s == "docling":
        what = _("OCR") if sub.get("ocr") else _("text layer")
        return _("pages {a}–{b} of {n} ({what})").format(
            a=sub.get("first"), b=sub.get("last"), n=total, what=what)
    if s == "number_check":
        return _("checking numbers, page {p} ({k} of {n} scanned pages)").format(
            p=sub.get("page"), k=done + 1, n=total)
    if s == "line_check":
        return _("reading lost lines again, page {p}").format(p=sub.get("page"))
    if s == "vision_page":
        return _("page {p} by vision ({k} of {n})").format(p=sub.get("page"), k=done + 1, n=total)
    if s == "pictures":
        return _("pictures on page {p}").format(p=sub.get("page"))
    if s == "reading":
        if total > 1:
            return _("summary, actions, references: part {k} of {n}").format(k=done + 1, n=total)
        return _("summary, actions, references")
    if s == "summary":
        return _("summary of the parts")
    if s == "close_look":
        return _("a closer look at charts and photos")
    if s == "picture_context":
        return _("linking pictures to the document")
    if s == "chunks":
        k = min(done + 1, total)
        page = sub.get("page")
        if page and done < total:
            return _("chunk {k} of {n}, page {p}").format(k=k, n=total, p=page)
        return _("chunk {k} of {n}").format(k=k, n=total)
    return ""


def _frac(sub: dict | None) -> float | None:
    if not sub or not sub.get("total"):
        return None
    return max(0.0, min(1.0, (sub.get("done") or 0) / sub["total"]))


def activity_svg(_, samples: list, *, span: int = 300, width: int = 640, compact: bool = False,
                 now: float | None = None, names: dict | None = None) -> str:
    """Three lanes over the last `span` seconds: Docling (model host's CPU),
    LLM (requests in flight on the model host), embedding (this server).

    Compact (the card): an SVG without text. Full (the run dialog): HTML rows
    in the document rows' grid, so the lanes share their time track's width and
    the labels keep the page's font size — text inside a stretched SVG grew
    with the screen."""
    now = now or time.time()
    names = names or {}
    lanes = [("docling", lambda s: s[1] == "docling" or (len(s) > 4 and bool(s[4]))),
             ("llm", lambda s: s[1] == "model" or (s[3] or 0) > 0),
             ("embed", lambda s: bool(s[2]))]
    recent = [s for s in samples if now - s[0] <= span]

    def spans(busy) -> list[tuple[float, float]]:
        """(left, right) as fractions of the window, one per busy stretch."""
        out, start = [], None
        for i, s in enumerate(recent + [None]):
            on = s is not None and busy(s)
            if on and start is None:
                start = s[0]
            if not on and start is not None:
                end = recent[i - 1][0] + 1.0
                out.append((max(0.0, 1 - (now - start) / span), min(1.0, 1 - (now - end) / span)))
                start = None
        return out

    if not compact:
        rows = []
        for kind, busy in lanes:
            fill = _FILL[kind]  # the embedding hatched, as in the document rows
            bars = "".join(
                f'<div class="pb-rv-bar" style="left:{a * 100:.2f}%;width:{max(0.3, (b - a) * 100):.2f}%;'
                f'background:{fill}"></div>' for a, b in spans(busy))
            label = names.get(kind, kind)
            rows.append(f'<div class="pb-rv-row"><div class="pb-rv-name" title="{_e(label)}">{_e(label)}</div>'
                        f'<div class="pb-rv-track">{bars}</div><div></div></div>')
        rows.append(f'<div class="pb-rv-axis"><span></span><div><span>−{span // 60} min</span>'
                    f'<span>{_e(_("now"))}</span></div></div>')
        return "".join(rows)

    lane_h, gap = 9, 4
    h = len(lanes) * (lane_h + gap)
    out = [f'<svg viewBox="0 0 {width} {h}" width="100%" style="display:block">']
    for k, (kind, busy) in enumerate(lanes):
        y = k * (lane_h + gap)
        out.append(f'<rect x="0" y="{y}" width="{width}" height="{lane_h}" rx="2" '
                   'fill="var(--c-border)" opacity="0.45"/>')
        for a, b in spans(busy):
            out.append(f'<rect x="{width * a:.1f}" y="{y}" width="{max(1.0, width * (b - a)):.1f}" '
                       f'height="{lane_h}" rx="2" fill="var(--rv-{kind})"/>')
    out.append("</svg>")
    return "".join(out)


def lanes_html(_, j: dict) -> str:
    """The two workers now: what is read (and how far), what is embedded (and
    how far), and how many read documents wait between them."""
    docs = j.get("docs") or []
    names = lane_names(_, j)
    reading = next((d for d in docs if d["state"] == "reading"), None)
    embedding = next((d for d in docs if d["state"] == "embedding"), None)
    queued = sum(1 for d in docs if d["state"] == "queued")
    now = time.time()

    def card(lane: str, title: str, where: str, d: dict | None) -> str:
        head = f'<div class="pb-rv-h">{_e(title)}<span>{_e(where)}</span></div>'
        if not d:
            return f'<div class="pb-rv-lane">{head}<div class="pb-rv-step">{_e(_("idle"))}</div></div>'
        sub = d.get("sub") or {}
        if sub.get("kind") not in (("docling", "llm") if lane == "read" else ("embed",)):
            sub = {}
        kind_now = sub.get("kind") or ("embed" if lane == "embed" else "")
        line = sub_text(_, sub) or (d.get("step") if lane == "read" else "") or _("starting")
        since = d.get("read_start") if lane == "read" else d.get("embed_start")
        tag = (f'<span class="pb-rv-tag k-{kind_now}">{_e(names.get(kind_now, ""))}</span>'
               if kind_now and lane == "read" else "")
        f = _frac(sub)
        bar = (f'<div class="pb-rv-prog"><i class="k-{kind_now}" style="width:{f * 100:.0f}%"></i></div>'
               if f is not None else "")
        return (f'<div class="pb-rv-lane">{head}'
                f'<div class="pb-rv-doc">{doc_link(d["id"], d.get("title"))}</div>'
                f'<div class="pb-rv-step">{tag}{_e(line)}'
                + (f' · {_fmt_s(now - since)}' if since else "") + f'</div>{bar}</div>')

    tps = j.get("tps")
    left = card("read", _("Reading"), _("model host") + (f" · {tps:.0f} tok/s" if tps else ""), reading)
    mid = (f'<div class="pb-rv-q"><div class="pb-rv-arrow">→</div>'
           f'<div>{_e(_("{n} waiting").format(n=queued))}</div></div>')
    right = card("embed", names["embed"], _("this server"), embedding)
    return f'<div class="pb-rv-lanes">{left}{mid}{right}</div>'


def legend_html(_, j: dict) -> str:
    names = lane_names(_, j)
    items = "".join(f'<span><i style="background:{_FILL[k]}"></i>{_e(names[k])}</span>' for k in KINDS)
    if any(d.get("ahead") for d in j.get("docs") or []):
        items += f'<span><i class="ahead"></i>{_e(_("Docling, read ahead"))}</span>'
    return (f'<div class="pb-rv-legend">{items}'
            f'<span><i class="w"></i>{_e(_("waiting for embedding"))}</span></div>')


#: Documents in a run from which its time axis scrolls sideways, and the
#: axis' width per document then.
WIDE_FROM = 30
WIDE_PX_PER_DOC = 28


def docs_html(_, docs: list[dict], now: float | None = None) -> str:
    """Every document of the run on one time axis: its Docling, LLM and
    embedding phases and the wait between; times and what came out beside it."""
    now = now or time.time()
    starts = [d["read_start"] for d in docs if d.get("read_start")] + [
        a for d in docs for a, _b in d.get("ahead") or []]
    if not starts:
        return f'<div class="pb-rv-empty">{_e(_("Nothing read yet."))}</div>'
    t0 = min(starts)
    ends = [d.get("embed_end") or d.get("read_end") or now for d in docs if d.get("read_start")]
    running = any(d["state"] in ("reading", "queued", "embedding") for d in docs)
    t1 = max(ends + ([now] if running else []))
    span = max(1.0, t1 - t0)

    def pct(t: float) -> float:
        return max(0.0, min(100.0, (t - t0) / span * 100))

    def seg(a: float, b: float, kind: str) -> str:
        return (f'<div class="pb-rv-bar" style="left:{pct(a):.2f}%;width:{max(0.3, pct(b) - pct(a)):.2f}%;'
                f'background:{_FILL[kind]}"></div>')

    names = {"docling": _("PDF text"), "docling_ocr": _("OCR"), "vision": _("vision"), "empty": _("blank")}
    # From `WIDE_FROM` begun documents the time axis grows with the run and scrolls
    # sideways (in the run view's own scroll box, which keeps the newest end
    # in view); name and info stay at the edges. Squeezed into the dialog,
    # a hundred documents' bars were slivers.
    # Counted are the documents the run has begun: a run of a hundred starts
    # narrow and widens as it goes.
    begun = sum(1 for d in docs if d.get("read_start") or d.get("ahead"))
    grid = ""
    if begun >= WIDE_FROM:
        grid = (f' style="grid-template-columns:minmax(9rem,16rem) '
                f'{begun * WIDE_PX_PER_DOC}px minmax(9rem,26rem)"')
    wide = " is-wide" if grid else ""
    rows = []
    for d in docs:
        st = d["state"]
        bars = ""
        rs = d.get("read_start")
        re_ = d.get("read_end") or (now if st == "reading" else None)
        # The reading bar: muted where no phase was reported (download,
        # precheck), each reported phase in its colour on top.
        if rs and re_:
            bars += (f'<div class="pb-rv-bar base" style="left:{pct(rs):.2f}%;'
                     f'width:{max(0.3, pct(re_) - pct(rs)):.2f}%"></div>')
        # Docling converting it ahead, while the model read the one before.
        for a, b in d.get("ahead") or []:
            bars += (f'<div class="pb-rv-bar ahead" style="left:{pct(a):.2f}%;'
                     f'width:{max(0.3, pct(b or now) - pct(a)):.2f}%"></div>')
        for kind, a, b in d.get("phases") or []:
            if kind in _FILL:
                bars += seg(a, b or now, kind)
        if d.get("read_end"):
            wait_end = d.get("embed_start") or (now if st == "queued" else None)
            if wait_end:
                bars += (f'<div class="pb-rv-wait" style="left:{pct(d["read_end"]):.2f}%;'
                         f'width:{max(0.0, pct(wait_end) - pct(d["read_end"])):.2f}%"></div>')
        if st == "done":
            routes = d.get("routes") or {}
            how = ", ".join(f"{names.get(k, k)} {v}" for k, v in sorted(routes.items()))
            n_chunks = d.get("chunks") or 0
            # TODO i18n-plural: two msgids until ngettext exists
            chunks = _("1 chunk") if n_chunks == 1 else _("{n} chunks").format(n=n_chunks)
            info = (f'{_fmt_s((d.get("read_end") or 0) - (d.get("read_start") or 0))} + '
                    f'{_fmt_s((d.get("embed_end") or 0) - (d.get("embed_start") or 0))}'
                    f' · {chunks}' + (f" · {how}" if how else ""))
            # Ahead is only what Docling did before this document's reading
            # began: the first document's conversion, and the part the reading
            # waited for, ran while nothing else did.
            rs0 = d.get("read_start") or now
            ahead_s = sum(max(0.0, min(b or now, rs0) - a) for a, b in d.get("ahead") or [])
            if ahead_s >= 0.5:
                info += " · " + _("Docling ahead {t}").format(t=_fmt_s(ahead_s))
            mark = '<span class="pb-rv-ok">✓</span>'
        elif st == "failed":
            info, mark = d.get("error") or "", '<span class="pb-rv-bad">✗</span>'
        elif st in ("reading", "embedding"):
            info = sub_text(_, d.get("sub")) or d.get("step") or ""
            mark = '<span class="pb-rv-spin"></span>'
        elif st == "queued":
            info, mark = _("read, waiting for embedding"), ""
        else:
            info, mark = _("waiting"), ""
        rows.append(
            f'<div class="pb-rv-row is-{st}{wide}"{grid}><div class="pb-rv-name" title="{_e(d.get("title"))}">'
            f'{mark}{doc_link(d["id"], d.get("title"))}</div>'
            f'<div class="pb-rv-track">{bars}</div>'
            f'<div class="pb-rv-info" title="{_e(info)}">{_e(info)}</div></div>')
    axis = (f'<div class="pb-rv-axis{wide}"{grid}><span></span><div><span>0</span>'
            f'<span>{_fmt_s(span)}</span></div></div>')
    return "".join(rows) + axis


RUN_VIEW_CSS = """
:root{--rv-docling:#338ced;--rv-llm:#e76624;--rv-embed:#00a888}
body.body--light{--rv-docling:#257de0;--rv-llm:#d9601f;--rv-embed:#00916f}
.pb-rv-lanes{display:flex;gap:10px;align-items:stretch;flex-wrap:wrap}
.pb-rv-lane{flex:1 1 260px;min-width:0;border:1px solid var(--c-border);border-radius:8px;padding:8px 10px}
.pb-rv-h{font-size:.8rem;font-weight:600;color:var(--c-text);display:flex;gap:6px;align-items:baseline}
.pb-rv-h span{font-weight:400;color:var(--c-text-muted);font-size:.72rem}
.pb-rv-doc{font-size:.8rem;color:var(--c-text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:4px}
.pb-rv-step{font-size:.72rem;color:var(--c-text-2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.pb-rv-tag{display:inline-block;font-size:.66rem;padding:0 6px;border-radius:8px;margin-right:6px;border:1px solid currentColor}
.pb-rv-tag.k-docling{color:var(--rv-docling)}.pb-rv-tag.k-llm{color:var(--rv-llm)}.pb-rv-tag.k-embed{color:var(--rv-embed)}
.pb-rv-prog{height:4px;border-radius:2px;background:color-mix(in srgb,var(--c-border) 60%,transparent);margin-top:6px;overflow:hidden}
.pb-rv-prog i{display:block;height:100%;transition:width .6s}
.pb-rv-prog i.k-docling{background:var(--rv-docling)}.pb-rv-prog i.k-llm{background:var(--rv-llm)}
.pb-rv-prog i.k-embed{background:var(--rv-embed)}
.pb-rv-q{display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:.72rem;
  color:var(--c-text-muted);min-width:64px}
.pb-rv-arrow{font-size:1.2rem;color:var(--c-text-2)}
.pb-rv-legend{display:flex;gap:14px;flex-wrap:wrap;font-size:.72rem;color:var(--c-text-2);margin:2px 0 6px}
.pb-rv-legend i{display:inline-block;width:16px;height:9px;border-radius:2px;margin-right:5px;vertical-align:middle}
.pb-rv-legend i.w{height:2px;background:var(--c-text-muted)}
.pb-rv-row{display:grid;grid-template-columns:minmax(9rem,16rem) 1fr minmax(9rem,26rem);gap:10px;
  align-items:center;padding:4px 6px;border-radius:4px}
.pb-rv-row.is-reading,.pb-rv-row.is-embedding{background:var(--c-accent-soft)}
.pb-rv-row.is-done{opacity:.55}
.pb-rv-row.is-waiting{opacity:.45}
.pb-rv-name,.pb-rv-info{font-size:.75rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.pb-rv-name{color:var(--c-text)}
.pb-rv-info{color:var(--c-text-2)}
.pb-rv-row.is-failed .pb-rv-info{color:var(--c-warn)}
.pb-rv-ok{color:var(--c-ok);font-weight:700;margin-right:5px}
.pb-rv-bad{color:var(--c-warn);font-weight:700;margin-right:5px}
.pb-rv-spin{display:inline-block;width:9px;height:9px;margin-right:6px;border-radius:50%;box-sizing:border-box;
  border:2px solid var(--c-text-2);border-top-color:transparent;animation:pb-rv-spin 1s linear infinite;vertical-align:-1px}
@keyframes pb-rv-spin{to{transform:rotate(360deg)}}
.pb-rv-track{position:relative;height:12px;background:color-mix(in srgb,var(--c-border) 40%,transparent);border-radius:3px}
.pb-rv-bar{position:absolute;top:1px;bottom:1px;border-radius:2px}
.pb-rv-bar.base{background:var(--c-text-muted);opacity:.45}
.pb-rv-bar.ahead,.pb-rv-legend i.ahead{background:color-mix(in srgb,var(--rv-docling) 35%,transparent);
  box-shadow:inset 0 0 0 1px var(--rv-docling)}
.pb-rv-wait{position:absolute;top:5px;height:2px;background:var(--c-text-muted)}
.pb-rv-axis{display:grid;grid-template-columns:minmax(9rem,16rem) 1fr minmax(9rem,26rem);gap:10px;padding:0 6px;
  font-size:.68rem;color:var(--c-text-muted)}
.pb-rv-axis div{display:flex;justify-content:space-between}
.pb-doc-link{color:inherit;text-decoration:none;cursor:pointer}
.pb-doc-link:hover{text-decoration:underline}
.pb-rv-row.is-wide,.pb-rv-axis.is-wide{width:max-content;min-width:100%}
.pb-rv-row.is-wide>.pb-rv-name,.pb-rv-row.is-wide>.pb-rv-info,.pb-rv-axis.is-wide>span{position:sticky;z-index:1;
  background:var(--c-surface)}
.pb-rv-row.is-wide>.pb-rv-name,.pb-rv-axis.is-wide>span{left:0}
.pb-rv-row.is-wide>.pb-rv-info{right:0}
.pb-rv-empty{font-size:.8rem;color:var(--c-text-muted);padding:8px 0}
@media (max-width:600px){.pb-rv-row,.pb-rv-axis{grid-template-columns:7rem 1fr}.pb-rv-info{grid-column:1/-1}}
"""

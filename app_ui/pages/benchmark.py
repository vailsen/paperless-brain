"""/benchmark — the same questions to every model, scored in code.

A run asks every test the user may see (the admin's tests on documents they
can open, plus their own) as one headless chat turn each, on the archive as it
was at their first run (`services/benchmark`). Results are keyed by model id.

Views: the catalog of tested models (one row per model, its latest valid run,
click for the details), quality against speed, a heat map of categories or
tests by model, the run details (every answer with what was checked), and the
tests. Charts are plain HTML and SVG on the theme tokens: one accent hue for
magnitude, check / cross icons with words for pass and fail.
"""

from __future__ import annotations

import html
import json
import logging
import math
import time

from nicegui import app as ng_app
from nicegui import ui

from app_ui.layout import page_layout, require_auth
from app_ui.markdown_extras import MD_EXTRAS
from i18n import get_translator
from services import sampling
from services.benchmark import runner, store, testset
from services.benchmark.score import PASS

log = logging.getLogger(__name__)

_CSS = """<style>
.bm-wrap { max-width: 1080px; margin: 0 auto; width: 100%; min-width: 0; }
/* A wide screen: the tables take its width (the heat map's questions most of all). */
@media (min-width: 1280px) { .bm-wrap { max-width: min(1800px, 100%); }
  .bm-heat:not(.bm-temp) th.rowh { max-width: 38vw; } }
/* "Where models differ" is as wide as its table, up to the page: stretched, a few
   models stood at the far right, a screen away from their row's name. */
.bm-card.bm-fit { width: fit-content; min-width: min(100%, 480px); max-width: 100%; }
/* Run controls stay at reading width on a wide screen; only the results take it. */
.bm-narrow { max-width: 1080px; }
.bm-narrow .bm-pick { max-width: 520px; }
.bm-card { background: var(--c-surface); border: 1px solid var(--c-border); border-radius: 10px; width: 100%;
           min-width: 0; }
.bm-muted { color: var(--c-text-muted); }
.bm-mono { font-family: ui-monospace, monospace; font-size: 12px; overflow-wrap: anywhere; word-break: break-all; }
.bm-row { display: grid;
          grid-template-columns: 24px minmax(0, 1.3fr) minmax(100px, 1.5fr) 52px 48px 58px 64px 58px 58px 48px 60px
                                 52px 58px;
          gap: 10px; align-items: center; padding: 9px 12px; cursor: pointer; border-top: 1px solid var(--c-border); }
.bm-row:first-child { border-top: 0; }
/* Grouped by model: its other settings follow under a dashed line, the name muted. */
.bm-row.bm-sub { border-top: 1px dashed var(--c-border); }
.bm-row.bm-sub .nm > span, .bm-row.bm-sub .big { color: var(--c-text-muted); }
.bm-row.bm-sub .bm-fill { opacity: .4; }
/* A batch's single runs, unfolded under its mean. */
.bm-row.bm-run { border-top: 0; padding-top: 4px; padding-bottom: 4px; background: var(--c-surface-2); }
.bm-row.bm-run .name, .bm-row.bm-run .big { font-size: 12px; color: var(--c-text-2); }
.bm-row.bm-run .bm-fill { opacity: .55; }
.bm-row.bm-run .bm-track { height: 6px; } .bm-row.bm-run .bm-fill { height: 6px; }
.bm-exp { cursor: pointer; font-size: 11px; color: var(--c-text-muted); padding: 0 4px; border-radius: 4px;
          border: 1px solid var(--c-border); white-space: nowrap; flex-shrink: 0; user-select: none; }
.bm-exp:hover, .bm-exp.open { color: var(--c-text); border-color: var(--c-text-muted); }
/* Mean ± standard deviation on the score bar. */
.bm-sd { position: absolute; top: -2px; bottom: -2px; border-left: 1.5px solid var(--c-text-2);
         border-right: 1.5px solid var(--c-text-2); background: color-mix(in srgb, var(--c-text) 14%, transparent); }
/* The chart and the settings table side by side when both fit. */
.bm-pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 480px), 1fr)); gap: 12px;
           width: 100%; align-items: start; }
.bm-svg .eb { stroke-width: 1.5; opacity: .6; } .bm-svg .rl { stroke-width: 1; opacity: .35; }
/* Hovering a mark or a legend entry picks out its model's family (every
   setting, run and line); the rest fades. One rule per colour slot. */
.bm-chart .fam { transition: opacity .15s; }
.bm-chart:has(.f0:hover) .fam:not(.f0) { opacity: .12; }
.bm-chart:has(.f1:hover) .fam:not(.f1) { opacity: .12; }
.bm-chart:has(.f2:hover) .fam:not(.f2) { opacity: .12; }
.bm-chart:has(.f3:hover) .fam:not(.f3) { opacity: .12; }
.bm-chart:has(.f4:hover) .fam:not(.f4) { opacity: .12; }
.bm-chart:has(.f5:hover) .fam:not(.f5) { opacity: .12; }
.bm-chart:has(.f6:hover) .fam:not(.f6) { opacity: .12; }
.bm-chart:has(.f7:hover) .fam:not(.f7) { opacity: .12; }
.bm-chart:has(.f8:hover) .fam:not(.f8) { opacity: .12; }
.bm-leg.off { opacity: .4; } .bm-leg.off .n { text-decoration: line-through; }
.bm-svg .one { opacity: .45; } .bm-svg g:hover .one { opacity: 1; }
/* Heat map: a model's other settings are dimmed, its best (first) one is not. */
.bm-heat td.dim, .bm-heat th.dim { opacity: .45; }
.bm-heat td.best { box-shadow: inset 0 0 0 2px var(--c-text); font-weight: 600; }
.bm-svg .tline { fill: none; stroke-width: 1.5; stroke-dasharray: 4 3; opacity: .7; }
.bm-svg .tline.s1 { stroke: var(--bm-s1); } .bm-svg .tline.s2 { stroke: var(--bm-s2); }
.bm-svg .tline.s3 { stroke: var(--bm-s3); } .bm-svg .tline.s4 { stroke: var(--bm-s4); }
.bm-svg .tline.s5 { stroke: var(--bm-s5); } .bm-svg .tline.s6 { stroke: var(--bm-s6); }
.bm-svg .tline.s7 { stroke: var(--bm-s7); } .bm-svg .tline.s8 { stroke: var(--bm-s8); }
.bm-svg .tline.s0 { stroke: var(--c-text-muted); }
.bm-row:hover { background: var(--c-surface-2); }
.bm-row .rank { color: var(--c-text-muted); font-variant-numeric: tabular-nums; text-align: right; }
.bm-row .name { min-width: 0; } .bm-row .name > div { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.bm-row .num { text-align: right; font-variant-numeric: tabular-nums; color: var(--c-text-2); font-size: 13px; }
.bm-row .num.is-sort { color: var(--c-text); font-weight: 600; }
.bm-row .big { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; color: var(--c-text); }
.bm-bar-head { display: flex; justify-content: space-between; gap: 8px; }
.bm-row .bm-bar-score { font-size: 11px; font-variant-numeric: tabular-nums; min-width: 2.2em; text-align: right; }
.bm-head { cursor: default; font-size: 11px; color: var(--c-text-muted); padding-top: 6px; padding-bottom: 6px; }
.bm-head:hover { background: none; }
.bm-row.bm-head > span { font-size: 11px; color: var(--c-text-muted); }
.bm-head [data-bm-sort] { cursor: pointer; user-select: none; }
.bm-row.bm-head [data-bm-sort]:hover, .bm-row.bm-head .is-sort { color: var(--c-text); }
.bm-row .nm { display: flex; align-items: center; gap: 6px; }
.bm-row .nm > span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; min-width: 0; }
.bm-row .nm > svg { flex-shrink: 0; }
@media (min-width: 701px) { .bm-sort-sm { display: none !important; } }
.bm-track { height: 10px; border-radius: 0 4px 4px 0; background: var(--c-surface-3); position: relative; }
.bm-fill { height: 10px; border-radius: 0 4px 4px 0; background: var(--c-accent); }
.bm-pass-line { position: absolute; top: -3px; bottom: -3px; width: 0; border-left: 1px dashed var(--c-text-muted); }
/* A phone: each model is a small card — name, score bar, and every metric in a
   strip below (the sorted one stands out); the column heads become sort chips. */
.bm-row .stats { display: none; }
.bm-chips { display: flex; gap: 6px; overflow-x: auto; padding: 2px 0 4px; scrollbar-width: none; }
.bm-chips::-webkit-scrollbar { display: none; }
.bm-chip { flex-shrink: 0; font-size: 12px; padding: 4px 10px; border-radius: 999px; cursor: pointer;
           border: 1px solid var(--c-border); color: var(--c-text-2); background: var(--c-surface);
           user-select: none; white-space: nowrap; }
.bm-chip.is-sort { background: var(--c-accent-soft); border-color: var(--c-accent-border);
                   color: var(--c-accent-text); font-weight: 600; }
@media (max-width: 700px) {
  .bm-row { grid-template-columns: 22px minmax(0, 1fr); row-gap: 8px; padding: 12px; align-items: start; }
  .bm-row.bm-head { display: none; }
  .bm-row.bm-head + .bm-row { border-top: 0; }
  .bm-row .num { display: none; }
  .bm-row .rank { padding-top: 1px; }
  .bm-row .bar { grid-column: 2; }
  .bm-row .stats { grid-column: 2; display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px;
                   background: var(--c-surface-2); border-radius: 8px; padding: 6px 4px; }
  .bm-row .st { display: flex; flex-direction: column; align-items: center; min-width: 0; padding: 2px 0;
                border-radius: 6px; }
  .bm-row .st b { font-size: 13px; font-weight: 500; font-variant-numeric: tabular-nums; color: var(--c-text-2);
                  white-space: nowrap; }
  .bm-row .st span { font-size: 10.5px; color: var(--c-text-muted); max-width: 100%; overflow: hidden;
                     white-space: nowrap; text-overflow: ellipsis; }
  .bm-row .st.is-sort { background: var(--c-surface); }
  .bm-row .st.is-sort b { color: var(--c-accent-text); font-weight: 700; }
  .bm-row .st.is-sort span { color: var(--c-text-2); }
}
.bm-scroll { overflow-x: auto; width: 100%; max-width: 100%; }
.bm-heat { border-collapse: separate; border-spacing: 2px; font-size: 12px; }
.bm-heat th { font-weight: 500; color: var(--c-text-2); padding: 2px 6px; white-space: nowrap; }
.bm-heat th.rowh { text-align: left; max-width: 280px; overflow: hidden; text-overflow: ellipsis; }
.bm-heat th.colh { max-width: 120px; overflow: hidden; text-overflow: ellipsis; vertical-align: bottom; }
.bm-heat td { width: 54px; min-width: 54px; height: 26px; text-align: center; border-radius: 4px; cursor: pointer;
              font-variant-numeric: tabular-nums; }
.bm-heat td.none { background: transparent; border: 1px dashed var(--c-border); cursor: default; }
.bm-tile { background: var(--c-surface-2); border-radius: 8px; padding: 10px 12px; min-width: 120px; flex: 1 1 120px; }
.bm-tile .v { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--c-text); }
.bm-tile .k { font-size: 11px; color: var(--c-text-muted); }
/* Pass / fail is a state: the one place here an icon is coloured (always with a word). */
body .bm-ok, body .q-expansion-item .q-icon.bm-ok { color: var(--c-ok) !important; }
body .bm-bad, body .q-expansion-item .q-icon.bm-bad { color: var(--c-warn) !important; }
.bm-svg text { fill: var(--c-text-muted); font-size: 11px; }
.bm-svg .grid { stroke: var(--c-border); stroke-width: 1; }
.bm-models { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 2px 16px;
             max-height: 320px; overflow-y: auto; min-width: 0; padding: 6px 8px; border-radius: 8px;
             background: var(--c-surface-2); }
.bm-models-h { grid-column: 1 / -1; font-size: 11px; color: var(--c-text-muted); margin: 8px 0 0 2px;
               border-bottom: 1px solid var(--c-border); padding-bottom: 2px; }
.bm-models-h:first-child { margin-top: 0; }
.bm-models-c { min-width: 0; overflow-wrap: anywhere; }
.bm-svg .hit { fill: transparent; cursor: pointer; }
.bm-svg [data-bm-open] { cursor: pointer; }
/* Model series: colour + shape (marker_svg). Dark is the default theme. */
:root { --bm-s1: #338ced; --bm-s2: #e76624; --bm-s3: #00a888; --bm-s4: #9887ef;
        --bm-s5: #e24d8b; --bm-s6: #0aac23; --bm-s7: #eb6263; --bm-s8: #d28e05; }
body.body--light { --bm-s1: #257de0; --bm-s2: #f47230; --bm-s3: #00b894; --bm-s4: #6a4ce2;
                   --bm-s5: #ee7fac; --bm-s6: #008a17; --bm-s7: #ec4647; --bm-s8: #f2a600; }
.bm-svg .mk { stroke: var(--c-surface); stroke-width: 2px; fill: var(--c-text-muted); }
.bm-svg .mk.s1 { fill: var(--bm-s1); } .bm-svg .mk.s2 { fill: var(--bm-s2); } .bm-svg .mk.s3 { fill: var(--bm-s3); }
.bm-svg .mk.s4 { fill: var(--bm-s4); } .bm-svg .mk.s5 { fill: var(--bm-s5); } .bm-svg .mk.s6 { fill: var(--bm-s6); }
.bm-svg .mk.s7 { fill: var(--bm-s7); } .bm-svg .mk.s8 { fill: var(--bm-s8); }
.bm-svg g:hover .mk { stroke: var(--c-text); }
.bm-legend-list { display: flex; flex-wrap: wrap; gap: 6px 16px; }
.bm-leg { display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 12px; min-width: 0; }
.bm-leg .n { color: var(--c-text-2); overflow-wrap: anywhere; }
.bm-leg .v { color: var(--c-text-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
.bm-leg:hover .n { color: var(--c-text); }
.bm-legend { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--c-text-muted); }
.bm-legend .ramp { width: 120px; height: 8px; border-radius: 4px;
  background: linear-gradient(90deg, color-mix(in srgb, var(--c-text-muted) 6%, var(--c-surface-2)), var(--c-text-muted)); }
.bm-answer { font-size: 13px; max-width: 100%; overflow-x: auto; }
.bm-answer a[href^="#pbdoc-"], a.bm-doclink { color: var(--c-accent-text); text-decoration: underline;
  text-underline-offset: 2px; cursor: pointer; white-space: nowrap; }
.bm-note { background: var(--c-surface-2); }
.bm-check { font-size: 13px; display: flex; gap: 6px; align-items: baseline; }
</style>"""


def _secs(ms: int | float | None) -> str:
    s = (ms or 0) / 1000
    if s < 90:
        return f"{s:.1f} s"
    return f"{s / 60:.1f} min"


def _pct(x: float | None) -> str:
    """A score 0–1 as points with one decimal: "87.5"."""
    return f"{(x or 0) * 100:.1f}"


def series_colour(mark) -> str:
    """The CSS colour of a model's mark (`series_of`); the accent past the palette."""
    colour = mark[0] if isinstance(mark, tuple) else mark
    return f"var(--bm-s{colour + 1})" if colour < SERIES else "var(--c-accent)"


def _heat_style(score: float, colour: str = "var(--c-accent)") -> str:
    # Squared: most scores sit between 60 and 100, and a linear ramp made
    # them all the same dark blue. The hue is the model's (its chart colour).
    p = int(6 + (score ** 2) * 94)
    ink = "#fff" if p > 58 else "var(--c-text)"
    return f"background: color-mix(in srgb, {colour} {p}%, var(--c-surface-2)); color: {ink};"


_DOC_EVENT = "pb_bench_doc"
# One delegated listener for everything clickable inside ui.html: its sanitizer
# (DOMPurify) strips inline onclick, so a heatmap cell or a chart dot carries a
# data attribute instead — inline handlers made them dead everywhere.
# A reference in an answer and a "Cites #id" line are plain anchors; a tap
# opens the document's detail view for cross-checking.
_DOC_CLICK_JS = (
    "<script>document.addEventListener('click',function(e){"
    "if(!e.target.closest)return;"
    "var so=e.target.closest('[data-bm-sort]');"
    "if(so){e.stopPropagation();emitEvent('bench_sort',so.getAttribute('data-bm-sort'));return;}"
    "var hd=e.target.closest('[data-bm-hide]');"
    "if(hd){e.stopPropagation();emitEvent('bench_hide',hd.getAttribute('data-bm-hide'));return;}"
    "var x=e.target.closest('[data-bm-expand]');"
    "if(x){e.stopPropagation();emitEvent('bench_expand',x.getAttribute('data-bm-expand'));return;}"
    "var c=e.target.closest('[data-bm-cell]');"
    "if(c){emitEvent('bench_cell',JSON.parse(c.getAttribute('data-bm-cell')));return;}"
    "var o=e.target.closest('[data-bm-open]');"
    "if(o){emitEvent('bench_open',o.getAttribute('data-bm-open'));return;}"
    "var a=e.target.closest('.bm-answer a[href^=\"#pbdoc-\"],a.bm-doclink');if(!a)return;"
    "e.preventDefault();e.stopPropagation();"
    "emitEvent('" + _DOC_EVENT + "',parseInt(a.getAttribute('href').slice(7),10));"
    "},true);</script>"
)


# The page never jumps to the top when a part of it is redrawn. Every control
# (sort, group, chart axis and layers, legend, heat map, expand, model ticks) and
# the 1.5 s poll during a run rebuild a refreshable; while the old children are
# gone the page is shorter for a moment, and the browser clamps its scroll to the
# top. So: the page keeps its height while a redraw is under way (`min-height`
# set in the MutationObserver, before layout), the window goes back to where the
# reader was, and so does every inner scroll box (`bm-*`, by class and order).
# Only the reader's own scrolling (wheel, touch, keys, scrollbar) moves the
# remembered position; opening a run goes to the top on purpose (`__bmTop`).
_KEEP_SCROLL_JS = """<script>(function(){
var Y=window.scrollY,H=0,pinned=0,userAt=0,t=null,boxes={},ro=null,rootEl=null;
function user(){userAt=Date.now();}
window.addEventListener('wheel',user,{passive:true,capture:true});
window.addEventListener('touchmove',user,{passive:true,capture:true});
window.addEventListener('keydown',function(e){if(/^(Arrow|Page|Home|End| )/.test(e.key)||e.key===' ')user();},true);
window.addEventListener('pointerdown',function(e){if(e.target===document.documentElement)user();},true);
function mayTrack(){return !pinned||Date.now()-userAt<500;}
function key(el){var c=String(el.className||'').split(/\\s+/).filter(function(x){return x.indexOf('bm-')===0;})[0];
 if(!c)return null;return c+'#'+Array.prototype.indexOf.call(document.getElementsByClassName(c),el);}
document.addEventListener('scroll',function(e){
 if(!mayTrack())return;
 var el=e.target;if(el===document||el===document.documentElement||el===document.body){Y=window.scrollY;return;}
 var k=el.nodeType===1&&key(el);if(k)boxes[k]=[el.scrollTop,el.scrollLeft];},true);
function root(){var r=document.querySelector('.bm-wrap');
 if(r&&r!==rootEl){rootEl=r;if(ro)ro.disconnect();ro=new ResizeObserver(function(){if(!pinned)H=r.offsetHeight;});
  ro.observe(r);H=r.offsetHeight;}return r;}
function restore(){
 if(Date.now()-userAt>500&&Math.abs(window.scrollY-Y)>1)window.scrollTo(0,Y);
 Object.keys(boxes).forEach(function(k){var p=k.lastIndexOf('#'),els=document.getElementsByClassName(k.slice(0,p)),
  el=els[+k.slice(p+1)];if(el){var v=boxes[k];if(el.scrollTop!==v[0])el.scrollTop=v[0];if(el.scrollLeft!==v[1])el.scrollLeft=v[1];}});}
new MutationObserver(function(ms){
 var r=root();if(!r)return;
 if(!ms.some(function(m){return r.contains(m.target);}))return;
 if(!pinned&&H)r.style.minHeight=H+'px';
 pinned=Date.now();restore();
 requestAnimationFrame(function(){restore();requestAnimationFrame(restore);});
 clearTimeout(t);t=setTimeout(function(){r.style.minHeight='';pinned=0;H=r.offsetHeight;Y=window.scrollY;},800);
}).observe(document.body,{childList:true,subtree:true,characterData:true});
window.__bmTop=function(){Y=0;boxes={};window.scrollTo(0,0);};
})();</script>"""


def _plain_refs(text: str) -> str:
    """Reference markers as readable links to the document: `[^937-p2]` → `#937 p.2`."""
    from services.citations import CITE_RE

    def link(m) -> str:
        label = f"#{m.group(1)}" + (f" p.{m.group(2)}" if m.group(2) else "")
        return f" [{label}](#pbdoc-{m.group(1)})"

    return CITE_RE.sub(link, text or "")


_STAT_KEYS = ("passed", "sd", "speed", "total", "ttft", "load", "tools", "tokens", "tps", "pps")

# The chart's x-axis (pref `bench_x`): any measure of the ranking but the score.
# Times are in seconds; tps / pps (writing / reading the prompt) are the only
# ones where more is better.
X_METRICS = ("median", "total", "ttft", "load", "tools", "tokens", "tps", "pps")
X_HIGHER_BETTER = frozenset({"tps", "pps"})
_X_TIMES = frozenset({"median", "total", "ttft", "load"})


def tok_rate(r: dict, kind: str = "out") -> float | None:
    """Tokens per second: written (`out`, after each round's first token) or
    read from the prompt (`prefill`, evaluated tokens until the first token —
    a prefix from the server's cache is not read again). None for runs from
    before these were measured, or a backend that reports no counts."""
    tok, ms = ((r.get("gen_tokens"), r.get("gen_ms")) if kind == "out"
               else (r.get("prefill_tokens"), r.get("prefill_ms")))
    return tok / ms * 1000 if tok and ms else None


def metric_value(r: dict, key: str = "median") -> float | None:
    """A row's value on the chart's x-axis (`X_METRICS`); None: not measured."""
    n = max(r.get("done") or 0, 1)
    if key == "median":
        return (r.get("median_ms") or 0) / 1000
    if key == "total":
        return (r.get("total_ms") or 0) / 1000
    if key == "ttft":
        return (r.get("median_ttft_ms") or 0) / 1000 or None
    if key == "load":
        return (r.get("load_ms") or 0) / 1000 or None
    if key == "tools":
        return (r.get("tool_calls") or 0) / n
    if key == "tokens":
        return (r.get("out_tokens") or 0) / n
    if key == "tps":
        return tok_rate(r, "out")
    if key == "pps":
        return tok_rate(r, "prefill")
    raise KeyError(key)


def metric_text(r: dict, key: str = "median") -> str:
    v = metric_value(r, key)
    if v is None:
        return "–"
    if key in _X_TIMES:
        return _secs(v * 1000)
    if key == "tools":
        return f"{v:.1f}"
    return f"{v:,.0f}" + (" tok/s" if key in X_HIGHER_BETTER else "")


def settings_text(r: dict, _) -> str:
    """What a run sent, e.g. "T 0.6 · thinking off"; "model defaults" when it
    sent nothing — the model ran with its own values."""
    st = store.run_settings(r)
    return sampling.label(st.get("sent"), st.get("think")) or _("model defaults")


def _sd_text(r: dict) -> str:
    """The spread of a batch's scores in points ("±4"); "–" for a single run."""
    return f"±{(r.get('sd') or 0) * 100:.1f}" if (r.get("runs") or 1) > 1 else "–"


def _cells(r: dict) -> dict[str, str]:
    n = max(r["done"] or 0, 1)
    return {"passed": f"{_count(r['passed'])}/{r['done']}", "sd": _sd_text(r),
            "speed": _secs(r["median_ms"]), "total": _secs(r.get("total_ms")),
            "ttft": _secs(r["median_ttft_ms"]),
            "load": _secs(r["load_ms"]) if r.get("load_ms") else "–",
            "tools": f"{(r['tool_calls'] or 0) / n:.1f}",
            "tokens": f"{(r['out_tokens'] or 0) / n:,.0f}",
            "tps": f"{v:,.0f}" if (v := tok_rate(r, "out")) else "–",
            "pps": f"{v:,.0f}" if (v := tok_rate(r, "prefill")) else "–"}


def bar_value(r: dict, key: str = "score") -> float | None:
    """The length of a row's bar for the ranking's sort key (`_SORT_KEYS`):
    score, passed share and spread in points; times in ms; tools and tokens per
    test; speeds in tok/s. None: not measured."""
    n = max(r.get("done") or 0, 1)
    if key == "score":
        return (r.get("score") or 0) * 100
    if key == "passed":
        return (r.get("passed") or 0) / n * 100 if r.get("done") else None
    if key == "sd":
        return (r.get("sd") or 0) * 100 if (r.get("runs") or 1) > 1 else None
    if key == "speed":
        return r.get("median_ms") or None
    if key == "total":
        return r.get("total_ms") or None
    if key == "ttft":
        return r.get("median_ttft_ms") or None
    if key == "load":
        return r.get("load_ms") or None
    if key == "tools":
        return (r.get("tool_calls") or 0) / n
    if key == "tokens":
        return (r.get("out_tokens") or 0) / n
    if key == "tps":
        return tok_rate(r, "out")
    if key == "pps":
        return tok_rate(r, "prefill")
    raise KeyError(key)


def bar_scale(rows: list[dict], key: str) -> float:
    """The full length of the bars for `key`: 100 for shares and the score,
    else the largest value shown (a run's own values included)."""
    if key in ("score", "passed"):
        return 100.0
    vals = [v for r in rows for x in [r, *(r.get("members") or [])]
            if (v := bar_value(x, key)) is not None]
    return max(vals, default=0.0)


def _bar(r: dict, colour: str, key: str = "score", scale: float = 100.0) -> str:
    """The bar of the ranking's sort key: the score (with a batch's mean ±
    standard deviation and the pass mark) or, sorted by another column, that
    column's value against the largest one shown."""
    if key != "score":
        v = bar_value(r, key)
        width = (v / scale * 100) if (v is not None and scale) else 0.0
        text = _cells(r)[key] if v is not None else "–"
        return (f"<div class='bar' style='display:flex;align-items:center;gap:8px'>"
                f"<div class='bm-track' style='flex:1'><div class='bm-fill' "
                f"style='width:{min(width, 100.0):.1f}%;background:{colour}'></div></div>"
                f"<span class='big'>{text}</span>"
                f"<span class='bm-muted bm-bar-score' title='Score'>{_pct(r['score'])}</span></div>")
    score = (r["score"] or 0) * 100
    band = ""
    if (r.get("runs") or 1) > 1 and r.get("sd"):
        lo, hi = max(0.0, score - r["sd"] * 100), min(100.0, score + r["sd"] * 100)
        band = f"<div class='bm-sd' style='left:{lo:.1f}%;width:{hi - lo:.1f}%'></div>"
    return (f"<div class='bar' style='display:flex;align-items:center;gap:8px'>"
            f"<div class='bm-track' style='flex:1'><div class='bm-fill' "
            f"style='width:{score:.1f}%;background:{colour}'></div>{band}"
            f"<div class='bm-pass-line' style='left:{PASS * 100:.0f}%'></div></div>"
            f"<span class='big'>{_pct(r['score'])}</span></div>")


def best_setting_only(rows: list[dict]) -> list[dict]:
    """Per model (`model_id`), only its best-scoring setting — the other
    temperatures and switches it was tested with are left out. Order kept."""
    best: dict[str, dict] = {}
    for r in rows:
        cur = best.get(r["model_id"])
        if cur is None or (r.get("score") or 0) > (cur.get("score") or 0):
            best[r["model_id"]] = r
    keep = {id(r) for r in best.values()}
    return [r for r in rows if id(r) in keep]


def rank_row_html(i: int | str, r: dict, series_ix, key: str, labels: dict[str, str], setting: str = "",
                  expand: str = "", scale: float = 100.0) -> str:
    """One model of the ranking: the table's cells (wide screen) and the same
    numbers as a strip under the score bar (phone, `.stats`). One HTML element:
    NiceGUI wraps every ui.html in a div, which would break the row's grid.
    `expand`: the label of the toggle that unfolds a batch's single runs."""
    cells = _cells(r)
    sort = lambda k: " is-sort" if k == key else ""  # noqa: E731
    toggle = ""
    if expand:
        is_open = " open" if r.get("_open") else ""
        toggle = (f"<span class='bm-exp{is_open}' data-bm-expand='{html.escape(store.batch_of(r), quote=True)}'>"
                  f"{'▾' if is_open else '▸'} {html.escape(expand)}</span>")
    return (
        f"<span class='rank'>{i}</span>"
        f"<div class='name'><div class='text-sm nm'>"
        f"<svg class='bm-svg' width='14' height='14'>{marker_svg(series_ix, x='7', y='7')}</svg>"
        f"<span>{html.escape(r['model_name'] or '')}</span>{toggle}</div>"
        f"<div class='bm-mono bm-muted'>{html.escape(r['model_id'])}"
        + (f" · {html.escape(setting)}" if setting else "") + "</div></div>"
        + _bar(r, series_colour(series_ix), key, scale)
        + "".join(f"<span class='num{sort(k)}'>{cells[k]}</span>" for k in _STAT_KEYS)
        + "<div class='stats'>" + "".join(
            f"<div class='st{sort(k)}'><b>{cells[k]}</b><span>{html.escape(labels[k])}</span></div>"
            for k in _STAT_KEYS) + "</div>")


def run_row_html(i: int, run: dict, series_ix, key: str, labels: dict[str, str], label: str,
                 scale: float = 100.0) -> str:
    """One single run of a batch, under its mean: its own score and numbers."""
    cells = {**_cells(run), "sd": ""}
    sort = lambda k: " is-sort" if k == key else ""  # noqa: E731
    when = (run.get("started_at") or "")[:16].replace("T", " ")
    return (
        f"<span class='rank'></span>"
        f"<div class='name'><div class='nm'><span>{html.escape(label.format(i=i))}</span></div>"
        f"<div class='bm-mono bm-muted'>{html.escape(when)}</div></div>"
        + _bar(run, series_colour(series_ix), key, scale)
        + "".join(f"<span class='num{sort(k)}'>{cells[k]}</span>" for k in _STAT_KEYS)
        + "<div class='stats'>" + "".join(
            f"<div class='st{sort(k)}'><b>{cells[k]}</b><span>{html.escape(labels[k])}</span></div>"
            for k in _STAT_KEYS if k != "sd") + "</div>")


def _series(r: dict) -> str:
    return r.get("series") or store.series_key(r)


def _median(xs: list) -> int:
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0


def batch_row(group: list[dict]) -> dict:
    """The repeats of one model and setting as one ranking row: the mean of
    their scores, passes, tool calls and tokens per run, the median of all
    their answers' times. `run_id` is the newest run (a click opens it),
    `run_ids` all of them, `runs` how many, `sd` the spread of their scores."""
    if len(group) == 1:
        return {**group[0], "run_ids": [group[0]["run_id"]], "runs": 1, "sd": 0.0, "members": list(group)}
    k = len(group)
    done = sum(r["done"] or 0 for r in group)
    scores = [r["score"] or 0 for r in group]
    mean = sum((r["score"] or 0) * (r["done"] or 0) for r in group) / done if done else 0
    return {**group[0], "run_ids": [r["run_id"] for r in group], "runs": k, "members": list(group),
            "score": mean, "sd": (sum((x - sum(scores) / k) ** 2 for x in scores) / (k - 1)) ** 0.5,
            "done": round(done / k), "passed": sum(r["passed"] or 0 for r in group) / k,
            "tool_calls": sum(r["tool_calls"] or 0 for r in group) / k,
            "out_tokens": sum(r["out_tokens"] or 0 for r in group) / k,
            "total_ms": sum(r.get("total_ms") or 0 for r in group) / k,
            # Speeds are ratios of sums: every answer of every repeat weighs by its tokens.
            **{f: sum(r.get(f) or 0 for r in group) for f in ("gen_tokens", "gen_ms", "prefill_tokens",
                                                              "prefill_ms")},
            "load_ms": (sum(loads) / len(loads)) if (loads := [r["load_ms"] for r in group if r.get("load_ms")])
            else None,
            "median_ms": _median([t for r in group for t in r.get("times_ms") or [r["median_ms"] or 0]]),
            "median_ttft_ms": _median([t for r in group for t in r.get("ttfts_ms") or []
                                       ] or [r["median_ttft_ms"] for r in group if r["median_ttft_ms"]])}


def latest_by_model(runs: list[dict]) -> list[dict]:
    """For each model and its settings (`store.series_key`), the latest batch
    of valid runs with results — one run, or the mean of its repeats
    (`batch_row`) — best score first."""
    latest: dict[str, str] = {}
    members: dict[str, list[dict]] = {}
    for r in runs:  # newest first
        if r["invalid"] or not r["done"]:
            continue
        b = latest.setdefault(_series(r), store.batch_of(r))
        if store.batch_of(r) == b:
            members.setdefault(_series(r), []).append(r)
    rows = [batch_row(g) for g in members.values()]
    return sorted(rows, key=lambda r: (-(r["score"] or 0), r["median_ms"] or 0))


def _count(x) -> str:
    """A pass count; the mean of several runs keeps one decimal."""
    x = x or 0
    return f"{x:.0f}" if float(x).is_integer() else f"{x:.1f}"


def repeat_text(r: dict, _) -> str:
    """"mean of 3 runs" for a batch row (its spread has a column), "" for a single run."""
    if (r.get("runs") or 1) < 2:
        return ""
    return _("mean of {k} runs").format(k=r["runs"])


def _nice_max(v: float) -> float:
    if v <= 0:
        return 10.0
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


# One mark per model: a colour AND a shape, so identity never rests on colour
# alone (a scatter compares every pair of dots; only three colours stay apart
# for every kind of colour vision). The colours are the validated categorical
# order (dataviz reference palette, without its yellow, which sits too close to
# orange), --bm-s1…8 per theme; a ninth model and later are grey.
SERIES = 8
_SHAPES = (
    None,                                     # circle
    "M-5.5,-5.5h11v11h-11z",                  # square
    "M0,-7.5L6.8,5.2H-6.8z",                  # triangle
    "M0,-7.5L7.5,0L0,7.5L-7.5,0z",            # diamond
    "M0,7.5L6.8,-5.2H-6.8z",                  # triangle down
    "M-6.2,-3.6L0,-7.2L6.2,-3.6L6.2,3.6L0,7.2L-6.2,3.6z",  # hexagon
)


def series_of(runs: list[dict]) -> dict[str, tuple[int, int]]:
    """series (model + settings) → (colour, shape), by when it was first tested:
    a model keeps its mark whatever the sort, and a new one never repaints the rest.

    The colour is the model's — every setting of one model shares it, so its
    temperatures read as one family — and the shape tells its settings apart.
    Each model starts on a shape of its own, so two models never rest on colour
    alone."""
    first: dict[str, str] = {}
    model_of: dict[str, str] = {}
    for r in runs:
        sid = _series(r)
        model_of[sid] = r.get("model_id") or sid.split("|")[0]
        if sid not in first or (r["started_at"] or "") < first[sid]:
            first[sid] = r["started_at"] or ""
    order = sorted(first, key=lambda m: (first[m], m))
    colours: dict[str, int] = {}
    out: dict[str, tuple[int, int]] = {}
    seen: dict[str, int] = {}
    for sid in order:
        model = model_of[sid]
        c = colours.setdefault(model, len(colours))
        k = seen.get(model, 0)
        seen[model] = k + 1
        out[sid] = (c, (c + k) % len(_SHAPES))
    return out


_NO_MARK = (SERIES, 0)


def marker_svg(mark, *, x: str = "0", y: str = "0") -> str:
    """The mark — (colour, shape), or one slot for both — centred on (x, y);
    percentages work in a nested svg."""
    colour, shape_ix = mark if isinstance(mark, tuple) else (mark, mark)
    cls = f"mk s{colour + 1}" if colour < SERIES else "mk s0"
    shape = _SHAPES[shape_ix % len(_SHAPES)]
    body = '<circle r="6.5"/>' if shape is None else f'<path d="{shape}"/>'
    return f'<svg x="{x}" y="{y}" overflow="visible" class="{cls}">{body}</svg>'


def run_temperature(r: dict) -> float | None:
    """The temperature a run sampled with: what it sent, else the model's own."""
    st = store.run_settings(r)
    t = (st.get("sent") or {}).get("temperature")
    if t is None:
        t = (st.get("model_defaults") or {}).get("temperature")
    return None if t is None else float(t)


def nice_ticks(lo: float, hi: float, n: int = 5) -> tuple[float, float, list[float]]:
    """(lower, upper, ticks): the range widened to round steps, about n ticks."""
    span = max(hi - lo, 1e-9)
    raw = span / n
    e = 10 ** math.floor(math.log10(raw))
    step = next(m * e for m in (1, 2, 2.5, 5, 10) if raw <= m * e)
    lo2 = math.floor(lo / step + 1e-9) * step
    hi2 = math.ceil(hi / step - 1e-9) * step
    ticks = [round(lo2 + i * step, 10) for i in range(int(round((hi2 - lo2) / step)) + 1)]
    return lo2, hi2, ticks


def _fam(mark) -> str:
    """The family class of a model's marks — every setting, run and line of one
    model shares it, so hovering one picks out all of them (`.bm-chart:has`)."""
    colour = mark[0] if isinstance(mark, tuple) else mark
    return f"fam f{min(colour, SERIES)}"


def scatter_svg(rows: list[dict], x_label: str, y_label: str, series: dict, show_runs: bool = False,
                run_label: str = "run {i}", mean_label: str = "mean of {k} runs", metric: str = "median",
                show_sd: bool = True, show_lines: bool = True) -> str:
    """Quality (score) against one measure of the ranking (`metric`, one of
    `X_METRICS`: a time, tool calls or tokens per test, or a speed), one mark
    per model and setting and nothing written on the plot — the legend below
    names them (`legend_html`). Hover names a mark and picks out its model's
    family; a click opens the run (`bench_open`). A row without the measure
    (`metric_value` None) is left out; "" when none has it.

    Both axes start where the marks start, not at 0: the models sit close
    together near the top, and a 0–100 axis squeezed them into one corner.
    With `show_lines`, the runs of one model at several temperatures are
    joined by a dashed line in its colour, in temperature order.

    Horizontal positions are percentages, vertical ones pixels at a fixed
    height: the chart takes the card's width while its text stays 11 px — a
    scaled viewBox made it 4 px on a phone and 14 px on a desktop.

    With `show_sd` a batch (`batch_row`) carries a vertical bar of ± one
    standard deviation; with `show_runs` its single runs are small dimmed dots
    in its colour, each joined to the mean by a thin line."""
    rows = [r for r in rows if metric_value(r, metric) is not None]
    if not rows:
        return ""
    h, t, b = 300, 18, 40
    left, right = 9.0, 96.0  # % of the width
    xs = [metric_value(row, metric) for row in rows]
    ys = [row["score"] or 0 for row in rows]
    batches = [row for row in rows if (row.get("runs") or 1) > 1]
    singles = ([(row, m) for row in batches for m in row.get("members") or []
                if metric_value(m, metric) is not None] if show_runs else [])
    all_x = xs + [metric_value(m, metric) for _r, m in singles]
    all_y = (ys + [m["score"] or 0 for _r, m in singles]
             + ([max(0.0, (r["score"] or 0) - (r.get("sd") or 0)) for r in batches] if show_sd else []))
    lo_x, hi_x = min(all_x), max(all_x)
    pad = (hi_x - lo_x) * 0.06 or max(abs(hi_x) * 0.1, 1.0)
    x0, x1, xticks = nice_ticks(max(0.0, lo_x - pad), hi_x + pad)
    ylo = max(0.0, min(all_y + [1]) - 0.04)
    y0, y1, yticks = nice_ticks(ylo, 1.0, 4)
    y1 = min(y1, 1.0)
    yticks = [y for y in yticks if y <= 1.0 + 1e-9]
    ph = h - t - b

    def px(x: float) -> float:
        return left + (right - left) * (x - x0) / max(x1 - x0, 1e-9)

    def py(y: float) -> float:
        return t + ph * (1 - (y - y0) / max(y1 - y0, 1e-9))

    def val(r: dict) -> str:
        return metric_text(r, metric)

    out = [f'<svg class="bm-svg" width="100%" height="{h}" role="img" '
           f'aria-label="{html.escape(y_label)} / {html.escape(x_label)}">']
    for y in yticks:
        out.append(f'<line class="grid" x1="{left}%" x2="{right}%" y1="{py(y):.1f}" y2="{py(y):.1f}"/>'
                   f'<text x="{left}%" dx="-6" y="{py(y) + 4:.1f}" text-anchor="end">{round(y * 100)}</text>')
    for x in xticks:
        out.append(f'<text x="{px(x):.2f}%" y="{t + ph + 16}" text-anchor="middle">{x:,g}</text>')
    out.append(f'<text x="{(left + right) / 2:.1f}%" y="{h - 4}" text-anchor="middle">{html.escape(x_label)}</text>')
    # One model at several temperatures: a dashed line through its marks.
    # Percent x and pixel y cannot share a path, so it is one <line> per step.
    if show_lines:
        by_model: dict[str, list[tuple[float, float, float]]] = {}
        for row, x in zip(rows, xs):
            temp = run_temperature(row)
            if temp is not None:
                by_model.setdefault(row.get("model_id") or "", []).append((temp, px(x), py(row["score"] or 0)))
        for model, pts in by_model.items():
            if len(pts) < 2:
                continue
            colour = next((series.get(_series(r), _NO_MARK)[0] for r in rows if r.get("model_id") == model),
                          SERIES)
            cls = (f"tline s{colour + 1}" if colour < SERIES else "tline s0") + " " + _fam(colour)
            pts.sort()
            for (_t1, xa, ya), (_t2, xb, yb) in zip(pts, pts[1:]):
                out.append(f'<line class="{cls}" x1="{xa:.2f}%" y1="{ya:.1f}" x2="{xb:.2f}%" y2="{yb:.1f}"/>')
    # Single runs: dimmed dots in the model's colour, a thin line to their mean.
    for row, m in singles:
        mark = series.get(_series(row), _NO_MARK)
        colour = series_colour(mark)
        cx, cy = px(metric_value(row, metric)), py(row["score"] or 0)
        mx, my = px(metric_value(m, metric)), py(m["score"] or 0)
        i = (row.get("members") or []).index(m)
        tip = (f"{row['model_name'] or row['model_id']}{', ' + row['setting'] if row.get('setting') else ''} — "
               f"{run_label.format(i=len(row['members']) - i)}: {_pct(m['score'])} · {val(m)}")
        out.append(f'<g class="{_fam(mark)}"><line class="rl" style="stroke:{colour}" x1="{cx:.2f}%" y1="{cy:.1f}" '
                   f'x2="{mx:.2f}%" y2="{my:.1f}"/></g>'
                   f'<g class="{_fam(mark)}" data-bm-open="{html.escape(m["run_id"], quote=True)}">'
                   f'<title>{html.escape(tip)}</title>'
                   f'<circle class="hit" cx="{mx:.2f}%" cy="{my:.1f}" r="8"/>'
                   f'<circle class="one" style="fill:{colour}" cx="{mx:.2f}%" cy="{my:.1f}" r="3.5"/></g>')
    # Mean ± one standard deviation of a batch.
    for row in batches if show_sd else []:
        if not row.get("sd"):
            continue
        mark = series.get(_series(row), _NO_MARK)
        colour = series_colour(mark)
        cx = px(metric_value(row, metric))
        ya, yb = py(min(1.0, (row["score"] or 0) + row["sd"])), py(max(0.0, (row["score"] or 0) - row["sd"]))
        out.append(f'<g class="eb {_fam(mark)}" style="stroke:{colour}"><line x1="{cx:.2f}%" x2="{cx:.2f}%" '
                   f'y1="{ya:.1f}" y2="{yb:.1f}"/><line x1="{cx - 0.6:.2f}%" x2="{cx + 0.6:.2f}%" y1="{ya:.1f}" '
                   f'y2="{ya:.1f}"/><line x1="{cx - 0.6:.2f}%" x2="{cx + 0.6:.2f}%" y1="{yb:.1f}" y2="{yb:.1f}"/></g>')
    # Later series first, so the first-tested model's mark lies on top.
    for row, x in sorted(zip(rows, xs), key=lambda p: tuple(-v for v in series.get(_series(p[0]), _NO_MARK))):
        mark = series.get(_series(row), _NO_MARK)
        cx, cy = px(x), py(row["score"] or 0)
        name = row["model_name"] or row["model_id"]
        tip = (f"{name} ({row['model_id']}{', ' + row['setting'] if row.get('setting') else ''}) — "
               f"{_pct(row['score'])} · {val(row)}")
        if (row.get("runs") or 1) > 1:
            tip += f" · {mean_label.format(k=row['runs'])} ±{(row.get('sd') or 0) * 100:.1f}"
        out.append(f'<g class="{_fam(mark)}" data-bm-open="{html.escape(row["run_id"], quote=True)}">'
                   f'<title>{html.escape(tip)}</title>'
                   f'<circle class="hit" cx="{cx:.2f}%" cy="{cy:.1f}" r="14"/>'
                   + marker_svg(mark, x=f"{cx:.2f}%", y=f"{cy:.1f}") + "</g>")
    out.append("</svg>")
    return "".join(out)


def legend_html(rows: list[dict], series: dict, metric: str = "median", hidden: frozenset | set = frozenset()
                ) -> str:
    """One entry per model and setting — its mark, its name, score and the
    chart's measure; a model's settings side by side. A tap hides the entry's
    marks on the chart or shows them again (`bench_hide`); a hidden one stays
    in the legend, struck through."""
    items = []
    for row in sorted(rows, key=lambda r: (series.get(_series(r), _NO_MARK), run_temperature(r) or 0)):
        name = row["model_name"] or row["model_id"]
        if row.get("setting"):
            name = f"{name} · {row['setting']}"
        mark = series.get(_series(row), _NO_MARK)
        off = _series(row) in hidden
        items.append(
            f'<div class="bm-leg {_fam(mark)}{" off" if off else ""}" '
            f'data-bm-hide="{html.escape(_series(row), quote=True)}" '
            f'title="{html.escape(row["model_id"], quote=True)}">'
            f'<svg class="bm-svg" width="16" height="16">{marker_svg(mark, x="8", y="8")}'
            f'</svg><span class="n">{html.escape(name)}</span>'
            f'<span class="v">{_pct(row["score"])} · {metric_text(row, metric)}</span></div>')
    return f'<div class="bm-legend-list">{"".join(items)}</div>'


def grouped(rows: list[dict], key) -> list[list[dict]]:
    """Rows by model (`model_id`), each group in `key` order; the groups in the
    order of their best row — so a model's settings stand together."""
    groups: dict[str, list[dict]] = {}
    for r in sorted(rows, key=key):
        groups.setdefault(r.get("model_id") or "", []).append(r)
    return list(groups.values())


def temperature_table_html(rows: list[dict], label, series: dict | None = None, metric: str = "median") -> str:
    """Models tested with several settings: one row per model, one column per
    setting, the cell its score and median time, the model's best outlined. ""
    when no model has two settings."""
    groups = {}
    for r in rows:
        groups.setdefault(r.get("model_id") or "", []).append(r)
    multi = {m: g for m, g in groups.items() if len(g) > 1}
    if not multi:
        return ""
    cols: dict[str, float] = {}
    for g in multi.values():
        for r in g:
            t = run_temperature(r)
            cols[r["setting"]] = min(cols.get(r["setting"], 99.0), 99.0 if t is None else t)
    order = sorted(cols, key=lambda c: (cols[c], c))
    head = "".join(f"<th class='colh' title='{html.escape(c, quote=True)}'>{html.escape(c[:22])}</th>" for c in order)
    body = []
    for m, g in sorted(multi.items(), key=lambda kv: -max(r["score"] or 0 for r in kv[1])):
        by = {r["setting"]: r for r in g}
        best = max(g, key=lambda r: (r["score"] or 0, -(r.get("median_ms") or 0)))
        cells = []
        for c in order:
            r = by.get(c)
            if not r:
                cells.append("<td class='none'></td>")
                continue
            tip = f"{r['model_name'] or m} · {c} — {_pct(r['score'])} · {metric_text(r, metric)}"
            hue = series_colour((series or {}).get(_series(r), _NO_MARK))
            cells.append(f"<td class='{'best' if r is best else 'dim'}' style='{_heat_style(r['score'] or 0, hue)}' "
                         f"title='{html.escape(tip, quote=True)}' data-bm-open='{html.escape(r['run_id'], quote=True)}'>"
                         f"{_pct(r['score'])}<div style='font-size:10px;opacity:.8'>{metric_text(r, metric)}</div></td>")
        name = g[0]["model_name"] or m
        body.append(f"<tr><th class='rowh' title='{html.escape(m, quote=True)}'>{html.escape(name)}</th>"
                    f"{''.join(cells)}</tr>")
    return (f"<div class='bm-scroll'><table class='bm-heat bm-temp'><thead><tr><th class='rowh'>{html.escape(label)}</th>{head}</tr>"
            f"</thead><tbody>{''.join(body)}</tbody></table></div>")


def parse_temperatures(text: str) -> list[float]:
    """"0.2, 0.6, 1" or "0,2; 0,6; 1" → [0.2, 0.6, 1.0], each within 0–2, in order, once."""
    import re

    out: list[float] = []
    for m in re.finditer(r"\d+(?:[.,]\d+)?", text or ""):
        v = min(max(float(m.group(0).replace(",", ".")), 0.0), 2.0)
        if v not in out:
            out.append(v)
    return out


# Leaderboard columns: key → value to sort by, and the natural direction (better first).
_SORT_KEYS = {
    "score": lambda r: (r["score"] or 0, -(r["median_ms"] or 0)),
    "passed": lambda r: (r["passed"] or 0, r["score"] or 0),
    "sd": lambda r: (r.get("sd") or 0) if (r.get("runs") or 1) > 1 else 9.0,  # single runs last
    "speed": lambda r: r["median_ms"] or 0,
    "total": lambda r: r.get("total_ms") or 0,
    "ttft": lambda r: r["median_ttft_ms"] or 0,
    "load": lambda r: r.get("load_ms") or 9e12,  # none measured: last
    "tools": lambda r: (r["tool_calls"] or 0) / max(r["done"] or 0, 1),
    "tokens": lambda r: (r["out_tokens"] or 0) / max(r["done"] or 0, 1),
    "tps": lambda r: tok_rate(r, "out") or 0.0,  # not measured: last (the order is descending)
    "pps": lambda r: tok_rate(r, "prefill") or 0.0,
}
_SORT_DESC = {"score": True, "passed": True, "sd": False, "speed": False, "total": False, "ttft": False,
              "load": False, "tools": False, "tokens": False, "tps": True, "pps": True}


def _sort_heads(_) -> list[tuple[str, str, str]]:
    """(key, column head, tooltip) for every sortable column."""
    return [("score", _("Score"), _("Score")),
            ("passed", _("Passed"), _("passed")),
            ("sd", _("Spread"), _("standard deviation of the score over a model's runs, in points — "
                                  "lower is more consistent")),
            ("speed", _("Median"), _("median per answer")),
            ("total", _("Total"), _("completion time: all tests' answers added up (no warm-up, no judge)")),
            ("ttft", _("First word"), _("median until the final answer starts (thinking included)")),
            ("load", _("Load"), _("loading time: the first request after another model on the same "
                                  "server ran — not part of the total; – where it cannot be measured")),
            ("tools", _("Tools"), _("tool calls per test")),
            ("tokens", _("Tokens"), _("tokens written per test")),
            ("tps", _("Tok/s"), _("output speed: tokens written per second, after each request's first token "
                                  "(thinking included); – for runs before it was measured")),
            ("pps", _("Prefill"), _("prompt reading speed: prompt tokens the server read per second until the "
                                    "first token — a part it had cached is not read again; network time "
                                    "included"))]


@ui.page("/benchmark")
async def benchmark_page(run: str = ""):
    if not require_auth():
        return
    page_layout()
    _ = get_translator()
    ui.add_head_html(_CSS)
    ui.add_body_html(_DOC_CLICK_JS)
    ui.add_body_html(_KEEP_SCROLL_JS)
    from app_ui.benchmark_case_dialog import open_case_dialog
    from services.admin import is_admin
    from services.benchmark import judge
    from services.model_registry import get_models
    from services.session_auth import get_session_token
    from services.user_prefs import get_pref, set_pref

    user: str = ng_app.storage.user.get("paperless_user", "")
    token = get_session_token() or ""
    admin = is_admin(user)
    _sk = get_pref("bench_sort", "score")
    _sk = _sk if _sk in _SORT_KEYS else "score"
    st: dict = {"run": run, "view": get_pref("bench_view", "results"), "heat": get_pref("bench_heat", "category"),
                "sort": (_sk, bool(get_pref("bench_sort_desc", _SORT_DESC[_sk]))),
                "notice": "", "last_status": None, "group": bool(get_pref("bench_group", True)),
                "best_only": bool(get_pref("bench_best_only", False)),
                "expanded": set(), "scatter": get_pref("bench_scatter", "mean"),
                "x": get_pref("bench_x", "median") if get_pref("bench_x", "median") in X_METRICS else "median",
                # The chart's layers and its filter (series keys hidden from it).
                "sd": bool(get_pref("bench_chart_sd", True)),
                "lines": bool(get_pref("bench_chart_lines", False)),
                "hidden": set(get_pref("bench_hidden", []) or [])}
    models = [m for m in get_models(user, token) if m.get("enabled", True)]

    try:
        snap, _current, invalidated = await runner.check_snapshot(user, token)
    except Exception:  # noqa: BLE001 — Paperless away: the page still shows the results
        snap, invalidated = store.snapshot(user), 0
    if invalidated:
        st["notice"] = _("A document of your frozen archive is gone, so {n} earlier runs are no longer "
                         "comparable. The next run freezes your archive again.").format(n=invalidated)
    try:
        testset.write_cases()  # a reworded shipped test reaches this install
        _j = judge.current(user, token)
        runner.rescore(user, _j["model_id"] if _j else "")  # today's rules, today's judge
        judge.start(user, token)  # answers the judge has not read yet
    except Exception:  # noqa: BLE001 — the old scores still show
        log.exception("[benchmark] rescore failed")

    def _cases_now() -> tuple[list[dict], list[dict]]:
        """(tests the next run asks, tests waiting for a fresh start)."""
        allc = store.list_cases()
        ids = snap["ids"] if snap else None
        mine = [c for c in allc if c["owner"] in ("", user) and c["enabled"]]
        if ids is None:
            return mine, []
        ready = [c for c in mine if all(d["id"] in ids for d in c["expect"]["docs"])]
        return ready, [c for c in mine if c not in ready]

    def _cases_cache() -> dict[str, dict]:
        return {c["case_id"]: c for c in store.list_cases()}

    with ui.column().classes("bm-wrap p-3 gap-3"):
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(_("Model benchmark")).classes("text-xl font-semibold")
            ui.label(_("The same questions to every model, checked in code against your documents.")).classes(
                "text-xs bm-muted")

        # ── Start a run / progress ───────────────────────────────────────────
        @ui.refreshable
        def control() -> None:
            live_run = store.running_run()
            with ui.column().classes("bm-card bm-narrow p-3 gap-2"):
                if st["notice"]:
                    with ui.row().classes("w-full items-start gap-2 no-wrap px-2 py-1 rounded").style(
                            "background:var(--c-warn-bg)"):
                        ui.icon("info", size="xs").classes("bm-bad mt-0.5")
                        ui.label(st["notice"]).classes("text-xs")
                q = runner.queue_of(user)
                if live_run:
                    _progress(live_run)
                    if q and live_run["user"] == user:
                        rest = q["names"][q["i"] + 1:]
                        ui.label(_("Model {i} of {n}").format(i=q["i"] + 1, n=len(q["names"])) + (
                            " · " + _("next: {models}").format(models=", ".join(rest)) if rest else "")).classes(
                            "text-xs bm-muted")
                    return
                if q:
                    with ui.row().classes("items-center gap-2"):
                        ui.spinner(size="sm")
                        ui.label(_("Starting the next model …")).classes("text-sm")
                    return
                if not models:
                    ui.label(_("No model yet — add one in Settings > AI Models.")).classes("text-sm bm-muted")
                    return
                ready, waiting = _cases_now()
                # Models to test: tick several, they run one after the other.
                from app_ui.model_picker import grouped_options, header_text, is_header

                opts = grouped_options(models)
                names = [k for k in opts if not is_header(k)]
                saved = get_pref("bench_models", None)
                if saved is None:  # never picked: the last single model, else the first
                    saved = [get_pref("bench_model", "") or names[0]]
                chosen = [n for n in names if n in set(saved)]  # "None" stays none
                boxes: dict[str, ui.checkbox] = {}
                groups: list[tuple[str, list[str]]] = []
                for k, lab in opts.items():
                    if is_header(k):
                        groups.append((header_text(lab), []))
                    else:
                        if not groups:
                            groups.append(("", []))
                        groups[-1][1].append(k)

                def _set(keys: list[str], on: bool) -> None:
                    for k in keys:
                        boxes[k].value = on  # each box's own handler updates `chosen`

                def _links(keys: list[str]) -> None:
                    ui.button(_("All"), on_click=lambda keys=keys: _set(keys, True), color=None).props(
                        "flat dense no-caps size=sm padding='0 6px'").classes("bm-muted")
                    ui.button(_("None"), on_click=lambda keys=keys: _set(keys, False), color=None).props(
                        "flat dense no-caps size=sm padding='0 6px'").classes("bm-muted")

                with ui.row().classes("w-full items-center gap-1 no-wrap"):
                    ui.label(_("Models to test — several run one after the other")).classes(
                        "text-xs bm-muted flex-1 min-w-0")
                    count = ui.label("").classes("text-xs bm-muted flex-shrink-0")
                    _links(names)
                with ui.element("div").classes("bm-models w-full"):
                    for title, keys in groups:
                        if title:
                            with ui.row().classes("bm-models-h items-center gap-1 no-wrap"):
                                ui.label(title).classes("flex-1 min-w-0")
                                if len(keys) > 1:
                                    _links(keys)
                        for k in keys:
                            def _tick(e, k=k) -> None:
                                if e.value and k not in chosen:
                                    chosen.append(k)
                                elif not e.value and k in chosen:
                                    chosen.remove(k)
                                chosen.sort(key=names.index)
                                set_pref("bench_models", list(chosen))
                                _label_go()

                            boxes[k] = ui.checkbox(opts[k], value=k in chosen, on_change=_tick).props(
                                "dense").classes("bm-models-c")

                async def _go() -> None:
                    if not chosen:
                        return
                    set_pref("bench_model", chosen[0])
                    try:
                        if len(chosen) == 1 and _repeats() == 1:
                            await runner.start(user, token, chosen[0])
                        else:
                            await runner.start_many(user, token, list(chosen), repeats=_repeats())
                    except runner.Busy:
                        ui.notify(_("A benchmark is already running."), type="warning")
                    except runner.NoCases:
                        ui.notify(_("No test to run — add one under Tests."), type="warning")
                    except Exception as exc:  # noqa: BLE001
                        ui.notify(_("Could not start: {e}").format(e=exc), type="negative")
                    _refresh_all()

                def _repeats() -> int:
                    try:
                        return max(1, min(int(reps.value or 1), runner.MAX_REPEATS))
                    except (TypeError, ValueError):
                        return 1

                def _set_repeats(_e=None) -> None:
                    set_pref("bench_repeats", _repeats())
                    _label_go()

                with ui.row().classes("items-center gap-2"):
                    go_btn = ui.button("", icon="play_arrow", on_click=_go).props("unelevated no-caps").classes(
                        "bg-primary text-white")
                    vary_btn = ui.button(_("Temperature variation"), icon="thermostat",
                                         on_click=lambda: _variation(list(chosen), len(ready), _repeats()),
                                         color=None).props("outline no-caps")
                    reps = ui.number(_("Runs each"), value=int(get_pref("bench_repeats", 1) or 1), min=1,
                                     max=runner.MAX_REPEATS, step=1, precision=0,
                                     on_change=_set_repeats).props("outlined dense").style("width:96px").tooltip(
                        _("Each model and setting runs this often; the ranking shows the mean of the runs."))

                def _label_go() -> None:
                    count.set_text(_("{n} of {m} selected").format(n=len(chosen), m=len(names)))
                    go_btn.set_text((_("Run {n} tests").format(n=len(ready)) if len(chosen) <= 1 else
                                     _("Run {n} tests on {m} models").format(n=len(ready), m=len(chosen)))
                                    + (f" × {_repeats()}" if _repeats() > 1 else ""))
                    go_btn.set_enabled(bool(ready) and bool(chosen))
                    vary_btn.set_enabled(bool(ready) and bool(chosen))

                _label_go()
                if snap:
                    line = _("Frozen archive: {n} documents, since {d}. New documents do not change the results.").format(
                        n=len(snap["ids"]), d=(snap["created_at"] or "")[:10])
                else:
                    line = _("The first run freezes your archive as it is: later uploads do not change the results.")
                with ui.row().classes("w-full items-center justify-between gap-2"):
                    ui.label(line).classes("text-xs bm-muted min-w-0")
                    if snap:
                        ui.button(_("Start fresh"), icon="restart_alt", on_click=_confirm_fresh, color=None).props(
                            "flat dense no-caps").classes("text-xs bm-muted")
                if waiting:
                    ui.label(_("{n} tests need documents added after the freeze — start fresh to include them.")
                             .format(n=len(waiting))).classes("text-xs bm-muted")
                ui.label(_("A run gives no way to a chat: answers are timed. Memory, notes, web, email and "
                           "calendar are off.")).classes("text-xs bm-muted")
                _judge_row()

        async def _variation(chosen: list[str], n_tests: int, repeats: int = 1) -> None:
            """The ticked models, each at several temperatures, one run per
            temperature — the model entries are not changed."""
            by_name = {m.get("name"): m for m in models}
            local = [n for n in chosen if (by_name.get(n) or {}).get("backend") != "anthropic"]
            skipped = [n for n in chosen if n not in local]
            with ui.dialog() as d, ui.card().style("max-width:480px;width:100%"):
                ui.label(_("Temperature variation")).classes("text-base font-semibold")
                ui.label(_("Every ticked model runs once per temperature, one after the other. Only the "
                           "temperature changes; the model's other settings stay as set. The ranking then groups "
                           "a model's runs.")).classes("text-sm")
                temps_in = ui.input(_("Temperatures"), value=get_pref("bench_temps", "0.2, 0.6, 1.0")).props(
                    "outlined dense").classes("w-full")
                own = ui.checkbox(_("Also once with the model's own settings"),
                                  value=bool(get_pref("bench_temps_own", True))).props("dense")
                summary = ui.label("").classes("text-xs bm-muted")
                if skipped:
                    ui.label(_("Not for {models}: Anthropic models get no sampling settings.").format(
                        models=", ".join(skipped))).classes("text-xs bm-muted")

                def _plan() -> list:
                    temps: list = parse_temperatures(temps_in.value)
                    if own.value:
                        temps.append(None)
                    return temps

                def _say() -> None:
                    temps = _plan()
                    names = ", ".join(sampling.fmt(t) if t is not None else _("model's own") for t in temps)
                    if repeats > 1:
                        summary.set_text(_("{m} models × {k} settings × {x} runs each = {r} runs of {n} tests ({t})")
                                         .format(m=len(local), k=len(temps), x=repeats,
                                                 r=len(local) * len(temps) * repeats, n=n_tests, t=names or "—"))
                    else:
                        summary.set_text(_("{m} models × {k} settings = {r} runs of {n} tests ({t})").format(
                            m=len(local), k=len(temps), r=len(local) * len(temps), n=n_tests, t=names or "—"))
                    start_btn.set_enabled(bool(local) and bool(temps))

                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button(_("Cancel"), on_click=d.close, color=None).props("flat no-caps")
                    start_btn = ui.button(_("Start"), icon="play_arrow", on_click=lambda: d.submit(True)).props(
                        "unelevated no-caps").classes("bg-primary text-white")
                temps_in.on_value_change(lambda _e: _say())
                own.on_value_change(lambda _e: _say())
                _say()
            if not await d:
                return
            set_pref("bench_temps", temps_in.value or "")
            set_pref("bench_temps_own", bool(own.value))
            try:
                await runner.start_many(user, token, local, _plan(), repeats=repeats)
            except runner.Busy:
                ui.notify(_("A benchmark is already running."), type="warning")
            except runner.NoCases:
                ui.notify(_("No test to run — add one under Tests."), type="warning")
            except Exception as exc:  # noqa: BLE001
                ui.notify(_("Could not start: {e}").format(e=exc), type="negative")
            _refresh_all()

        def _judge_row() -> None:
            """The judge for words and refusals (`services/benchmark/judge.py`)."""
            from app_ui.model_picker import model_select

            js = judge.state(user)
            if js:
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    ui.spinner(size="xs").classes("flex-shrink-0")
                    ui.label(_("{model} is checking {n} answers …").format(model=js["model"], n=js["left"])).classes(
                        "text-xs bm-muted min-w-0")

            async def _pick(e) -> None:
                set_pref(judge.PREF, e.value or "")
                j = judge.current(user, token)
                runner.rescore(user, j["model_id"] if j else "")
                judge.start(user, token)
                await _refresh_in_place()

            model_select(models, get_pref(judge.PREF, "") or "", label=_("Judge for words and refusals"),
                         on_change=_pick, allow_empty=True, empty_label=_("None — code only")).props(
                "outlined dense").classes("w-full bm-pick")
            ui.label(_("Amounts, dates, ids and references are always checked in code. A judge only confirms "
                       "words and refusals the code could not find, and must quote the answer.")).classes(
                "text-xs bm-muted")

        def _progress(r: dict) -> None:
            mine = r["user"] == user
            done = len(store.done_case_ids(r["run_id"]))
            total = max(r["n_cases"] or 1, 1)
            live = runner.live(r["run_id"])
            with ui.row().classes("w-full items-center gap-3 no-wrap"):
                ui.spinner(size="sm").classes("flex-shrink-0")
                with ui.column().classes("gap-0 min-w-0 flex-1"):
                    title = (_("Running {model}").format(model=r["model_name"] or r["model_id"]) if mine
                             else _("Another user's benchmark is running."))
                    ui.label(title).classes("text-sm font-semibold w-full")
                    if mine:
                        case = _cases_cache().get(live.get("case", ""))
                        sub = _("Test {i} of {n}").format(i=min(done + 1, total), n=total)
                        if live.get("started"):
                            sub += " · " + _secs((time.monotonic() - live["started"]) * 1000)
                        if live.get("step") == runner.WARM_UP_STEP:
                            sub = _("Loading the model (not timed)")
                            if live.get("started"):
                                sub += " · " + _secs((time.monotonic() - live["started"]) * 1000)
                        elif live.get("step"):
                            sub += " · " + live["step"]
                        ui.label(sub).classes("text-xs bm-muted w-full")
                        if case:
                            ui.label(case["question"]).classes("text-xs bm-muted w-full").style(
                                "overflow:hidden;white-space:nowrap;text-overflow:ellipsis")
                if mine:
                    def _stop(rid=r["run_id"]) -> None:
                        runner.stop(rid)
                        ui.notify(_("Stops after the current test."), type="info")

                    ui.button(_("Stop"), icon="stop", on_click=_stop, color=None).props(
                        "flat dense no-caps").classes("flex-shrink-0")
            ui.linear_progress(value=done / total, show_value=False).props("rounded color=primary").classes("w-full")

        async def _confirm_fresh() -> None:
            with ui.dialog() as d, ui.card().style("max-width:440px"):
                ui.label(_("Start fresh?")).classes("text-base font-semibold")
                ui.label(_("Every earlier run is marked as no longer comparable, and the next run freezes "
                           "your archive as it is now.")).classes("text-sm")
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button(_("Cancel"), on_click=d.close, color=None).props("flat no-caps")
                    ui.button(_("Start fresh"), on_click=lambda: d.submit(True)).props("unelevated no-caps").classes(
                        "bg-primary text-white")
            if await d:
                nonlocal snap
                runner.fresh_start(user)
                snap = None
                _refresh_all()

        control()

        # Below the run controls: it switches what follows, not the page.
        view_toggle = ui.toggle({"results": _("Results"), "tests": _("Tests")}, value=st["view"]).props(
            "dense no-caps unelevated toggle-color=primary").classes("self-start")

        # ── Results ──────────────────────────────────────────────────────────
        @ui.refreshable
        def body() -> None:
            if st["view"] == "tests":
                _tests_view()
            elif st["run"]:
                _detail(st["run"])
            else:
                _results()

        def _results() -> None:
            runs = store.runs(user)
            best = latest_by_model(runs)
            if not best:
                with ui.column().classes("bm-card p-6 items-center gap-2"):
                    ui.icon("speed", size="lg").classes("bm-muted")
                    ui.label(_("No model tested yet.")).classes("text-sm")
                    ui.label(_("Pick a model above and run the tests. Each test is one chat question; the answer "
                               "is checked in code for the right facts and sources.")).classes(
                        "text-xs bm-muted text-center").style("max-width:460px")
                _history(runs)
                return
            series = series_of(runs)
            for r in best:
                r["setting"] = settings_text(r, _)
            # Leaderboard: every column sorts (tap its head; on a phone, the menu).
            key, desc = st["sort"]

            def order_key(r):
                v = _SORT_KEYS[key](r)
                return tuple(-x for x in v) if isinstance(v, tuple) and desc else (-v if desc else v)

            several = len({r["model_id"] for r in best}) < len(best)
            # "Best setting only": a model's other temperatures and switches,
            # which scored lower, leave the ranking and "Where models differ" (the
            # chart and "Settings by model" keep them).
            ranked = best_setting_only(best) if st["best_only"] and several else best
            groups = (grouped(ranked, order_key) if st["group"] and several and not st["best_only"]
                      else [[r] for r in sorted(ranked, key=order_key)])
            scale = bar_scale(ranked, key)
            with ui.row().classes("w-full items-center justify-between gap-2 mt-1"):
                ui.label(_("Tested models")).classes("text-sm font-semibold")
                if several:
                    def _set_group(e) -> None:
                        st["group"] = bool(e.value)
                        set_pref("bench_group", st["group"])
                        body.refresh()

                    def _set_best(e) -> None:
                        st["best_only"] = bool(e.value)
                        set_pref("bench_best_only", st["best_only"])
                        body.refresh()

                    with ui.row().classes("items-center gap-3"):
                        ui.switch(_("Best setting only"), value=st["best_only"], on_change=_set_best).props(
                            "dense").classes("text-xs").tooltip(
                            _("Show each model once, with the setting (temperature, thinking) that scored "
                              "highest, here and under “Where models differ”. The chart and “Settings by "
                              "model” keep every setting."))
                        if not st["best_only"]:
                            ui.switch(_("Group by model"), value=st["group"], on_change=_set_group).props(
                                "dense").classes("text-xs")

            arrow = " ▾" if desc else " ▴"
            ui.html("<div class='bm-chips'>" + "".join(
                f"<span class='bm-chip{' is-sort' if k == key else ''}' data-bm-sort='{k}' "
                f"title='{html.escape(tip, quote=True)}'>{html.escape(lab)}{arrow if k == key else ''}</span>"
                for k, lab, tip in _sort_heads(_)) + "</div>").classes("bm-sort-sm w-full")

            def head(k: str, label: str, tip: str, cls: str) -> str:
                arrow = (" ▾" if desc else " ▴") if k == key else ""
                return (f"<span class='{cls}{' is-sort' if k == key else ''}' data-bm-sort='{k}' "
                        f"title='{html.escape(tip, quote=True)}'>{html.escape(label)}{arrow}</span>")

            heads = {k: (lab, tip) for k, lab, tip in _sort_heads(_)}
            # Each row is one HTML element: NiceGUI wraps every ui.html in a
            # div of its own, which would put the cells out of the row's grid.
            with ui.element("div").classes("bm-card"):
                # The bar shows the sort column; sorted by another one, its head
                # names that column and keeps "Score" above the score beside it,
                # so the score is one tap away again.
                bar_head = (head("score", *heads["score"], "bar") if key == "score" else
                            "<span class='bar bm-bar-head'>" + head(key, *heads[key], "")
                            + head("score", *heads["score"], "bm-bar-score-h") + "</span>")
                ui.html("<span></span>" + f"<span>{html.escape(_('Model'))}</span>"
                        + bar_head
                        + "".join(head(k, *heads[k], "num") for k in _STAT_KEYS)
                        ).classes("bm-row bm-head")
                labels = {k: lab for k, (lab, _t) in heads.items()}
                for i, grp in enumerate(groups, 1):
                    for j, r in enumerate(grp):
                        mark = series.get(_series(r), _NO_MARK)
                        many = (r.get("runs") or 1) > 1
                        r["_open"] = many and store.batch_of(r) in st["expanded"]
                        ui.html(rank_row_html(i if j == 0 else "", r, mark, key, labels,
                                              " · ".join(x for x in (r["setting"], repeat_text(r, _)) if x),
                                              expand=_("{k} runs").format(k=r["runs"]) if many else "",
                                              scale=scale)
                                ).classes("bm-row" + (" bm-sub" if j else "")).on(
                            "click", lambda _e, rid=r["run_id"]: _open(rid))
                        if r["_open"]:  # oldest first: run 1, 2, 3
                            for n, m in enumerate(reversed(r["members"]), 1):
                                ui.html(run_row_html(n, m, mark, key, labels, _("Run {i}"), scale)).classes(
                                    "bm-row bm-run").on("click", lambda _e, rid=m["run_id"]: _open(rid))
            ui.label(_("Score 0–100: facts 60 %, cited documents 30 %, wording 10 %. The dashed line is the pass "
                       "mark. Median: time per answer; total: all tests' answers added up (no warm-up, no "
                       "judge); first word: until the answer starts; load: loading the model after another one "
                       "ran, not in the total; tools and tokens: per test; tok/s: writing speed; prefill: "
                       "prompt reading speed. Tap a column to sort; the bar then shows that column (the score stays "
                       "beside it).")).classes("text-xs bm-muted")
            any_batch = any((r.get("runs") or 1) > 1 for r in best)
            if any_batch:
                ui.label(_("A model run several times shows the mean of its latest runs. Spread (±) is the "
                           "standard deviation of their scores in points — lower is more consistent; the band "
                           "on the bar spans it. Unfold a model to see each run.")).classes("text-xs bm-muted")

            metric = st["x"]
            temp_html = temperature_table_html(best, _("Model"), series, metric)
            x_names = {"median": (_("Median per answer"), _("seconds per answer (median)")),
                       "total": (_("Total time"), _("seconds for all tests (completion time)")),
                       "ttft": (_("First word"), _("seconds until the answer starts (median)")),
                       "load": (_("Load"), _("seconds to load the model")),
                       "tools": (_("Tools"), _("tool calls per test")),
                       "tokens": (_("Tokens"), _("tokens written per test")),
                       "tps": (_("Output tok/s"), _("tokens written per second")),
                       "pps": (_("Prefill tok/s"), _("prompt tokens read per second"))}
            has_lines = any(len(g) > 1 for g in grouped(best, lambda r: 0))
            with ui.element("div").classes("bm-pair"):
                with ui.column().classes("bm-card bm-chart p-3 gap-2"):
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label(_("Quality against …")).classes("text-sm font-semibold")

                        def _set_x(e) -> None:
                            st["x"] = e.value
                            set_pref("bench_x", e.value)
                            body.refresh()

                        ui.select({k: x_names[k][0] for k in X_METRICS}, value=metric, on_change=_set_x).props(
                            "dense outlined options-dense").classes("text-sm").style("min-width:180px")
                    with ui.row().classes("w-full items-center gap-x-3 gap-y-0"):
                        def _layer(key: str, pref: str):
                            def _flip(e) -> None:
                                st[key] = bool(e.value)
                                set_pref(pref, st[key])
                                body.refresh()
                            return _flip

                        if any_batch:
                            ui.checkbox(_("Spread (± SD)"), value=st["sd"],
                                        on_change=_layer("sd", "bench_chart_sd")).props("dense").classes("text-xs")

                            def _set_runs(e) -> None:
                                st["scatter"] = "runs" if e.value else "mean"
                                set_pref("bench_scatter", st["scatter"])
                                body.refresh()

                            ui.checkbox(_("Single runs"), value=st["scatter"] == "runs",
                                        on_change=_set_runs).props("dense").classes("text-xs")
                        if has_lines:
                            ui.checkbox(_("Temperature lines"), value=st["lines"],
                                        on_change=_layer("lines", "bench_chart_lines")).props("dense").classes(
                                "text-xs")
                    better = (_("Up and right is best.") if metric in X_HIGHER_BETTER
                              else _("Up and left is best."))
                    ui.label(better + " " + _("Hover a model to pick out all its marks; tap one in the legend "
                                              "to hide or show it; click a mark for its answers.")
                             ).classes("text-xs bm-muted")
                    shown = [r for r in best if _series(r) not in st["hidden"]]
                    svg = scatter_svg(shown, x_names[metric][1], _("score"), series,
                                      show_runs=any_batch and st["scatter"] == "runs",
                                      run_label=_("run {i}"), mean_label=_("mean of {k} runs"),
                                      metric=metric, show_sd=st["sd"], show_lines=st["lines"])
                    if svg:
                        ui.html(svg).classes("w-full")
                    else:
                        ui.label(_("Nothing to show: every model is hidden, or none has this measure yet.")
                                 ).classes("text-sm bm-muted py-6 self-center")
                    missing = sum(1 for r in shown if metric_value(r, metric) is None)
                    if missing and svg:
                        # TODO i18n-plural
                        ui.label(_("{n} not on the chart: not measured for this axis "
                                   "(runs before it was measured, or no loading time).").format(n=missing)
                                 ).classes("text-xs bm-muted")
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label(_("Legend")).classes("text-xs bm-muted")
                        with ui.row().classes("gap-1"):
                            def _show(keys: set) -> None:
                                st["hidden"] = keys
                                set_pref("bench_hidden", sorted(keys))
                                body.refresh()

                            ui.button(_("Show all"), on_click=lambda: _show(set())).props(
                                "flat dense no-caps size=sm").classes("text-xs")
                            ui.button(_("Hide all"), on_click=lambda: _show({_series(r) for r in best})).props(
                                "flat dense no-caps size=sm").classes("text-xs")
                    ui.html(legend_html(best, series, metric, st["hidden"])).classes("w-full")

                if temp_html:
                    with ui.column().classes("bm-card p-3 gap-2"):
                        ui.label(_("Settings by model")).classes("text-sm font-semibold")
                        ui.label(_("Each model at the settings it was tested with: score and the chart's measure "
                                   "({m}). Its best is outlined. Click a cell for the answers.").format(
                            m=x_names[metric][0])).classes("text-xs bm-muted")
                        ui.html(temp_html).classes("w-full")

            _heatmap(ranked, series)
            _history(runs)

        def _heatmap(best: list[dict], series: dict) -> None:
            # A model's settings side by side, its best first; the others dimmed.
            groups = grouped(best, lambda r: (-(r["score"] or 0), r.get("median_ms") or 0))
            best = [r for g in groups for r in g]
            dim = {r["run_id"] for g in groups for r in g[1:]}
            hue = {r["run_id"]: series_colour(series.get(_series(r), _NO_MARK)) for r in best}
            cases = _cases_cache()
            res: dict[str, dict[str, list[dict]]] = {}
            for r in best:  # a batch's repeats pooled per test
                by = res.setdefault(r["run_id"], {})
                for rid in r.get("run_ids") or [r["run_id"]]:
                    for x in store.results(rid):
                        by.setdefault(x["case_id"], []).append(x)
            with ui.column().classes("bm-card bm-fit p-3 gap-2"):
                with ui.row().classes("w-full items-center justify-between gap-2"):
                    ui.label(_("Where models differ")).classes("text-sm font-semibold")

                    def _set_heat(e) -> None:
                        st["heat"] = e.value
                        set_pref("bench_heat", e.value)
                        body.refresh()

                    ui.toggle({"category": _("By category"), "case": _("By test")}, value=st["heat"],
                              on_change=_set_heat).props("dense no-caps unelevated size=sm toggle-color=primary")
                if st["heat"] == "category":
                    rows: dict[str, list[str]] = {}
                    for rid, by_case in res.items():
                        for cid in by_case:
                            cat = (cases.get(cid) or {}).get("category") or _("Other")
                            rows.setdefault(cat, [])
                            if cid not in rows[cat]:
                                rows[cat].append(cid)
                    keys = sorted(rows)
                else:
                    order = [c for c in cases if any(c in v for v in res.values())]
                    rows = {c: [c] for c in order}
                    keys = order
                head = "".join(f"<th class='colh{' dim' if r['run_id'] in dim else ''}' "
                               f"title='{html.escape(r['model_id'] + ' · ' + r['setting'])}'>"
                               f"<svg class='bm-svg' width='14' height='14' style='vertical-align:-2px;margin-right:4px'>"
                               f"{marker_svg(series.get(_series(r), _NO_MARK), x='7', y='7')}</svg>"
                               f"{html.escape((r['model_name'] or r['model_id'])[:16])}"
                               f"<div class='bm-muted' style='font-weight:400'>{html.escape(r['setting'][:18])}</div>"
                               f"</th>" for r in best)
                body_rows = []
                for k in keys:
                    label = k if st["heat"] == "category" else (cases.get(k) or {}).get("question", k)
                    cells = []
                    for r in best:
                        got = [x for c in rows[k] for x in res[r["run_id"]].get(c, [])]
                        if not got:
                            cells.append("<td class='none'></td>")
                            continue
                        sc = sum(x["score"] for x in got) / len(got)
                        n_pass = sum(1 for x in got if x["passed"])
                        tip = (f"{r['model_name'] or r['model_id']} — {label}: {_pct(sc)} "
                               f"({n_pass}/{len(got)} {_('passed')})")
                        if (r.get("runs") or 1) > 1:  # behind the mean: each run's score
                            per_run = {}
                            for x in got:
                                per_run.setdefault(x["run_id"], []).append(x["score"])
                            runs_sc = [sum(v) / len(v) for rid in reversed(r["run_ids"])
                                       if (v := per_run.get(rid))]
                            tip += " · " + _("runs: {scores}").format(scores=" / ".join(_pct(v) for v in runs_sc))
                        target = json.dumps([r["run_id"], rows[k][0] if st["heat"] == "case" else ""])
                        cells.append(f"<td class='{'dim' if r['run_id'] in dim else ''}' "
                                     f"style='{_heat_style(sc, hue[r['run_id']])}' title='{html.escape(tip, quote=True)}' "
                                     f"data-bm-cell='{html.escape(target, quote=True)}'>{_pct(sc)}</td>")
                    body_rows.append(f"<tr><th class='rowh' title='{html.escape(label, quote=True)}'>"
                                     f"{html.escape(label[:160])}</th>{''.join(cells)}</tr>")
                ui.html(f"<div class='bm-scroll'><table class='bm-heat'><thead><tr><th></th>{head}</tr></thead>"
                        f"<tbody>{''.join(body_rows)}</tbody></table></div>").classes("w-full")
                ui.html(f"<div class='bm-legend'><span>0</span><span class='ramp'></span><span>100</span>"
                        f"<span style='margin-left:8px'>{html.escape(_('Click a cell for the answers.'))}</span></div>")

        def _history(runs: list[dict]) -> None:
            if not runs:
                return
            # Open or folded as the user left it: a delete refreshes the page, and the
            # list folded after every one.
            with ui.expansion(_("All runs ({n})").format(n=len(runs)), icon="history",
                              value=st.get("hist_open", False),
                              on_value_change=lambda e: st.update(hist_open=e.value)).classes(
                    "bm-card w-full").props("dense"):
                for r in runs:
                    status = {"done": _("done"), "running": _("running"), "stopped": _("stopped"),
                              "failed": _("failed")}.get(r["status"], r["status"])
                    if r["invalid"]:
                        status = _("no longer comparable")
                    with ui.row().classes("w-full items-center gap-2 no-wrap py-1"):
                        with ui.column().classes("gap-0 min-w-0 flex-1 cursor-pointer").on(
                                "click", lambda _e, rid=r["run_id"]: _open(rid)):
                            ui.label(f"{r['model_name'] or r['model_id']} · {settings_text(r, _)} · "
                                     f"{_pct(r['score'])}").classes(
                                "text-sm w-full").style("overflow:hidden;white-space:nowrap;text-overflow:ellipsis")
                            ui.label(f"{(r['started_at'] or '')[:16].replace('T', ' ')} · {status} · "
                                     f"{r['done']}/{r['n_cases']}").classes("text-xs bm-muted w-full")
                        if r["status"] == "stopped" and not r["invalid"] and snap and r["epoch"] == snap["epoch"]:
                            async def _resume(rid=r["run_id"], name=r["model_name"]) -> None:
                                try:
                                    await runner.start(user, token, name, resume=rid)
                                except Exception as exc:  # noqa: BLE001
                                    ui.notify(_("Could not continue: {e}").format(e=exc), type="warning")
                                _refresh_all()

                            ui.button(icon="play_arrow", on_click=_resume, color=None).props(
                                "flat dense round").tooltip(_("Continue"))
                        if r["status"] != "running":
                            async def _del(rid=r["run_id"]) -> None:
                                store.delete_run(rid)
                                await _refresh_in_place()

                            ui.button(icon="delete_outline", on_click=_del, color=None).props(
                                "flat dense round").classes("bm-muted").tooltip(_("Delete"))

        # ── One run ──────────────────────────────────────────────────────────
        def _detail(run_id: str) -> None:
            r = store.get_run(run_id)
            if not r or r["user"] != user:
                st["run"] = ""
                _results()
                return
            results = store.results(run_id)
            cases = _cases_cache()
            ui.button(_("All models"), icon="arrow_back", on_click=lambda: _open(""), color=None).props(
                "flat dense no-caps").classes("self-start")
            with ui.column().classes("bm-card p-3 gap-3"):
                with ui.column().classes("gap-0 min-w-0 w-full"):
                    ui.label(r["model_name"] or r["model_id"]).classes("text-lg font-semibold w-full")
                    ui.label(f"{r['model_id']} · {r['host'] or ''} · {_('embedding')} {r['embedding'] or '—'} · "
                             f"v{r['app_version']}").classes("bm-mono bm-muted w-full")
                    _st = store.run_settings(r)
                    _sent = sampling.label(_st.get("sent"), _st.get("think"))
                    _own = sampling.defaults_label(_st.get("model_defaults"))
                    _lines = [_("Sent: {v}").format(v=_sent) if _sent
                              else _("Sent: nothing — the model's own settings")]
                    if _own:
                        _lines.append(_("Model's own: {v}").format(v=_own))
                    if _st.get("max_output_tokens"):
                        _lines.append(_("Max. output tokens: {n}").format(n=_st["max_output_tokens"]))
                    ui.label(" · ".join(_lines)).classes("bm-mono bm-muted w-full").style(
                        "overflow-wrap:anywhere")
                    if r.get("batch"):  # the other repeats of this model and setting
                        sibs = sorted((x for x in store.runs(user) if x.get("batch") == r["batch"]),
                                      key=lambda x: x["started_at"] or "")
                        if len(sibs) > 1:
                            with ui.row().classes("items-center gap-1 w-full"):
                                ui.label(_("Runs of this batch:")).classes("text-xs bm-muted")
                                for i, x in enumerate(sibs, 1):
                                    ui.button(f"{i} · {_pct(x['score'])}", on_click=lambda _e, rid=x["run_id"]: _open(rid),
                                              color="primary" if x["run_id"] == run_id else None).props(
                                        "dense no-caps size=sm " + ("unelevated" if x["run_id"] == run_id else "flat"))
                    if r["invalid"]:
                        ui.label(_("No longer comparable: a document of the frozen archive is gone.")).classes(
                            "text-xs bm-bad")
                    if r["error"]:
                        ui.label(r["error"]).classes("text-xs bm-bad")
                    _j = judge.current(user, token)
                    if _j and _j["model_id"] and _j["model_id"] == r["model_id"]:
                        ui.label(_("Checked by the judge {model} — the tested model itself, which tends to agree "
                                   "with its own wording.").format(model=_j["name"])).classes("text-xs bm-bad")
                n = len(results)
                score = sum(x["score"] for x in results) / n if n else 0
                times = sorted(x["total_ms"] for x in results)
                ttfts = sorted(x["ttft_ms"] for x in results if x["ttft_ms"])
                speed = {f: sum(x.get(f) or 0 for x in results)
                         for f in ("gen_tokens", "gen_ms", "prefill_tokens", "prefill_ms")}
                with ui.row().classes("w-full gap-2"):
                    for v, k in ((_pct(score), _("score")),
                                 (f"{sum(1 for x in results if x['passed'])}/{n}", _("passed")),
                                 (_secs(times[len(times) // 2] if times else 0), _("median per answer")),
                                 (_secs(sum(times)), _("total time, all tests")),
                                 (_secs(r["load_ms"]) if r.get("load_ms") else "–", _("loading time")),
                                 (_secs(ttfts[len(ttfts) // 2] if ttfts else 0), _("median to first word")),
                                 (f"{sum(x['tool_calls'] for x in results) / n:.1f}" if n else "0", _("tool calls per test")),
                                 (f"{sum(x['out_tokens'] for x in results) / n:,.0f}" if n else "0", _("tokens written per test")),
                                 (f"{w:,.0f}" if (w := tok_rate(speed, "out")) else "–", _("tokens per second (output)")),
                                 (f"{p:,.0f}" if (p := tok_rate(speed, "prefill")) else "–",
                                  _("tokens per second (prefill)"))):
                        ui.html(f"<div class='bm-tile'><div class='v'>{html.escape(v)}</div>"
                                f"<div class='k'>{html.escape(k)}</div></div>")
                # by category
                cats: dict[str, list[float]] = {}
                for x in results:
                    cats.setdefault((cases.get(x["case_id"]) or {}).get("category") or _("Other"), []).append(x["score"])
                if cats:
                    rows = "".join(
                        f"<div style='display:grid;grid-template-columns:minmax(0,160px) 1fr 40px;gap:8px;"
                        f"align-items:center;font-size:12px'><span style='overflow:hidden;white-space:nowrap;"
                        f"text-overflow:ellipsis;color:var(--c-text-2)'>{html.escape(c)}</span>"
                        f"<div class='bm-track'><div class='bm-fill' style='width:{sum(v) / len(v) * 100:.1f}%'></div>"
                        f"</div><span style='text-align:right;font-variant-numeric:tabular-nums'>"
                        f"{_pct(sum(v) / len(v))}</span></div>"
                        for c, v in sorted(cats.items()))
                    ui.html(f"<div style='display:flex;flex-direction:column;gap:6px;width:100%'>{rows}</div>").classes(
                        "w-full")
            for x in results:
                _case_result(x, cases.get(x["case_id"]))

        def _decision(x: dict, d: dict) -> None:
            """The user's decision on an answer the code scored below 100: the check
            can be wrong (a refusal it did not recognise), and only the user overrules it."""
            def decide(passed: bool, rid=x["run_id"], cid=x["case_id"]) -> None:
                store.set_override(rid, cid, passed)
                st["focus"] = cid
                _refresh_all()

            if d.get("override"):
                with ui.row().classes("w-full items-center gap-2 px-2 py-1 rounded bm-note"):
                    ui.icon("person", size="xs").classes("bm-muted")
                    ui.label(_("Marked as correct by you (code check: {s})").format(
                        s=_pct(d.get("code_score")))).classes("text-xs flex-1 min-w-0")
                    ui.button(_("Undo"), on_click=lambda: decide(False), color=None).props("flat dense no-caps")
                return
            if x["error"] or x["score"] >= 1:  # a perfect score has nothing to overrule
                return
            with ui.row().classes("w-full items-center gap-2 px-2 py-1 rounded bm-note"):
                ui.label(_("You decide: was this answer right after all?")).classes(
                    "text-xs bm-muted flex-1 min-w-0")
                ui.button(_("Mark as correct"), on_click=lambda: decide(True), color=None).props(
                    "flat dense no-caps")

        def _case_result(x: dict, case: dict | None) -> None:
            d = x["details"] or {}
            ok = x["passed"]
            question = (case or {}).get("question") or _("(test deleted)")
            changed = case and case.get("version") != x["case_version"]
            exp = ui.expansion().classes("bm-card w-full").props(f"dense {'default-opened' if st.get('focus') == x['case_id'] else ''}")
            exp.props(f'id="case-{x["case_id"]}"')
            with exp.add_slot("header"):
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    ui.icon("check_circle" if ok else "cancel", size="sm").classes(
                        ("bm-ok" if ok else "bm-bad") + " flex-shrink-0").tooltip(_("passed") if ok else _("failed"))
                    with ui.column().classes("gap-0 min-w-0 flex-1"):
                        ui.label(question).classes("text-sm w-full").style("overflow-wrap:anywhere")
                        sub = f"{(case or {}).get('category') or ''} · {_secs(x['total_ms'])} · " \
                              f"{x['tool_calls']} {_('tools')}"
                        if changed:
                            sub += " · " + _("test changed since")
                        if d.get("override"):
                            sub += " · " + _("marked as correct by you")
                        ui.label(sub).classes("text-xs bm-muted w-full")
                    ui.label(_pct(x["score"])).classes("text-sm font-semibold flex-shrink-0").style(
                        "font-variant-numeric:tabular-nums")
            with exp:
                with ui.column().classes("w-full gap-2 px-2 pb-2"):
                    if x["error"]:
                        ui.label(x["error"]).classes("text-xs bm-bad")
                    _decision(x, d)

                    judge_name = ((d.get("judge") or {}).get("model") or "")

                    def check(okv: bool, text: str, quote: str | None = None) -> None:
                        with ui.element("div").classes("bm-check"):
                            ui.icon("check" if okv else "close", size="xs").classes("bm-ok" if okv else "bm-bad")
                            with ui.column().classes("gap-0 min-w-0"):
                                ui.label(text)
                                if quote is not None:  # the judge's yes, with the words it found
                                    ui.label(_("{model}: “{quote}”").format(model=judge_name, quote=quote)).classes(
                                        "text-xs bm-muted").style("overflow-wrap:anywhere")

                    if d.get("must_refuse"):
                        check(d.get("refused", False), _("Says the documents do not answer this"),
                              d.get("refused_judge"))
                    for f in d.get("facts") or []:
                        check(f["ok"], _("States {fact}").format(fact=f["text"]), f.get("judge"))
                    for f in d.get("forbidden") or []:
                        if f["hit"] and not f.get("counts", True):
                            # Named next to the right answer: context, not a mistake.
                            with ui.element("div").classes("bm-check"):
                                ui.icon("info", size="xs").classes("bm-muted")
                                ui.label(_("Also names {fact}, beside the right answer — not counted").format(
                                    fact=f["text"]))
                        else:
                            check(not f["hit"], _("Does not state {fact}").format(fact=f["text"]))
                    for doc in d.get("docs") or []:
                        want = f"#{doc['id']}" + (f" p.{doc['page']}" if doc.get("page") else "")
                        got = ", ".join(f"p.{p}" for p in doc.get("cited") or [] if p)
                        link = f"<a class='bm-doclink' href='#pbdoc-{int(doc['id'])}'>{html.escape(want)}</a>"
                        with ui.element("div").classes("bm-check"):
                            okv = doc["credit"] >= 1
                            ui.icon("check" if okv else "close", size="xs").classes("bm-ok" if okv else "bm-bad")
                            # Says what the answer's [^id-pN] markers pointed at — a page named
                            # only in the prose ("page 2 of invoice #937") is no reference.
                            if okv:
                                msg = _("Cites {doc}").format(doc=link)
                            elif doc["credit"] > 0:
                                msg = _("Cites {doc} — its references point to {got} only (half credit)").format(
                                    doc=link, got=html.escape(got))
                            else:
                                msg = _("Cites {doc} — no reference to it in the answer").format(doc=link)
                            ui.html(msg)
                    for k in d.get("keywords") or []:
                        check(k["ok"], _("Uses the word {w}").format(w=k["text"]), k.get("judge"))
                    ui.label(_("Answer")).classes("text-xs bm-muted mt-1")
                    ui.markdown(_plain_refs(x["answer"]) or "—", extras=MD_EXTRAS).classes("bm-answer w-full")
                    tools = d.get("tools") or []
                    if tools:
                        ui.label(_("Tools")).classes("text-xs bm-muted mt-1")
                        for t in tools:
                            arg = json.dumps(t.get("input") or {}, ensure_ascii=False)
                            ui.label(f"{t.get('tool')} {arg[:160]}" + (f" · {_secs(t.get('ms'))}" if t.get("ms") else "")
                                     ).classes("bm-mono bm-muted w-full")
                    ui.label(f"{_('first word')} {_secs(x['ttft_ms'])} · {x['rounds']} {_('model calls')} · "
                             f"{x['in_tokens']:,} {_('tokens read')} · {x['out_tokens']:,} {_('written')}").classes(
                        "text-xs bm-muted")

        # ── Tests ────────────────────────────────────────────────────────────
        def _tests_view() -> None:
            ready, waiting = _cases_now()
            wait_ids = {c["case_id"] for c in waiting}
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(_("{n} tests in your next run").format(n=len(ready))).classes("text-sm font-semibold")
                ui.button(_("New test"), icon="add", on_click=lambda: open_case_dialog(
                    None, owner=user, token=token, on_saved=_refresh_in_place)).props("unelevated dense no-caps").classes(
                    "bg-primary text-white")
            ui.label(_("Tests from the admin are shown when you can open their documents. Your own tests are "
                       "yours alone; \"Use as benchmark test\" in a chat answer's menu starts one from that "
                       "answer.")).classes("text-xs bm-muted")
            groups = (("mine", _("Your tests")), ("shared", _("Tests for everyone")))
            allc = [c for c in store.list_cases() if c["owner"] in ("", user)]
            for key, title in groups:
                items = [c for c in allc if (c["owner"] == user) == (key == "mine")]
                if not items:
                    continue
                ui.label(title).classes("text-xs bm-muted mt-2")
                with ui.column().classes("bm-card gap-0"):
                    for c in items:
                        editable = c["owner"] == user or (admin and c["owner"] == "")
                        with ui.row().classes("w-full items-center gap-2 no-wrap px-3 py-2").style(
                                "border-top:1px solid var(--c-border)"):
                            icon = "do_not_disturb_on" if c["expect"]["must_refuse"] else "quiz"
                            ui.icon(icon, size="xs").classes("bm-muted flex-shrink-0")
                            with ui.column().classes("gap-0 min-w-0 flex-1"):
                                ui.label(c["question"]).classes("text-sm w-full").style(
                                    "overflow:hidden;white-space:nowrap;text-overflow:ellipsis")
                                meta = [c["category"]] if c["category"] else []
                                if c["expect"]["facts"]:
                                    meta.append(" · ".join(c["expect"]["facts"])[:80])
                                if not c["enabled"]:
                                    meta.append(_("not included"))
                                elif c["case_id"] in wait_ids:
                                    meta.append(_("needs a fresh start"))
                                elif not any(r == c for r in ready):
                                    meta.append(_("document not visible to you"))
                                ui.label(" · ".join(meta)).classes("text-xs bm-muted w-full").style(
                                    "overflow:hidden;white-space:nowrap;text-overflow:ellipsis")
                            if editable:
                                ui.button(icon="edit", color=None, on_click=lambda c=c: open_case_dialog(
                                    c, owner=c["owner"], token=token, kind=c["kind"], admin=admin,
                                    on_saved=_refresh_in_place)).props("flat dense round")

        body()

    def _open(run_id: str) -> None:
        st["run"] = run_id
        st["focus"] = ""
        ui.navigate.history.replace(f"/benchmark?run={run_id}" if run_id else "/benchmark")
        body.refresh()
        # A run's answers (or back to all models) start at the top — on purpose,
        # unlike every other redraw, which keeps the reader's place.
        ui.run_javascript("window.__bmTop&&window.__bmTop()")

    def _on_open(e) -> None:
        _open(str(e.args))

    def _on_cell(e) -> None:
        rid, cid = (list(e.args) + ["", ""])[:2]
        st["run"], st["focus"] = rid, cid
        ui.navigate.history.replace(f"/benchmark?run={rid}")
        body.refresh()
        ui.run_javascript("window.__bmTop&&window.__bmTop()")
        if cid:
            ui.run_javascript(f"setTimeout(()=>document.getElementById({json.dumps('case-' + cid)})"
                              f"?.scrollIntoView({{behavior:'smooth',block:'center'}}),150)")

    def _sort_by(k: str) -> None:
        """A column head: sort by it, better first; the same head again turns the order round."""
        if k not in _SORT_KEYS:
            return
        cur, desc = st["sort"]
        desc = (not desc) if k == cur else _SORT_DESC[k]
        st["sort"] = (k, desc)
        set_pref("bench_sort", k)
        set_pref("bench_sort_desc", desc)
        body.refresh()

    ui.on("bench_open", _on_open)
    ui.on("bench_cell", _on_cell)
    ui.on("bench_sort", lambda e: _sort_by(str(e.args)))

    def _hide(key: str) -> None:
        """A legend entry: its marks leave the chart, or come back."""
        st["hidden"].symmetric_difference_update({key})
        set_pref("bench_hidden", sorted(st["hidden"]))
        body.refresh()

    ui.on("bench_hide", lambda e: _hide(str(e.args)))

    def _expand(rid: str) -> None:
        st["expanded"].symmetric_difference_update({rid})
        body.refresh()

    ui.on("bench_expand", lambda e: _expand(str(e.args)))

    from app_ui.document_dialog import create_document_dialog

    open_document, _doc_dlg = create_document_dialog()

    async def _open_doc(e) -> None:
        """A document of a result, in its detail view. Test documents are hidden
        everywhere but a run; here the user sees what their runs see — their
        frozen archive — and Paperless still checks their own token."""
        from config.settings import settings
        from models.result_document import DocumentResult
        from services.paperless import PaperlessClient

        try:
            doc_id = int(e.args)
        except (TypeError, ValueError):
            return
        snap_now = store.snapshot(user)
        doc = None
        if snap_now and doc_id in snap_now["ids"]:
            try:
                doc = await PaperlessClient(settings.paperless_url, token).get_document(doc_id)
            except Exception:  # noqa: BLE001 — gone, or no longer the user's
                doc = None
        if not doc:
            ui.notify(_("#{id} not found").format(id=doc_id), type="warning")
            return
        await open_document(DocumentResult(document=doc))

    ui.on(_DOC_EVENT, _open_doc)

    def _on_view(e) -> None:
        st["view"] = e.value
        set_pref("bench_view", e.value)
        body.refresh()

    view_toggle.on_value_change(_on_view)

    def _refresh_all() -> None:
        control.refresh()
        body.refresh()

    async def _refresh_in_place() -> None:
        """Redraw after an edit or delete without leaving the reader's place: a
        refresh rebuilds the whole list, the page shrinks for a moment, and the
        browser threw the reader back to the top."""
        try:
            y = float(await ui.run_javascript("window.scrollY", timeout=2) or 0)
        except Exception:  # noqa: BLE001 — no answer: redraw anyway
            y = 0.0
        _refresh_all()
        if y:
            ui.run_javascript(f"setTimeout(()=>window.scrollTo(0,{y}),60)")

    async def _poll() -> None:
        r = store.running_run()
        js = judge.state(user)
        key = ((r["run_id"], len(store.done_case_ids(r["run_id"]))) if r else None,
               js["done"] if js else None)
        if r or key != st["last_status"]:
            control.refresh()
            if key != st["last_status"]:
                if not (st["view"] == "results" and st["run"]):
                    body.refresh()
                elif not js and st["last_status"] and st["last_status"][1] is not None:
                    await _refresh_in_place()  # the judge is done: this run's scores changed
        st["last_status"] = key

    ui.timer(1.5, _poll)

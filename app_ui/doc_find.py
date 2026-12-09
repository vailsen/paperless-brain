"""Search inside one document: the document dialog's "Full text" tab.

Runs in the browser — the text is on the page already, and a round trip per
keystroke would make typing lag. Every hit in the full text is marked, the
current one stronger, with a counter and previous/next (Enter / Shift+Enter,
Esc clears, Ctrl/Cmd+F focuses the field while the tab is open). Below the
field, the pages with hits ("p. 3 · 2×", from the sidecar's page texts); a page
opens the page viewer on that page with the hits marked on the PDF's own text
layer (`page_viewer`, `openDoc(…, find)`) — a scan without a text layer opens
on the page, unmarked.

**One matching rule everywhere** (`__pbFindNorm`): case, spaces and separators
are ignored, so "VS 26/199" finds "VS26-199" and "de89 3704" an IBAN printed in
groups — the rule `search_exact` follows. A query needs two letters or digits.
"""

from __future__ import annotations

import html as _html
import json

DOC_FIND_HTML = """<style>
.pbf-bar { display: flex; align-items: center; gap: 4px; padding: 6px 8px 6px 12px;
           border-bottom: 1px solid var(--c-border); background: var(--c-surface); flex-shrink: 0; }
.pbf-field { flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; height: 32px;
             padding: 0 8px; border: 1px solid var(--c-border); border-radius: 8px;
             background: var(--c-bg); color: var(--c-text-muted); }
.pbf-field:focus-within { border-color: var(--c-accent-border); color: var(--c-text-2); }
.pbf-field .material-icons { font-size: 18px; }
.pbf-in { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent;
          color: var(--c-text); font-size: .875rem; }
.pbf-count { font-size: .75rem; color: var(--c-text-muted); white-space: nowrap;
             font-variant-numeric: tabular-nums; }
.pbf-btn { width: 30px; height: 30px; border: 0; border-radius: 50%; background: none;
           color: var(--c-text-2); display: flex; align-items: center; justify-content: center;
           cursor: pointer; flex-shrink: 0; }
.pbf-btn:hover { background: var(--c-surface-2); color: var(--c-text); }
.pbf-btn:disabled { opacity: .35; cursor: default; background: none; }
.pbf-btn .material-icons { font-size: 20px; }
.pbf-pages { display: none; flex-wrap: wrap; align-items: center; gap: 4px; padding: 6px 12px;
             border-bottom: 1px solid var(--c-border); flex-shrink: 0; font-size: .75rem;
             color: var(--c-text-muted); }
.pbf-pages.is-on { display: flex; }
.pbf-page { border: 1px solid var(--c-border); border-radius: 999px; padding: 1px 8px;
            background: var(--c-surface); color: var(--c-text-2); cursor: pointer;
            font-size: .75rem; display: inline-flex; align-items: center; gap: 3px; }
.pbf-page:hover { border-color: var(--c-border-strong); color: var(--c-text); }
.pbf-page .material-icons { font-size: 14px; }
mark.pbf-hit { background: var(--c-hl); color: inherit; border-radius: 2px; padding: 0; }
mark.pbf-hit.is-cur { background: var(--c-hl-line); box-shadow: 0 0 0 1px var(--c-hl-line); }
</style>
<script>
(function () {
  if (window.__pbFindNorm) return;
  var SKIP = /[^\\p{L}\\p{N}]/u;
  // text → {text: lowercased, no spaces or separators; map: index in the original per char}
  window.__pbFindNorm = function (s) {
    var out = '', map = [];
    s = String(s || '');
    for (var i = 0; i < s.length; i++) {
      var c = s[i];
      if (SKIP.test(c)) continue;
      var l = c.toLowerCase();
      for (var k = 0; k < l.length; k++) { out += l[k]; map.push(i); }
    }
    return { text: out, map: map };
  };
  var norm = window.__pbFindNorm;

  function count(hay, q) {
    var n = 0, at = hay.indexOf(q);
    while (at >= 0) { n++; at = hay.indexOf(q, at + q.length); }
    return n;
  }
  function fmt(t, vals) {
    return String(t || '').replace(/\\{(\\w+)\\}/g, function (_m, k) { return vals[k]; });
  }
  function clear(box) {
    box.querySelectorAll('mark.pbf-hit').forEach(function (m) {
      var p = m.parentNode;
      while (m.firstChild) p.insertBefore(m.firstChild, m);
      p.removeChild(m);
      p.normalize();
    });
    box.__pbfHits = [];
    box.__pbfCur = -1;
  }
  function mark(box, q) {
    var root = box.querySelector('.pbf-text');
    if (!root) return;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), nodes = [], text = '', owner = [];
    while (walker.nextNode()) {
      var node = walker.currentNode, n = norm(node.nodeValue);
      nodes.push(node);
      text += n.text;
      for (var k = 0; k < n.map.length; k++) owner.push([nodes.length - 1, n.map[k]]);
    }
    var found = [], at = text.indexOf(q);
    while (at >= 0) { found.push(at); at = text.indexOf(q, at + q.length); }
    // From the last hit back: splitting a text node keeps its first part as
    // the same node, so the offsets of the hits before stay valid.
    var hits = [];
    for (var f = found.length - 1; f >= 0; f--) {
      var a = owner[found[f]], b = owner[found[f] + q.length - 1], parts = [];
      for (var ni = b[0]; ni >= a[0]; ni--) {
        var nd = nodes[ni];
        var s = ni === a[0] ? a[1] : 0, e = ni === b[0] ? b[1] + 1 : nd.nodeValue.length;
        if (e <= s) continue;
        if (e < nd.nodeValue.length) nd.splitText(e);
        var mid = s > 0 ? nd.splitText(s) : nd;
        var m = document.createElement('mark');
        m.className = 'pbf-hit';
        mid.parentNode.insertBefore(m, mid);
        m.appendChild(mid);
        parts.unshift(m);
      }
      hits.unshift(parts);
    }
    box.__pbfHits = hits;
  }
  function go(box, step) {
    var hits = box.__pbfHits || [];
    if (!hits.length) return;
    if (box.__pbfCur >= 0) hits[box.__pbfCur].forEach(function (m) { m.classList.remove('is-cur'); });
    box.__pbfCur = (box.__pbfCur + step + hits.length) % hits.length;
    hits[box.__pbfCur].forEach(function (m) { m.classList.add('is-cur'); });
    hits[box.__pbfCur][0].scrollIntoView({ block: 'center' });
    label(box);
  }
  function label(box) {
    var hits = box.__pbfHits || [], c = box.querySelector('.pbf-count'), q = box.__pbfQ || '';
    c.textContent = q.length < 2 ? '' : hits.length
      ? fmt(box.getAttribute('data-of'), { i: box.__pbfCur + 1, n: hits.length })
      : box.getAttribute('data-none');
    box.querySelectorAll('.pbf-prev, .pbf-next').forEach(function (b) { b.disabled = hits.length < 2; });
  }
  function pages(box, q) {
    var row = box.querySelector('.pbf-pages'), texts = [];
    try { texts = JSON.parse(box.getAttribute('data-pt') || '[]'); } catch (e) { texts = []; }
    row.querySelectorAll('.pbf-page').forEach(function (b) { b.remove(); });
    var any = false;
    if (q.length >= 2) texts.forEach(function (t, i) {
      var n = count(norm(t).text, q);
      if (!n) return;
      any = true;
      var b = document.createElement('button');
      b.className = 'pbf-page';
      b.setAttribute('data-p', i);
      b.innerHTML = '<span class="material-icons">description</span>';
      b.appendChild(document.createTextNode(fmt(box.getAttribute('data-page'), { p: i + 1, n: n })));
      row.appendChild(b);
    });
    row.classList.toggle('is-on', any);
  }
  function run(box) {
    var q = norm(box.querySelector('.pbf-in').value).text;
    if (q === box.__pbfQ) return;
    clear(box);
    box.__pbfQ = q;
    if (q.length >= 2) mark(box, q);
    pages(box, q);
    label(box);
    if ((box.__pbfHits || []).length) go(box, 1);
  }

  var timer = null;
  document.addEventListener('input', function (e) {
    var box = e.target.closest && e.target.closest('.pbf');
    if (!box || !e.target.classList.contains('pbf-in')) return;
    clearTimeout(timer);
    timer = setTimeout(function () { run(box); }, 150);
  });
  document.addEventListener('keydown', function (e) {
    var box = e.target.closest && e.target.closest('.pbf');
    if (box && e.target.classList.contains('pbf-in')) {
      if (e.key === 'Enter') { e.preventDefault(); clearTimeout(timer); run(box); go(box, e.shiftKey ? -1 : 1); }
      else if (e.key === 'Escape' && e.target.value) {
        e.preventDefault(); e.stopPropagation(); e.target.value = ''; run(box);
      }
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === 'f' || e.key === 'F')) {
      var open = Array.prototype.filter.call(document.querySelectorAll('.pbf-in'), function (i) {
        return i.offsetParent;
      }).pop();
      if (open) { e.preventDefault(); open.focus(); open.select(); }
    }
  }, true);
  document.addEventListener('click', function (e) {
    var box = e.target.closest && e.target.closest('.pbf');
    if (!box) return;
    if (e.target.closest('.pbf-prev')) go(box, -1);
    else if (e.target.closest('.pbf-next')) go(box, 1);
    else {
      var p = e.target.closest('.pbf-page');
      if (p && window.__pbViewer) {
        window.__pbViewer.openDoc(+box.getAttribute('data-doc'), +box.getAttribute('data-n'),
                                  +p.getAttribute('data-p'), box.querySelector('.pbf-in').value);
      }
    }
  });
})();
</script>"""


def panel_html(doc_id: int, page_texts: list[str], body_html: str, _, *, marked: bool = False) -> str:
    """The whole "Full text" panel: the search field, the row of pages with
    hits and the text (`body_html`, scrolling on its own below the field).
    `marked`: the text carries a search hit's marks (`dl-marked`, scrolled to
    when the tab opens)."""
    attrs = {
        "data-doc": str(doc_id),
        "data-n": str(len(page_texts)),
        "data-pt": json.dumps(page_texts, ensure_ascii=False),
        "data-of": _("{i} of {n}"),
        "data-none": _("No match"),
        "data-page": _("p. {p} · {n}×"),
    }
    a = " ".join(f'{k}="{_html.escape(v, quote=True)}"' for k, v in attrs.items())
    ph = _html.escape(_("Search in this document"), quote=True)
    pages_row = (
        f'<div class="pbf-pages"><span>{_html.escape(_("Show in the PDF:"))}</span></div>'
        if page_texts else ""
    )
    return (
        f'<div class="pbf" {a} style="display:flex;flex-direction:column;height:100%;min-height:0;">'
        '<div class="pbf-bar">'
        '<label class="pbf-field"><span class="material-icons">search</span>'
        f'<input class="pbf-in" type="search" placeholder="{ph}" aria-label="{ph}" autocomplete="off">'
        '<span class="pbf-count"></span></label>'
        f'<button class="pbf-btn pbf-prev" disabled title="{_html.escape(_("Previous hit (Shift+Enter)"))}">'
        '<span class="material-icons">keyboard_arrow_up</span></button>'
        f'<button class="pbf-btn pbf-next" disabled title="{_html.escape(_("Next hit (Enter)"))}">'
        '<span class="material-icons">keyboard_arrow_down</span></button>'
        '</div>'
        f'{pages_row}'
        '<div style="flex:1;min-height:0;overflow:auto;padding:16px;">'
        f'<div class="pbf-text{" dl-marked" if marked else ""}">{body_html}</div>'
        '</div></div>'
    )

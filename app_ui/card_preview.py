"""Hover a document card: a small preview of the PDF to scroll through, as in
Paperless-ngx (docs/hybrid-ingestion-plan.md, "Document card preview").

Pointer devices only (`(hover: hover)`); a touch opens the document as before.
A card's thumbnail carries `data-pb-doc` and `data-pb-pages`; after a short
hover a panel beside it — 600 px wide, as tall as the window, scrolling
through the pages at their own proportions — shows the small page renders (`/api/doc-image/…?s=1`,
the Source pane's, behind the same access check), each loaded only when it
scrolls into view. Leaving card and panel closes it.
"""

#: At most this many pages in the panel (a 300-page contract is not previewed whole).
MAX_PAGES = 40

#: The panel's width in px; its height is the window's, and it scrolls.
WIDTH = 600

CARD_PREVIEW_JS = """<script>
(() => {
  if (window.__pbCardPrev || !matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  window.__pbCardPrev = true;
  const MAX = %d, W = %d;
  let panel = null, timer = null, hideTimer = null, current = null;
  const css = document.createElement('style');
  css.textContent = `#pb-card-prev{position:fixed;z-index:6000;width:${W}px;top:8px;height:calc(100vh - 16px);
    overflow-y:auto;overscroll-behavior:contain;background:var(--c-surface);border:1px solid var(--c-border);border-radius:8px;
    box-shadow:0 8px 28px rgba(0,0,0,.35);padding:8px;display:flex;flex-direction:column;gap:8px}
    #pb-card-prev img{width:100%%;height:auto;flex:0 0 auto;display:block;border-radius:3px;background:#fff;
      aspect-ratio:1/1.414}
    #pb-card-prev img.pb-cp-done{aspect-ratio:auto}
    #pb-card-prev .pb-cp-n{font-size:.7rem;color:var(--c-text-muted);text-align:right;margin-top:-4px}`;
  document.head.appendChild(css);
  let io = null;
  function close() {
    clearTimeout(timer); clearTimeout(hideTimer);
    if (panel) { panel.remove(); panel = null; }
    if (io) { io.disconnect(); io = null; }
    current = null;
  }
  function open(el) {
    const id = el.dataset.pbDoc, n = Math.min(parseInt(el.dataset.pbPages || '1', 10) || 1, MAX);
    close();
    current = el;
    panel = document.createElement('div');
    panel.id = 'pb-card-prev';
    io = new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting && e.target.dataset.src) {
        const im = e.target;
        im.onload = () => im.classList.add('pb-cp-done');
        im.src = im.dataset.src; delete im.dataset.src; io.unobserve(im);
      }
    }, {root: panel, rootMargin: '300px'});
    for (let p = 1; p <= n; p++) {
      const img = document.createElement('img');
      img.alt = '';
      img.dataset.src = `/api/doc-image/${id}/${p}?s=1`;
      panel.appendChild(img);
      const lab = document.createElement('div');
      lab.className = 'pb-cp-n'; lab.textContent = `${p} / ${el.dataset.pbPages || n}`;
      panel.appendChild(lab);
      io.observe(img);
    }
    panel.addEventListener('mouseenter', () => clearTimeout(hideTimer));
    panel.addEventListener('mouseleave', () => { hideTimer = setTimeout(close, 250); });
    panel.addEventListener('click', () => { const t = current; close(); t && t.click(); });
    document.body.appendChild(panel);
    // As tall as the window, beside the card (the side with room).
    const r = el.getBoundingClientRect(), w = Math.min(W, innerWidth - 16), gap = 10;
    panel.style.width = w + 'px';
    let left = r.right + gap;
    if (left + w > innerWidth - 8) left = r.left - w - gap;
    panel.style.left = Math.max(8, Math.min(left, innerWidth - w - 8)) + 'px';
  }
  document.addEventListener('mouseover', (ev) => {
    const el = ev.target.closest && ev.target.closest('[data-pb-doc]');
    if (!el) return;
    clearTimeout(hideTimer);
    if (el === current) return;
    clearTimeout(timer);
    timer = setTimeout(() => open(el), 450);
  });
  document.addEventListener('mouseout', (ev) => {
    const el = ev.target.closest && ev.target.closest('[data-pb-doc]');
    if (!el || (ev.relatedTarget && el.contains(ev.relatedTarget))) return;
    clearTimeout(timer);
    if (panel && ev.relatedTarget && panel.contains(ev.relatedTarget)) return;
    hideTimer = setTimeout(close, 250);
  });
  addEventListener('scroll', (ev) => { if (panel && !panel.contains(ev.target)) close(); }, true);
})();
</script>""" % (MAX_PAGES, WIDTH)

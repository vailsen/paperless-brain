"""Hover a document card: a small preview of the PDF to scroll through, as in
Paperless-ngx (docs/hybrid-ingestion-plan.md, "Document card preview").

Pointer devices only (`(hover: hover)`); a touch opens the document as before.
A card's thumbnail carries `data-pb-doc`, `data-pb-pages` and `data-pb-title`;
after a short hover a popover over the card — the title on top, below it a
window of `HEIGHT` px that scrolls through the pages at full width and their
own proportions — shows the small page renders (`/api/doc-image/…?s=1`, the
Source pane's, behind the same access check), each loaded only when it
scrolls into view. Leaving card and popover closes it; a click opens the
document.
"""

#: At most this many pages in the panel (a 300-page contract is not previewed whole).
MAX_PAGES = 40

#: The popover's width and the height of its scrolling page window, in px
#: (both shrink to fit a small window).
WIDTH = 760
HEIGHT = 540

CARD_PREVIEW_JS = """<script>
(() => {
  if (window.__pbCardPrev || !matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  window.__pbCardPrev = true;
  const MAX = %d, W = %d, H = %d;
  let panel = null, timer = null, hideTimer = null, current = null;
  const css = document.createElement('style');
  css.textContent = `#pb-card-prev{position:fixed;z-index:6000;background:var(--c-surface);
    border:1px solid var(--c-border);border-radius:10px;box-shadow:0 10px 32px rgba(0,0,0,.4);
    padding:10px 12px 12px;display:flex;flex-direction:column;gap:8px;cursor:pointer}
    #pb-card-prev .pb-cp-t{font-weight:600;font-size:.95rem;line-height:1.3;color:var(--c-text);
      overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;word-break:break-word}
    #pb-card-prev .pb-cp-s{overflow-y:auto;overscroll-behavior:contain;display:flex;flex-direction:column;
      gap:8px;border-radius:4px}
    #pb-card-prev img{width:100%%;height:auto;flex:0 0 auto;display:block;background:#fff;aspect-ratio:1/1.414}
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
    const w = Math.min(W, innerWidth - 16);
    panel.style.width = w + 'px';
    if (el.dataset.pbTitle) {
      const t = document.createElement('div');
      t.className = 'pb-cp-t'; t.textContent = el.dataset.pbTitle;
      panel.appendChild(t);
    }
    const scroller = document.createElement('div');
    scroller.className = 'pb-cp-s';
    scroller.style.height = Math.min(H, innerHeight - 120) + 'px';
    panel.appendChild(scroller);
    io = new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting && e.target.dataset.src) {
        const im = e.target;
        im.onload = () => im.classList.add('pb-cp-done');
        im.src = im.dataset.src; delete im.dataset.src; io.unobserve(im);
      }
    }, {root: scroller, rootMargin: '400px'});
    for (let p = 1; p <= n; p++) {
      const img = document.createElement('img');
      img.alt = '';
      img.dataset.src = `/api/doc-image/${id}/${p}?s=1`;
      scroller.appendChild(img);
      if (n > 1) {
        const lab = document.createElement('div');
        lab.className = 'pb-cp-n'; lab.textContent = `${p} / ${el.dataset.pbPages || n}`;
        scroller.appendChild(lab);
      }
      io.observe(img);
    }
    panel.addEventListener('mouseenter', () => clearTimeout(hideTimer));
    panel.addEventListener('mouseleave', () => { hideTimer = setTimeout(close, 250); });
    panel.addEventListener('click', () => { const t = current; close(); t && t.click(); });
    document.body.appendChild(panel);
    // Over the card, centred on it; kept inside the window.
    const r = el.getBoundingClientRect(), ph = panel.offsetHeight;
    const left = r.left + r.width / 2 - w / 2;
    panel.style.left = Math.max(8, Math.min(left, innerWidth - w - 8)) + 'px';
    panel.style.top = Math.max(8, Math.min(r.top - 40, innerHeight - ph - 8)) + 'px';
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
</script>""" % (MAX_PAGES, WIDTH, HEIGHT)

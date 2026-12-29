# app_ui/layout.py

import html as _html
import json

from nicegui import app as ng_app
from nicegui import ui

from app_ui.brand import head_html, paperless_leaf_svg, wordmark_html
from app_ui.doc_find import DOC_FIND_HTML
from app_ui.page_viewer import PAGE_VIEWER_HTML
from app_ui.theme import apply_theme
from config.version import __version__
from i18n import get_translator
from services import paperless_links
from services.admin import is_admin
from services.session_auth import clear_session, get_session_token

# A real <a href> rather than a click handler: that is what makes middle-click
# ("open in new tab"), ctrl-click and "copy link address" work. A div with an
# on_click looks identical and supports none of them.
_LOGO_HTML = wordmark_html()

_MOBILE_HEADER_CSS = (
    "<style>"
    ".q-page{min-height:calc(100svh - var(--q-header-height,52px))!important;}"
    # Pre-hydration FOUC: before Vue mounts, <q-menu> is an unknown inline tag
    # whose children paint (Edge flashes the user dropdown on navigation).
    # After mount Quasar replaces the tag, so this rule has no effect then.
    "q-menu{display:none!important;}"
    ".mobile-nav-btn{display:none!important;}"
    # Nav icon colour lives in theme.py — icons inherit the label's colour and the
    # active item is the only differentiated one.
    ".nav-btn .q-btn__content{font-size:0.875rem!important;font-weight:500!important;gap:5px!important;}"
    # The modules go into the menu whenever they do not fit in one row
    # (NAV_FIT_JS), not only below 768 px — a half-width desktop window wrapped
    # the header into two rows.
    "body.pb-nav-compact .desktop-nav-btn{display:none!important;}"
    "body.pb-nav-compact .mobile-nav-btn{display:inline-flex!important;}"
    # Compact: the module switcher names the module, so the wordmark shrinks to
    # the mark and Help moves into the user menu to make room for it.
    "body.pb-nav-compact .pb-brand .logo-text{display:none!important;}"
    "body.pb-nav-compact .pb-help-btn{display:none!important;}"
    ".pb-help-item{display:none!important;}"
    "body.pb-nav-compact .pb-help-item{display:flex!important;}"
    ".nav-switcher .q-btn__content{flex-wrap:nowrap;gap:6px;max-width:46vw;}"
    ".nav-switcher .q-btn__content .block{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
    "font-size:.875rem;font-weight:500;}"
    "@media(max-width:767px){"
    ".desktop-nav-btn{display:none!important;}"
    ".mobile-nav-btn{display:inline-flex!important;}"
    ".mobile-hidden{display:none!important;}"
    ".pb-brand .logo-text{display:none!important;}"
    ".pb-help-btn{display:none!important;}"
    ".pb-help-item{display:flex!important;}"
    ".app-header{padding-left:8px!important;padding-right:8px!important;gap:6px!important;}"
    ".doc-card{width:312px!important;}"
    ".doc-cards-row{justify-content:center!important;}"
    "}"
    "</style>"
)

# Collapse the module buttons into the menu when the header would wrap: take
# the class off, see whether the header's visible children still share one
# row, put it back if not. Synchronous, so the browser never paints the
# two-row state. Re-checked on resize and once the fonts are in.
NAV_FIT_JS = """<script>(function(){
function fit(){
  var h=document.querySelector('.app-header');if(!h)return false;
  var b=document.body;b.classList.remove('pb-nav-compact');
  var kids=[].filter.call(h.children,function(e){var r=e.getBoundingClientRect();return r.width>0&&r.height>0;});
  if(!kids.length)return true;
  var top=kids[0].getBoundingClientRect().top,wrapped=false;
  for(var i=1;i<kids.length;i++){if(Math.abs(kids[i].getBoundingClientRect().top-top)>8){wrapped=true;break;}}
  if(!wrapped&&h.scrollWidth>h.clientWidth+2)wrapped=true;
  if(wrapped)b.classList.add('pb-nav-compact');
  return true;
}
var t=null;function later(){clearTimeout(t);t=setTimeout(fit,60);}
window.addEventListener('resize',later);
var n=0,iv=setInterval(function(){if(fit()||++n>100){clearInterval(iv);}},50);
if(document.fonts&&document.fonts.ready)document.fonts.ready.then(fit);
window.addEventListener('load',fit);
window.__pbNavFit=fit;
})();</script>"""

def nav_items(place: str = "header") -> list[tuple[str, str, str]]:
    """(icon, label msgid, path) of the modules this user sees whose entry is
    in `place`, in menu order — from the one registry, `app_ui/modules.py`."""
    from app_ui.modules import visible_modules

    return [(m.icon, m.label, m.path) for m in visible_modules() if m.place == place]


def user_icon(username: str) -> str:
    """Icon for a user. Shape, not colour, carries the distinction.

    Users used to get a deterministic hue from their name. That is identity, not
    state, and it put a third meaning on the accent — the same purple as the
    active nav item and the user's own message bubble. An accent that appears in
    three unrelated roles has stopped being an accent. The admin still reads as
    admin because the glyph differs, which also survives a greyscale screenshot.
    """
    from services.admin import is_admin

    return "admin_panel_settings" if username == "Superuser" or is_admin(username) else "person"


def _current_path() -> str:
    """Path of the page being built, for the active nav marker.

    ui.context is only populated inside a page handler; outside one (tests, a
    disconnected client) no item is marked active, which is the safe default.
    """
    try:
        return ui.context.client.request.url.path
    except Exception:
        return ""


def _is_active(nav_path: str, current: str) -> bool:
    if nav_path == "/":
        return current == "/"
    return current == nav_path or current.startswith(nav_path + "/")


def require_auth() -> bool:
    """Returns True if authenticated. Call at the top of protected pages."""
    if not get_session_token():
        _remember_target()
        ui.navigate.to("/login")
        return False
    return True


def _remember_target() -> None:
    """Where the user was going — a push notification's finding, say — so the
    login leads there instead of the dashboard. A path of this app only."""
    from nicegui import app as ng_app
    from nicegui import context

    try:
        url = context.client.request.url
        target = url.path + (f"?{url.query}" if url.query else "")
        if target.startswith("/") and not target.startswith("//") and target not in ("/", "/login"):
            ng_app.storage.user["after_login"] = target
    except Exception:  # noqa: BLE001 — no request (a handler): the dashboard it is
        pass


def take_login_target() -> str:
    """The remembered target, once."""
    from nicegui import app as ng_app

    target = str(ng_app.storage.user.pop("after_login", "") or "")
    # Nothing remembered: the user's start page (`/start`, app_ui/modules.py).
    return target if target.startswith("/") and not target.startswith("//") else "/start"


# A link to another site opens in a new tab — everywhere, including links a
# model writes into an answer, which arrive as plain markdown without a target.
# Leaving PaperlessBrain mid-conversation would drop the chat's live state.
_EXTERNAL_LINKS_JS = """<script>
document.addEventListener('click', function(e) {
  if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
  var a = e.target.closest && e.target.closest('a[href]');
  if (!a || a.target) return;
  var href = a.getAttribute('href') || '';
  if (!/^https?:/i.test(href)) return;
  try { if (new URL(href).origin === location.origin) return; } catch (_) { return; }
  e.preventDefault();
  window.open(href, '_blank', 'noopener');
});
</script>"""

# Coming back to the app on a phone. Switching to another app suspends the
# PWA; the server keeps the page alive (`reconnect_timeout=300`), but the
# socket did not survive, and socket.io only found out on its own clock: a
# dead socket the phone kept looked connected until the heartbeat ran out,
# and a closed one waited out a 0.5–1.5 s backoff that grows while the radio
# wakes up. So, on the way back (visible again, bfcache restore, network
# back): a socket that is down reconnects now; one that claims to be up must
# answer a round trip (`pb_alive`, main.py) within 1.5 s or it is replaced.
# The retry backoff starts at 150 ms. Reconnecting keeps NiceGUI's message
# position (`next_message_id`), the same as its own reconnect does.
SOCKET_REVIVE_JS = """<script>
(function(){
  var hiddenAt = 0, busy = false;
  function sock(){ var s = window.socket; return (s && s.io) ? s : null; }
  (function tune(){
    var s = sock();
    if(!s){ return setTimeout(tune, 200); }
    s.io.reconnectionDelay(150); s.io.reconnectionDelayMax(2500); s.io.randomizationFactor(0.2);
    // NiceGUI reloads the page when a connection attempt times out. A phone
    // radio waking up after an app switch can take longer than the default
    // 20 s — give it a minute before reloading is the only way out.
    try { s.io.timeout(60000); } catch(e){}
  })();
  // Why the page reloaded, in the server log ("[revive]"): NiceGUI announces
  // every reload it triggers on the console first; a page Android discarded
  // in the background says so on its next load (document.wasDiscarded).
  function report(kind, reason){
    try {
      var body = JSON.stringify({kind: kind, reason: String(reason || '').slice(0, 200),
        path: location.pathname, hidden_ms: hiddenAt ? Date.now() - hiddenAt : 0});
      navigator.sendBeacon('/api/pb-client-log', new Blob([body], {type: 'application/json'}));
    } catch(e){}
  }
  var _log = console.log;
  console.log = function(){
    var m = arguments[0];
    if(typeof m === 'string' && m.indexOf('reloading because') === 0){ report('reload', m); }
    return _log.apply(console, arguments);
  };
  if(document.wasDiscarded){ report('discarded', 'page was discarded in the background'); }
  function now(s){
    try { if(s.io.opts && s.io.opts.query){ s.io.opts.query.next_message_id = window.nextMessageId; } } catch(e){}
    s.disconnect(); s.connect();
  }
  function revive(){
    var s = sock();
    if(!s || busy){ return; }
    if(!s.connected){ now(s); return; }
    busy = true;
    s.timeout(1500).emit('pb_alive', function(err){ busy = false; if(err){ now(s); } });
  }
  document.addEventListener('visibilitychange', function(){
    if(document.hidden){ hiddenAt = Date.now(); }
    else if(hiddenAt && Date.now() - hiddenAt > 1000){ revive(); }
  });
  window.addEventListener('pageshow', function(e){ if(e.persisted){ revive(); } });
  window.addEventListener('online', revive);
})();
</script>"""

# A half-typed chat message survives the page going away. Android may discard
# a backgrounded PWA outright (the next visit is a fresh load — no socket
# trick can prevent that), and a server restart reloads every page. The draft
# lives in this browser only, per address (the findings dock's chat has its
# own), and is dropped when the message is sent (`__pbDraftClear`, chat.py).
#: Column widths of the tables in model answers (`.chat-md`). The cells wrap at
#: word level with a 6rem floor (chat.py), and the auto layout then squeezes a
#: prose column to a strip whose rows are a dozen lines high. A column holding
#: long text gets a wider floor here — about a third of a rem per character of
#: its longest cell, between 12rem and 24rem — so it wraps into a few lines and
#: the table scrolls sideways instead (it does anyway). Columns that are empty in
#: every row collapse. Runs on every table that appears, streaming included.
TABLE_FIT_JS = """<script>
(function(){
  function fit(t){
    var rows=t.rows; if(!rows||!rows.length) return;
    var n=0, i, j; for(i=0;i<rows.length;i++) n=Math.max(n, rows[i].cells.length);
    for(j=0;j<n;j++){
      var longest=0, filled=0, cells=[];
      for(i=0;i<rows.length;i++){
        var c=rows[i].cells[j]; if(!c) continue; cells.push(c);
        var len=(c.textContent||'').trim().length;
        if(len && c.tagName==='TD') filled++;
        longest=Math.max(longest, len);
      }
      var w='';
      if(!longest) w='0';
      else if(longest>40) w=Math.min(24, Math.max(12, Math.round(longest/3)))+'rem';
      for(var k=0;k<cells.length;k++){
        if(w==='0'){ cells[k].style.minWidth='0'; cells[k].style.padding='0'; }
        else if(w){ cells[k].style.minWidth=w; }
      }
    }
    t.setAttribute('data-pb-fit','1');
  }
  function scan(root){
    (root.querySelectorAll ? root : document).querySelectorAll('.chat-md table:not([data-pb-fit])').forEach(fit);
  }
  var queued=false;
  new MutationObserver(function(){
    if(queued) return; queued=true;
    requestAnimationFrame(function(){ queued=false; scan(document); });
  }).observe(document.documentElement,{childList:true,subtree:true});
  document.addEventListener('DOMContentLoaded',function(){ scan(document); });
})();
</script>"""

DRAFT_JS = """<script>
(function(){
  var SEL = '.chat-main-input textarea', MAX_AGE = 12 * 3600 * 1000;
  function key(){ return 'pb-draft:' + location.pathname + location.search; }
  window.__pbDraftClear = function(){ try { localStorage.removeItem(key()); } catch(e){} };
  document.addEventListener('input', function(e){
    var t = e.target;
    if(!t || !t.matches || !t.matches(SEL) || !e.isTrusted){ return; }
    try {
      if(t.value.trim()){ localStorage.setItem(key(), JSON.stringify({t: t.value, at: Date.now()})); }
      else { localStorage.removeItem(key()); }
    } catch(_){}
  }, true);
  var tries = 0;
  (function restore(){
    var ta = document.querySelector(SEL);
    if(!ta || !window.did_handshake){ if(++tries < 80){ setTimeout(restore, 150); } return; }
    var d = null;
    try { d = JSON.parse(localStorage.getItem(key()) || 'null'); } catch(_){}
    if(!d || !d.t || Date.now() - d.at > MAX_AGE || ta.value.trim()){ return; }
    ta.value = d.t;
    ta.dispatchEvent(new Event('input', {bubbles: true}));
  })();
})();
</script>"""

# The browser spellchecks with whatever dictionary it has — English, in practice —
# and underlines every German word the user types. There is no per-field setting
# that survives Quasar re-rendering its inputs, so this runs once per page and
# again for anything added later (dialogs build their fields on open).
_NO_SPELLCHECK_JS = """<script>
(function(){
  var SEL = 'textarea,input[type="text"],input:not([type])';
  function off(el){ if(el && el.spellcheck !== false){ el.spellcheck = false; } }
  function strip(root){
    if(root.matches && root.matches(SEL)){ off(root); }
    if(root.querySelectorAll){ root.querySelectorAll(SEL).forEach(off); }
  }
  function start(){
    strip(document);
    new MutationObserver(function(muts){
      muts.forEach(function(m){
        m.addedNodes.forEach(function(n){ if(n.nodeType === 1){ strip(n); } });
      });
    }).observe(document.body, {childList: true, subtree: true});
  }
  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', start);
  } else { start(); }
})();
</script>"""


# A tapped push notification (static/sw.js) whose window the service worker
# could not navigate itself: it asks the page. Own origin only.
PUSH_OPEN_JS = """<script>
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('message', function(e) {
    var d = e.data || {};
    if (d.type !== 'pb-open' || typeof d.url !== 'string') return;
    try {
      var u = new URL(d.url, location.origin);
      if (u.origin === location.origin && u.href !== location.href) location.assign(u.href);
    } catch (_) {}
  });
}
</script>"""


# A device with notifications on sends its subscription again once per
# session. The server deletes a device the push service called gone (404/410),
# and a subscription Chrome rotated was never reported (sw.js now handles
# `pushsubscriptionchange`) — both ended push silently while email went on.
# Only a subscription the browser still holds is sent: "Turn off for this
# device" unsubscribes the browser too, so it is never brought back.
PUSH_RESYNC_JS = """<script>
(function(){
  try {
    if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) return;
    if (Notification.permission !== 'granted' || sessionStorage.getItem('pbPushResync')) return;
    sessionStorage.setItem('pbPushResync', '1');
  } catch (_) { return; }
  navigator.serviceWorker.ready.then(function(r){ return r.pushManager.getSubscription(); })
    .then(function(sub){
      if (!sub) return;
      return fetch('/api/push/subscribe', {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({subscription: sub.toJSON(), device: ''}),
      });
    }).catch(function(){});
})();
</script>"""


def _push_on() -> bool:
    try:
        from config.proactive import is_enabled, proactive_settings

        return is_enabled() and bool(proactive_settings().push_available)
    except Exception:
        return False


def page_layout() -> None:
    """Call at the top of every page to inject the shared header + drawer."""
    apply_theme()
    ui.add_head_html(
        # No pinch zoom on the app itself — zooming the whole UI stuttered even
        # on fast phones. Pages zoom in their own viewer (page_viewer.py).
        '<meta name="viewport" content="width=device-width, initial-scale=1.0, '
        'maximum-scale=1.0, user-scalable=no">'
        # SVG favicon first; the PNGs are what Chrome on Android actually uses.
        + head_html()
        +
        # Register the service worker so Chrome/Android offers the WebAPK
        # "Install app" flow instead of a plain home-screen shortcut.
        "<script>if('serviceWorker' in navigator){window.addEventListener('load',"
        "function(){navigator.serviceWorker.register('/sw.js').catch(function(){});});}</script>"
        "<style>html,body{background:var(--c-bg);}body{touch-action:pan-x pan-y;}</style>"
        "<script>(function(){var m=document.querySelector('meta[name=\"viewport\"]');"
        "var c='width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no';"
        "if(m){m.content=c;}else{m=document.createElement('meta');m.name='viewport';"
        "m.content=c;document.head.appendChild(m);}})();</script>"
    )
    ui.add_head_html(_MOBILE_HEADER_CSS)
    ui.add_head_html(NAV_FIT_JS)
    ui.add_head_html(_NO_SPELLCHECK_JS)
    ui.add_head_html(_EXTERNAL_LINKS_JS)
    ui.add_head_html(SOCKET_REVIVE_JS)
    ui.add_head_html(DRAFT_JS)
    ui.add_head_html(TABLE_FIT_JS)
    from app_ui.card_preview import CARD_PREVIEW_JS

    ui.add_head_html(CARD_PREVIEW_JS)
    ui.add_head_html(PUSH_OPEN_JS)
    if _push_on() and ng_app.storage.user.get("paperless_user"):
        ui.add_head_html(PUSH_RESYNC_JS)
    ui.add_head_html(PAGE_VIEWER_HTML)
    ui.add_head_html(DOC_FIND_HTML)

    _ = get_translator()

    username: str = ng_app.storage.user.get("paperless_user", "")
    icon = user_icon(username) if username else "person"
    color = "text-gray-300"

    with ui.header().classes(
        "bg-gray-900 border-b border-gray-700 px-4 py-2 items-center gap-4 app-header"
    ):
        ui.html(_LOGO_HTML, sanitize=False)

        ui.space()

        _here = _current_path()
        _paperless_base = paperless_links.public_base()
        from app_ui.modules import module_for_path

        _here_mod = module_for_path(_here)

        # Desktop nav — hidden on mobile via CSS.
        # color=None matters: ui.button defaults to color='primary', which Quasar
        # applies to a flat button's *text and icon*. That made every resting nav
        # glyph carry the accent, so purple meant "nav icon" as well as "active
        # item". Without the prop the glyphs inherit the neutral ramp and only
        # .nav-active carries the accent.
        for nav_icon, label, path in nav_items():
            ui.button(
                _(label),
                icon=nav_icon,
                color=None,
                on_click=lambda p=path: ui.navigate.to(p),
            ).props("flat dark dense").classes(
                "nav-btn desktop-nav-btn"
                + (" nav-active" if _is_active(path, _here) else "")
            )

        # Mobile hamburger — hidden on desktop, shown on mobile
        with ui.element("div").classes("mobile-nav-btn"):
            # Names the module the user is in — on a phone the module buttons
            # are in this menu, and the bare ☰ said nothing about where one was.
            if _here_mod is not None:
                _menu_btn = ui.button(_(_here_mod.label), icon=_here_mod.icon, color=None).props(
                    "flat dark dense no-caps icon-right=expand_more").classes("text-gray-300 nav-switcher")
            else:
                _menu_btn = ui.button(icon="menu", color=None).props("flat dark dense").classes("text-gray-300")
            with ui.menu().props("dark").style(
                "background:var(--c-surface);border:1px solid var(--c-border);border-radius:10px;min-width:180px;"
            ) as _nav_menu:
                for _ni, _nl, _np in nav_items():
                    with ui.element("q-item").props("clickable v-ripple dense").classes(
                        "text-gray-200 rounded-lg nav-menu-item"
                        + (" nav-active" if _is_active(_np, _here) else "")
                    ).style("padding:8px 12px;").on("click", lambda p=_np: ui.navigate.to(p)):
                        with ui.element("q-item-section").props("avatar").style("min-width:28px;padding-right:8px;"):
                            ui.icon(_ni, size="xs")
                        with ui.element("q-item-section"):
                            ui.label(_(_nl)).style(
                                "font-size:0.875rem;font-weight:500;letter-spacing:normal;"
                            )
                if username and _paperless_base:
                    # Paperless-ngx itself, in a new tab — apart from the modules.
                    ui.separator().props("dark").classes("my-1")
                    with ui.element("q-item").props("clickable v-ripple dense").classes(
                        "text-gray-200 rounded-lg nav-menu-item"
                    ).style("padding:8px 12px;").on(
                        "click", lambda: ui.navigate.to(_paperless_base, new_tab=True)
                    ):
                        with ui.element("q-item-section").props("avatar").style("min-width:28px;padding-right:8px;"):
                            ui.html(paperless_leaf_svg(18), sanitize=False)
                        with ui.element("q-item-section"):
                            ui.label("Paperless-ngx").style(
                                "font-size:0.875rem;font-weight:500;letter-spacing:normal;"
                            )
            _menu_btn.on_click(_nav_menu.open)

        # ── Paperless-ngx in a new tab (desktop; the phone has it in the menu) ──
        if username and _paperless_base:
            ui.separator().props("vertical dark").classes("mx-1 h-6 self-center mobile-hidden")
            with ui.button(color=None).props(
                f'flat dark dense round href="{_html.escape(_paperless_base)}" target="_blank" '
                'rel="noopener" aria-label="Paperless-ngx"'
            ).classes("text-gray-300 nav-btn mobile-hidden"):
                ui.html(paperless_leaf_svg(20), sanitize=False)
                ui.tooltip(_("Open Paperless-ngx"))

        # ── Go anywhere (Ctrl/Cmd+K; the button for a phone) ─────────────────
        if username:
            from app_ui import quick_switcher

            quick_switcher.install(username, get_session_token())
            ui.button(icon="search", color=None,
                      on_click=lambda: quick_switcher.open_switcher(username, get_session_token())).props(
                "flat dark dense round").classes("text-gray-300 nav-btn").tooltip(_("Go to … (Ctrl+K)"))

        # ── Voice memo quick capture ─────────────────────────────────────────
        # Reachable from every page on purpose: a memo is not a chat turn, and
        # capture has to work wherever the user happens to be.
        if username:
            from app_ui.memo_dialog import memo_button

            memo_button()

        # ── Help: the module overview, from every page ───────────────────────
        if username:
            from app_ui.help_dialog import open_help

            ui.button(icon="help_outline", color=None, on_click=open_help).props("flat dark dense round").classes(
                "text-gray-300 nav-btn pb-help-btn").tooltip(_("Help"))

        # ── Logged-in user dropdown (Settings + Logout) ──────────────────────
        if username:
            ui.separator().props("vertical dark").classes("mx-2 h-6 self-center")
            _user_btn = (
                ui.button(icon=icon, color=None)
                .props("flat dark dense")
                .classes(f"{color} nav-btn")
                .style("gap:4px;padding:4px 8px;")
            )
            with _user_btn:
                ui.label(username).classes(f"text-sm {color} mobile-hidden").style(
                    "font-weight:500;"
                )
                ui.icon("expand_more", size="xs").classes("text-gray-400")
                # Menu must be nested in the button: QMenu anchors to its parent
                # element, and the previous sibling placement anchored it to the
                # full-width header (flush with the viewport edge).
                with ui.menu().props("dark anchor='bottom right' self='top right'").style(
                    "background:var(--c-surface);border:1px solid var(--c-border);"
                    "border-radius:10px;min-width:180px;"
                ):
                    # Username header (read-only, always visible — useful on mobile where button shows only icon)
                    with ui.element("q-item").props("dense").style("padding:8px 12px 4px;"):
                        with ui.element("q-item-section").props("avatar").style(
                            "min-width:28px;padding-right:8px;"
                        ):
                            ui.icon(icon, size="xs").classes(color)
                        with ui.element("q-item-section"):
                            ui.label(username).classes(f"text-sm font-semibold {color}")
                    ui.separator().props("dark").classes("my-1")
                    # Modules set up now and then, not used daily.
                    _user_items = nav_items("user")
                    for _ni, _nl, _np in _user_items:
                        with ui.element("q-item").props("clickable v-ripple dense").classes(
                            "text-gray-200 rounded-lg nav-menu-item"
                            + (" nav-active" if _is_active(_np, _here) else "")
                        ).style("padding:8px 12px;").on("click", lambda p=_np: ui.navigate.to(p)):
                            with ui.element("q-item-section").props("avatar").style(
                                "min-width:28px;padding-right:8px;"
                            ):
                                ui.icon(_ni, size="xs")
                            with ui.element("q-item-section"):
                                ui.label(_(_nl)).style("font-size:0.875rem;font-weight:500;letter-spacing:normal;")
                    if _user_items:
                        ui.separator().props("dark").classes("my-1")
                    with ui.element("q-item").props("clickable v-ripple dense").classes(
                        "text-gray-200 rounded-lg"
                    ).style("padding:8px 12px;").on("click", lambda: ui.navigate.to("/settings")):
                        with ui.element("q-item-section").props("avatar").style(
                            "min-width:28px;padding-right:8px;"
                        ):
                            ui.icon("settings", size="xs").classes("text-gray-400")
                        with ui.element("q-item-section"):
                            ui.label(_("Settings")).style("font-size:0.875rem;font-weight:500;")
                    # Help lives here when the header is compact (`pb-help-btn` is hidden then).
                    from app_ui.help_dialog import open_help as _open_help

                    with ui.element("q-item").props("clickable v-ripple dense").classes(
                        "text-gray-200 rounded-lg pb-help-item"
                    ).style("padding:8px 12px;").on("click", _open_help):
                        with ui.element("q-item-section").props("avatar").style(
                            "min-width:28px;padding-right:8px;"
                        ):
                            ui.icon("help_outline", size="xs").classes("text-gray-400")
                        with ui.element("q-item-section"):
                            ui.label(_("Help")).style("font-size:0.875rem;font-weight:500;")
                    if is_admin(username):
                        with ui.element("q-item").props("clickable v-ripple dense").classes(
                            "text-gray-200 rounded-lg"
                        ).style("padding:8px 12px;").on("click", lambda: ui.navigate.to("/admin")):
                            with ui.element("q-item-section").props("avatar").style(
                                "min-width:28px;padding-right:8px;"
                            ):
                                ui.icon("admin_panel_settings", size="xs").classes("text-gray-400")
                            with ui.element("q-item-section"):
                                ui.label(_("Admin")).style("font-size:0.875rem;font-weight:500;")
                    with ui.element("q-item").props("clickable v-ripple dense").classes(
                        "text-gray-200 rounded-lg"
                    ).style("padding:8px 12px;").on("click", _logout):
                        with ui.element("q-item-section").props("avatar").style(
                            "min-width:28px;padding-right:8px;"
                        ):
                            ui.icon("logout", size="xs").classes("text-gray-400")
                        with ui.element("q-item-section"):
                            ui.label(_("Sign out")).style("font-size:0.875rem;font-weight:500;")
                    ui.separator().props("dark").classes("my-1")
                    with ui.element("q-item").props("dense").style("padding:2px 12px 6px;"):
                        with ui.element("q-item-section"):
                            ui.label(f"v{__version__}").classes("text-xs text-gray-500")


    _module_extras(_here_mod, username)
    if username:
        from app_ui.signin_requests import watch

        watch(username)


def _module_extras(mod, username: str) -> None:
    """What every module page gets beyond the header: a title that names the
    module (app switcher, tabs, history), the "last used module" for the start
    page, and — for a module the user hid — a way to show it again."""
    if mod is None:
        return
    _ = get_translator()
    ui.page_title(f"{_(mod.label)} · PaperlessBrain")
    if not username:
        return
    from app_ui import modules
    from services.user_prefs import get_pref, set_pref

    try:
        if get_pref("last_module", "") != mod.key:
            set_pref("last_module", mod.key)
    except Exception:  # noqa: BLE001, S110 — a preference must never cost the page
        pass
    if not modules.is_hidden(mod.key):
        return

    def _show_again(_e=None) -> None:
        modules.set_hidden(modules.hidden() - {mod.key})
        ui.navigate.reload()

    # A notice, not a row in the page: some modules (findings) cover the whole
    # screen below the header with a fixed layout that would hide a banner.
    ui.on("pb_show_module", _show_again)
    msg, label = _("This module is hidden in your settings."), _("Show it again")

    def _notice() -> None:
        # Created in the browser: an action's handler must be a function, which
        # ui.notify's options (plain JSON) cannot carry.
        ui.run_javascript(
            "Quasar.Notify.create({message:" + json.dumps(msg) + ",position:'top',timeout:10000,"
            "actions:[{label:" + json.dumps(label) + ",color:'white',noCaps:true,"
            "handler:function(){emitEvent('pb_show_module');}}]})"
        )

    ui.timer(0.3, _notice, once=True)


def _logout() -> None:
    clear_session()
    ui.navigate.to("/login")

---
paths:
  - "app_ui/**"
  - "static/**"
  - "scripts/make_icons.py"
---

# UI visual discipline

Hard invariants for anything rendered to a user. Full rationale and the phased
work that established them: `docs/ui-polish-tasks.md`.

- **Colour encodes state, not identity — with three exceptions, all asked for by the user.** Tag
  chips inherit hue from Paperless because the user assigned it and it enables cross-document
  grouping. Finding topics get the colour the user picks (`app_ui/topic_colors.py`, tokens
  `--topic-1…8`, outline of the card only). The benchmark's models are a chart series
  (`benchmark.marker_svg`, `--bm-s1…8`): colour *and* shape, so identity never rests on colour
  alone, assigned by when a model was first tested so a sort never repaints them; one model's
  settings share its colour and differ in shape. Everything else in the UI (icons, borders, buttons,
  badges) is neutral unless it represents a state the user must react to.
- **Tag row = Paperless data only.** Anything PaperSage generates (action flags, ingestion
  status, confidence) renders outside the tag row with its own treatment.
- **One accent meaning.** Steel (`--c-accent`) = the user's own input, the active selection
  and the primary action. Nothing else. Its lighter forms are tokens too (`--c-accent-text`,
  `-soft`, `-border`); never write a hex. The base is uncoloured: graphite in dark mode, a
  soft paper grey in light mode (the default) — no pure-white surface, which is what glared.
- **No Tailwind/Quasar colour classes for the accent** (`bg-purple-700`, `color="purple"`, …).
  Quasar's colour classes are `!important` inside a CSS layer, and nothing outside the layer
  can override them — a palette change would leave them behind. Use `bg-primary` /
  `color="primary"` (follows `--q-primary`, set per theme) or `pb-accent-text`.
- **The theme is per device, not per user** — the `pb_theme` cookie (`theme.current_theme()`),
  read server-side because `ui.dark_mode` and the editor theme are set while rendering. The
  per-user `theme` pref is only the fallback for a device without the cookie.
- **Marked passages on a page are a yellow highlighter** (`--c-hl`), not the accent: it reads
  on white paper in both themes.
- **The mark and word mark live in `app_ui/brand.py`.** Inline SVG, so the header can never
  show a broken image. "PaperlessBrain" is one word, split by weight and colour — two spans in
  a flex row put the row's gap between them. Icon files are rendered from the same path by
  `scripts/make_icons.py` and carry `ICON_VERSION` in their names: installed PWAs cache an
  icon by URL, so a new look needs a new URL (and a `CACHE_NAME` bump in `sw.js`).
- **Icons inherit text colour.** No coloured icons anywhere. Active state is the only
  differentiator in navigation.
- **Sentence case everywhere.** No ALL CAPS labels, no emoji in UI chrome.
- **Nothing may scroll the page sideways on a phone.** Wide content — markdown tables,
  code blocks, model lists — scrolls inside its own container. Monospace strings (paths,
  URLs, model ids) have no spaces, so a browser treats each as one unbreakable word: give
  them `break-all` / `overflow-wrap: anywhere`.

  Two NiceGUI-specific traps make truncation silently do nothing:

  - **`ui.column()` sets `align-items: flex-start`**, so a child label is sized to its own
    content. `text-overflow: ellipsis` has nothing to truncate against and the label walks
    out of its card. **Add `w-full` to any label inside a `ui.column()` that must
    ellipsise** — `min-w-0` on the ancestors is not enough on its own.
  - **A flex item's automatic `min-width: auto` beats `max-width`.** A `max-width: 85%`
    bubble still grows past the screen around a `max-content` table until the item also
    gets `min-width: 0`. Both the chat bubbles and `.chat-md` carry it.
  - **Model tables size their prose columns** (`layout.TABLE_FIT_JS`, every page): a column
  whose longest cell is long text gets a floor of about a third of a rem per character
  (12–24 rem), so it wraps into a few lines and the table scrolls sideways inside its bubble —
  squeezed to the bubble's width, rows grew a dozen lines high. Empty columns collapse.
- **Every `ui.scroll_area()` holding variable-width content needs
    `.q-scrollarea__content { max-width: 100% }`.** Quasar positions that box absolutely
    with `min-width: 100%`, so it shrink-to-fits to max-content: one wide table and the
    whole list grows and scrolls sideways, taking every percentage width inside it along.
    `.chat-results-scroll` and `.chat-messages-scroll` both carry the cap. A page that
    scrolls sideways *inside* a scroll area looks fine at the viewport edge — absence of
    overflow past the screen is not evidence the layout is contained.

  Verify layout claims by measuring, not by reading CSS: serve the page with auth stubbed
  and drive it with Playwright at a 390px viewport (both traps above passed review and a
  hand-built replica, and were caught only by measuring the real page).

- **The app does not pinch-zoom; pages do.** The viewport is fixed (`user-scalable=no`,
  `body { touch-action: pan-x pan-y }`) because zooming the whole UI stuttered even on an S24
  Ultra. Anything a user must read up close opens in `app_ui/page_viewer.py`
  (`window.__pbViewer`), which zooms only its pages: a CSS transform while the fingers move,
  committed as a width on release so native scrolling pans.

Practical consequences:

- Tag chips go through `app_ui/tag_style.py` (`render_tag_chips` / `tag_chip`), never a raw
  `ui.badge(tag, color=...)`. The helper preserves hue and clamps saturation and lightness so
  no tag can outshout another, caps cards at 4 chips plus a muted `+N`, and sorts
  alphabetically so the visible four are stable across renders.
- Theme tokens live in `app_ui/theme.py`: `--c-text` / `--c-text-2` / `--c-text-muted` for the
  neutral ramp, `--c-accent` for the one accent meaning, `--c-warn` / `--c-warn-bg` for
  "you must react to this". Reach for a token, not a hex.
- Card action icons use the `card-action-btn` class (muted at rest → `--c-text-2` on card
  hover → `--c-text` on icon hover), and `is-pinned` for the active-selection accent.

---
paths:
  - "services/citations.py"
  - "services/fact_check.py"
  - "services/web_citations.py"
  - "services/web_images.py"
  - "services/personal_refs.py"
  - "app_ui/pages/chat.py"
  - "app_ui/page_viewer.py"
  - "app_ui/pages/findings.py"
---

# Citations and fact checks

### Citations in chat answers

`services/citations.py`, rendering in `app_ui/pages/chat.py` (`_inject_doc_links`, "Source" tab).

- **The model names the page, never the passage.** Tool results print a reference next to
  document content (`[^241-p3]`, `[^241]`, `services.citations.cite_ref`); the model copies it.
  Asking it to quote would be one more thing to get wrong.
- **The passage is found in code**, from the claim (the sentence before the marker, read from the
  rendered bubble in the browser) and the search's own matched chunks: `best_passage` picks the
  1–3 segments covering most of the claim's words, numbers counting triple. No overlap → no
  highlight. A wrong highlight is a confident false statement; a missing one is not.
- **Boxes come from the PDF's own text layer** (`pdf_words` / `align_words`), the same cached file
  the page render uses, behind the same access check (`doc_image_service.fetch_source`). OCR text
  and vision text differ, so the match is a best window, not a search — and a scan without a
  text layer just shows the page. A rotated page (/Rotate) is shown turned: its words
  are turned the same way (`citations._turn`), and pdfium's page size already includes
  the rotation — turning it again made a landscape page portrait and put every mark
  beside its target. A marked picture is framed (`.pb-src-hl.is-pic`), not washed
  over. A filled-in form stores its values at the end of the text
  stream, far from their labels; for a short passage no window holds both, so `_anchor_boxes`
  marks the passage's tokens that occur exactly once on the page (a number, or two long words).
- **Every citation has its own number, 1 … n in reading order** (`number_citations`, since
  2026-11-25). One number per page put the same "1" behind five sentences, and a reader
  could not tell which one a tap showed. The source box groups by page instead
  (`group_sources`: one chip "1, 4, 7 · p. 3"). A tap marks the tapped sentence's passage
  and, fainter, the passages of every other sentence citing the same page
  (`locate(other_claims=…)`, gathered by `data-cite`, `.pb-src-hl.is-other`), so the page
  shows everything taken from it.
  A citation without a page (`[^361]`) gets its one page from all sentences citing the
  document together (`document_page`); picked per tapped sentence, they went to pages 2, 1, 5 and 5.
- **Titles in the source box come from Paperless as the user** (`_resolve_cite_titles`), never
  from the sidecar: a made-up `[^id]` must not reveal the title of a document they cannot see.
- **A picture is a passage too.** On an X-ray page the text is a header and "Seite 5 von 5";
  what the answer says comes from the picture's description, so when a description covers the
  claim better than any text window, the picture's `bbox` is marked (`best_pictures`) — all
  pictures close to the best, since "four radiographs" is four. Page numbers ("Seite 5 von 5",
  a claim headed "Seite 5:") are dropped before scoring: the 5 alone, counting triple, marked
  the footer.
- **A tool prints the page next to a fact wherever code can find it.** `get_document_details`
  tags each summary sentence, action and cross-reference with `page_for` (one page clearly
  best, else the bare `[^id]`). The model copies what it is shown; given only `[^361]` it cites
  the whole document, and that number opens no particular place.
- **Weak evidence is no evidence.** Only a distinctive number (an amount, an id) counts triple;
  a year or a one/two-digit number counts once, and a code like "4F60" is one token — the lone
  "4" of a barcode matched "um 4 %", "2018" in a footer outscored the tax-id line. A passage
  must cover half the claim's weight (at most `MIN_SUPPORT`). Ids match grouped or not, an
  amount's euros match a form's separate euro field.
- **A table amount marks its row.** A table's text layer holds the label column first, the
  values after; when an amount of the passage is not in the aligned window, the line through
  that amount is marked (`_row_boxes`), not a sentence below repeating the label.
- **A marker on the wrong page is re-pointed before the answer is stored**
  (`repair_pages`): no support on the cited page, clear support on another page of the same
  document → the marker names that page and gets its own number. A supported marker is never
  touched; `claim_before` applies the browser's claim rule.
- **Hard facts get a green check when code finds them in a cited source**
  (`services/fact_check.py`, 2026-11-28 — no model). Amounts, full dates and ids
  (IBAN, invoice/file numbers) in an answer are looked up on the pages of the documents it
  cites — the sentence's own citation first, then its line (a table row), then every cited
  document; a document named by number (`#251`, `[#251](#251)`) counts as cited, since a table
  lists one invoice per row that way, without a marker — forgiving spaces, separators, case, OCR's O/0 and l/1, number formats (compared
  by value; "1.240" by both readings) and date formats; never a piece of a longer number or
  id. Checked at render time against sidecar text, and **only documents a tool returned to
  this user in this conversation** (`turn_meta` `docs` + `read`, `dossier_merge.returned_ids`):
  a mark must reveal nothing about a document they cannot open. The mark sits behind the
  fact's unit ("4.693 mm✓", `fact_check.mark_at`); a touch screen shows its tooltip for a
  moment on the tap (`.pb-fact-tip`). A tap opens the page with the fact boxed on the PDF's
  text layer (`citations.locate_fact`, same access check) — the text layer is another reading
  than the one checked, so `word_spans` looks in widening circles (strict; something glued on;
  one character off in a long id; the parts apart, as in two table cells). No mark is not an
  accusation; nothing marks a fact as unverified. A fact inside a formula (`$…$`, `$$…$$`)
  gets no mark (`fact_check._MATH_RE`): the mark's HTML landed in the LaTeX and the
  formula showed as raw `<span …>`.
- **Pictures from web pages** (`services/web_images.py`, tool `web_page_images`, group `web`):
  code lists a page's pictures (crawl4ai's rendered HTML when installed, else plain HTML;
  og:image, `<img>`/srcset/lazy `data-src`, figcaption; no icons, pixels, SVG). The model shows
  one as `![…](url)` with a listed URL; before the answer is stored `link_images` points it at
  `/api/web-image` (signed for the user, server-side fetch, public addresses only — every
  redirect checked again —, image types only, `MAX_BYTES`), and any other external picture
  becomes its description: a made-up URL is never loaded. Forbidden for Werkbank agents.
- **A web source is a link, resolved from the tool log** (`services/web_citations.py`). A
  model verifying on the web writes `[^Cleveland Clinic]`; before the answer is stored, each
  such marker becomes `([Cleveland Clinic](url))` — matched by site or title against pages a
  web tool *returned this turn* (a failed fetch is none). A model-made URL is never linked; an
  unmatched name stays plain `(name)`, also the render fallback for older answers. Links in
  an answer open in a new tab.
- **Markers become placeholders before `#id` linking**, or `[^#241-p3]` turns into a document
  link mid-marker.
- **A footnote the model defines with a web address is a web source**
  (`web_citations._web_footnotes`): `[^1]` with `[^1]: [Title](url)` was read as
  document #1. Its markers become inline links, the definitions go; at store
  time only a page a tool returned keeps its link. `[Title](#356)` is a
  document link (`chat._MD_DOC_LINK_RE`), not an anchor in the chat page.
- **The model cites web pages with `[^Site name]` after each sentence** (prompt
  block `web` in `config/chat_prompts.py`) — it used to be told to write
  Markdown links, so it wrote a "Quellen" list and no numbers. A trailing
  source list it writes anyway goes into the source box, numbered
  (`web_citations.split_source_list`, render time).
- **A web source is a reference number like a document's** (`chat._WEB_CITE_RUN_RE`,
  at render — older answers too): the stored `([Name](url))` becomes a number
  after the documents' numbers that opens the page in a new tab, and the
  source box lists name and site as links. A screenshot of the page with the
  passage marked was built and reverted (2026-11-07): consent walls
  (Sourcepoint, contentpass, …) covered nearly every news page, and
  clicking "accept" for the user is not ours to do.
- **Source pages are pictures with a text layer** (`/api/doc-words`, same access
  check; `page_viewer` lays the PDF's words over the picture as transparent
  HTML spans, each stretched to the next word), so text can be selected and
  copied. Not SVG text: Chrome painted selected SVG text white over the page. A click
  that ends a selection does not open the viewer. A scan without a text layer
  has none.
- **Pages load only near the screen** (`page_viewer`: `data-pb-src` + one
  IntersectionObserver, for pictures and text layers alike). The Source pane shows a small
  render (`?s=1`, `SMALL_LONG_SIDE`); the viewer swaps in the full one per page as it comes
  into view. A 60-page contract used to request every page and every text layer at once,
  and the viewer then forced all pages to load — it never finished. Paperless' "yes" to the
  access check is kept `ACCESS_TTL_S` (60 s) per token and document; a "no" never is.
- **Emails and calendar entries are sources too** (`services/personal_refs.py`, 2026-12-01).
  `search_emails` / `search_calendar` print a stable reference per item — `[^mail-xxxxxx]` from
  its Message-ID, `[^cal-xxxxxx]` from its iCal UID + start — and the model copies it like a
  document's. Numbered after the documents (each citation its own number), web pages after
  them; a Source row per item. **Only an item a tool returned may be cited** (`resolve` at store
  time: this turn's trace or the conversation's earlier records; anything else is removed).
  The turn keeps **where to find it again** (folder + Message-ID, UID + start) and its heading —
  **never its text**: a tap fetches it live with the user's own credentials
  (`imap_service.fetch_email`, `caldav_service.fetch_event`) and shows it as plain text, never
  its HTML (no remote images, no scripts), the passage marked by `best_passage`. Hard facts are
  checked at store time against the text the tool showed (`verify_facts`, memory only) and
  stored as positions (`personal_facts`). `web_citations` must leave these markers alone.
- **A finding's evidence carries reference numbers** (`findings.cite_evidence`,
  page by `page_for` at render time — no rescan): a tap opens the dock chat's
  own source viewer over the chat (`chat-src-overlay`, "Back to the chat"),
  which is also where the dock's own reference numbers open.

# Hybrid ingestion: Docling first, vision where needed

Status: **plan, under discussion** (started 2026-12-18; number check and hand check done). Test bench outside the
repo: a local test bench (`router.py`, `scan_quality.py`, reports in
`out/` and `out_bad/`).

## Why

The vision pass reads every page with a large vision model: 10–20 s per page. A pile of
10 000 scientific articles (~150 000 pages) would take weeks. Most pages do not need it:
born-digital PDFs carry their text, and a clean scan is read well by OCR. Vision stays
for what only it can do — bad scans, handwriting, charts, photos.

## Decisions so far

- **The PDF stays in Paperless.** Citations, fact-check marks, field-rule areas and the
  page viewer all work on the PDF's own text layer; a Markdown file in Paperless would
  lose pages and positions. Paperless only stores originals; its own OCR can be switched
  off for bulk imports (`PAPERLESS_OCR_MODE=skip`).
- **The sidecar is the contract.** The new path writes the same sidecar (`pages[i]`
  with `page_text`, tables, `images`), so rechunk, cross-ref index, glossary, fact check
  and citations stay as they are.
- **Routing is per page, not per document.** A mixed PDF works without sorting.
- **Docling is core, not an optional extra.** It becomes the main reading path; vision
  is the fallback. (torch is a dependency already.)
- **One text-only model call per document, thinking on**: summary, picture context and
  the model's cross-references, from the whole document's text (the per-page summaries
  and cross-refs of the vision pass are gone on the hybrid path). Numbers and values it
  names are checked against the text in code, as today.
- **What the per-document call returns** on the hybrid path: the summary, a short
  summary per page (chunk header fallback, `page_for`, the picture close look's masked
  summary read them), actions/deadlines, cross-references, picture context. A long
  document is read in parts (map) and condensed (reduce), within the model's window.
- **Thinking off only for narrow reading tasks** (the number check). The full page
  vision pass keeps thinking on: it does OCR, tables, boxes, descriptions and cross-refs
  in one answer, and on the hybrid path it only runs on the hard pages.

## Profiles

The admin's ingestion profiles (`services/ingest_profiles.py`) get a reading mode.
Two shipped, read-only profiles replace "Default" and "Thorough":

- **Hybrid** — the pipeline described here; close look at charts and large photos on.
- **Vision only** — today's pipeline, every page through the vision pass.

The admin copies one and fine-tunes it (e.g. Hybrid without the close look at photos,
other thresholds). Migration: an install whose active profile was "Default" gets
"Vision only" (nothing changes until the admin switches); "Thorough" becomes an admin
copy of "Vision only" with both close looks on, so its behaviour stays. Admin-made
profiles keep their switches and read "Vision only" until edited.

New profile fields (Hybrid): scan-score and OCR thresholds for "full vision", the
number-check change rate (25 % of >= 8 rows), figure routing by class, the close looks.

## The router

```
page
 ├─ pre-check (pypdfium2, ms): digital | scan | empty
 ├─ digital → Docling on the text layer
 │     ├─ parse/layout score low, or Docling kept too little of the layer → vision
 │     └─ layer lines Docling dropped (text inside a "picture" region) → put back from the layer
 ├─ scan → Docling with full-page OCR (RapidOCR)
 │     ├─ scan score below X, or OCR confidence low → vision
 │     └─ else accept the OCR text
 └─ figures (both routes), by Docling's picture class
       chart / diagram / drawing / photo / stamp / large → vision on the crop (profile switch)
       logo / icon / signature / QR / small          → caption only, no model
```

- **Export with page header and footer** (`ContentLayer.FURNITURE`): Docling leaves them
  out by default, and that is where IBAN, register and tax numbers are.
- Thresholds are settings of the ingestion profile, not constants.
- Each page records its route (`extractor: docling | docling_ocr | vision` + version):
  the outdated check must only touch pages of the route that changed (a
  `PROMPT_VERSION` step concerns vision pages only).

## Scan score

Measured from the page image, no model (`scan_quality.py`): resolution (dpi of the
scan), sharpness (Laplacian near ink), contrast (ink vs paper), lighting (unevenness of
the paper — phone shadows), straightness (skew), OCR confidence. Each part 0–1, the page
0–100 with its weak parts named; a document's score is its worst page.

- Stored per page in the sidecar.
- **Shown in the document dialog** (score + weak parts per page), and a browser facet
  "Scan quality" / "rescan recommended".
- **Live as a routing rule**: scan pages below the threshold go to vision.
- Calibration so far: good scans 69–100, the really bad pages 17–39.

**OCR digit errors on scans that score well** (Finanzamt 82: `12345/67890` read as
`12345767890`; a clinic form: blood pressure `160/85` as `160185`; a handwritten form: meter
numbers). Measured 2026-12-18 on the 22 OCR pages of the bad set, numbers against the
vision sidecars:

| RapidOCR | numbers found | s/page (GPU host) |
|---|---|---|
| small, scale 3 (default) | 0.821 | 0.85 |
| medium, scale 3 | 0.842 | 2.84 |
| small, scale 4 | 0.824 | 0.90 |
| medium, scale 4 | 0.836 | 2.23 |

A bigger model or a higher resolution does not fix it: medium reads the Finanzamt slash
right and gets another number wrong. The errors are systematic — a slash read as `1` or
`7`, handwriting — and OCR confidence stays high on them (0.96–0.97). Neither the
score nor the confidence can tell such a page from a good one.

**Number check instead of a strict rule** (decided 2026-12-18, test bench `numcheck.py`):
on a scan page read by OCR, every Docling item holding a number (>= 3 digits, or
digit/digit) is cut from a 300 dpi render, labelled `[n]` and stacked into one strip
image; one vision call (thinking off) transcribes each row; code takes only the
digit-bearing tokens from it (`merge`: words stay as OCR read them — the model
"corrects" words and picks up neighbouring lines). A group is replaced only when its text
is close to the OCR text (ratio >= 0.6).

Measured on the 30 OCR pages of both sets (Qwen3.8 27B on Basalt):

| | s/page |
|---|---|
| Full page vision, as PB runs it today (thinking on) | 11.2 |
| Full page vision, thinking off | 5.0 |
| Docling OCR (CPU) + number check | 3.8 (Docling 2.2 + vision 1.6) |

- Fixes the printed errors: Finanzamt `12345/67890` (both pages), `A1lee` → `Allee`,
  `12.345 678_901` → `12 345 678 901`, clinic form `260180` → `210/80`.
- **Does not settle handwriting**: a handwritten slash drawn as a stroke ("160 | 85") is
  read either way, row by row; the full page reads it from context. Such pages show
  themselves: the check changes a large share of their rows (0.27–0.53 on three handwritten forms; printed pages <= 0.17). **Rule: >= 8 number items and >= 25 % of
  them changed → the page goes to full vision.**
- **Unreadable is unreadable**: Amazon's order number is a blur (sharpness part of the
  scan score low); OCR, check and full vision each read something else. Low sharpness →
  full vision and "rescan recommended".
- Full vision is no ground truth: thinking on vs off agree on only 81 % of the numbers
  of the same pages.

**Hand check (2026-12-18, `handcheck/`)**: 38 numbers from 9 scanned documents, 30 of
them every case where the methods disagreed, 8 controls; the right value set by hand.
Two snippets held more than the number compared and were left out (36 scored):

| | all | printed (13) | handwritten (23) |
|---|---|---|---|
| OCR | 14 | 9 | 5 |
| OCR + number check | 26 | 12 | 14 |
| Full page vision (thinking on) | 27 | 8 | 19 |
| **Hybrid** (check; full vision where the 25 % rule fires) | **31** | **12** | **19** |

- On print the number check beats the full page read: the page pass misread four
  numbers the check had right (`13:00`, `06/25`, a 14-digit id, `12/345/00678`).
- On handwriting the full page reads better (context) — and every handwritten item sat
  on a page the 25 % rule sends to full vision.
- Three numbers no method read right (`-4/-10`, handwritten `138 kWh`, axis labels).
- Caveat: the rule's threshold was found on these same pages; check it on new scans.

## Where Docling runs

- **Remote** (Admin > Document reading; was `DOCLING_URL`): a docling-serve endpoint (HTTP, returns the document as
  JSON with per-page confidence; options `force_ocr`, `page_range`, `ocr_engine`,
  `do_picture_classification` — checked in docling-serve 1.43).
- **docling-serve on the GPU host**, as a systemd unit like Ollama and
  Basalt, behind **the wake-on-request proxy LXC** (`wol-llm-proxy`) on a port of its
  own: wake on request, idle shutdown, `X-Idle-Profile` / `X-No-Wake` as for Ollama.
- **On this server**: Docling runs in the app on the server's CPU.
- **Off**: every page goes to the vision model.
- Pre-check and scan score always run in the app (one render + OpenCV, cheap).

**Docling runs on the GPU host's CPU** (Ryzen 9 9950X3D, 32 threads): ~1.9 s/page,
twice the server's speed, and no fight over the card. On the GPU it is 0.68 s/page but
holds ~3 GB VRAM (torch cache) — and Basalt and Ollama take turns on the whole card, so
a third GPU user would need the proxy's `exclusive_with` too. GPU stays an option for a
bulk import later (docling-serve setting, no PB change).

## Measurements (test bench)

| | s/page | Notes |
|---|---|---|
| Vision pass (today) | 10–20 | |
| Docling, GPU host, GPU | 0.68 | 29 pages, 10 documents |
| Docling, GPU host, CPU (9950X3D, 32 threads) | ~1.9 | same set |
| Docling, server LXC (8 threads Ryzen 7 6800H) | ~4.0 | same set; huge table 19 s |

Quality against the vision sidecars (good set): digital pages 0.93–1.0 of the words, 1.0
of the numbers once footers are exported; scans 0.88–0.98.

## Steps

0. ~~Hand-check set~~ (done, see above).

1. ~~OCR tuning~~ (done: keep RapidOCR small; number check, see above).
2. ~~GPU vs CPU on the GPU host~~ (done: CPU).
3. ~~docling-serve as a unit on the GPU host; a port for it in `wol-llm-proxy`~~ (built:
   `gpu-host/docling/install-docling.sh`, upstream `listen_port` + `quiet_paths`; **not yet
   installed or deployed**).
4. ~~Router + scan score, Docling client, sidecar fields, route-aware outdated check~~ (built).
5. ~~Document dialog: scan score; browser facet~~ (built).
6. ~~Profiles "Hybrid" / "Vision only", migration, thresholds in the admin area~~ (built).
7. ~~Ingestion control on the dashboard and the ingest dialog; re-ingest leaves Settings~~
   (built; admins may always update outdated documents, others by grant).
8. ~~Document card preview on hover~~ (built).
9. Rerun `eval/harness` — retrieval must not get worse.

## Ingestion control (dashboard)

(2026-12-29: no card of its own any more — the queue, the inbox, the overview and the run are lines
and buttons in the documents card, `ingest_control.ingestion_section`; the buttons stay when empty.)

Today the sync is a small unlabelled refresh icon in the dashboard's status card, and
re-ingest lives in Settings > Documents. Both move into one place:

- **An "Ingestion" card on the dashboard** with labelled controls: "Ingest new
  documents (n)", "Update outdated documents (m)", Stop, the log; while running the
  current document, progress, the remaining time and the active profile.
- **Both buttons open the ingest dialog** before anything runs:
  - **Tab "New"**: every document not ingested yet, with its thumbnail (Paperless'
    thumbnail, through the user's access check), title, date, pages. Checkboxes, all
    ticked by default.
  - **Tab "Outdated"**: ingested documents whose sidecar is older than the current
    version, with the version and profile they were read with; sortable (date, version,
    pages, title). None ticked by default.
  - **A profile per document**: the active profile preset; changeable for the selection
    or a single row (e.g. a profile without the close look at photos).
  - **Estimated time** for what is ticked, learned from earlier runs (below).
- **The re-ingest section leaves Settings**; the dialog is the one way. The admin's grant
  stays: without it a user sees only the "New" tab.
- **Access — a run ingests only what its user can see** (decided 2026-12-18): the dialog
  lists documents the user can open (catalogue as the user, `readable_ids`), never the
  superuser's view, and the run ingests exactly the ticked ones. A document nobody who
  can see it has ingested stays new until one of them does (each user's card counts their
  own). The reading itself still uses the superuser token, as the sync does today; one job
  at a time (`sync_state`). The no-ingest tag still applies.
- **Removing deleted documents stays global**: what Paperless no longer has leaves the
  index on any run (it reveals nothing).
- **Unticked new documents** stay out until a later run picks them (no "never ingest"
  flag in this round).

**Time estimate.** Every ingest appends a line to `data/ingest_stats.jsonl`: pages,
pages per route (Docling / OCR + check / full vision / crops), profile, model, seconds.
The estimate for a selection is pages × the profile's median seconds per page of the
last runs (per route mix where the pre-check is known, else the profile's overall
median), plus a per-document constant; with fewer than ~10 documents of history it says
"about" and uses the measured defaults (Hybrid ~4 s/page, Vision only ~11 s/page).

## Document card preview

Hover over a document card in the browser (pointer devices only): a small preview of
the PDF that scrolls through its pages, as in Paperless-ngx. Pages come from the small
page render (`?s=1`, the Source pane's), loaded lazily as they scroll into view, behind
the same access check as every page image. No preview on touch screens (a tap opens the
document as today).

## Open questions

- Today's page pass with thinking off: **no** — it does too much in one answer
  (decided 2026-12-18); only narrow reading tasks run without thinking.
- Writing the scan score to a Paperless custom field (optional switch) or only in PB.
- Bulk imports: keep them out of proactive triage (tag).
- ~~Documents the current user cannot see~~: not ingested by their run (decided).

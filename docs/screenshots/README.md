# Screenshots

These images are embedded in the top-level `README.md`. To refresh one, give the new
file a **new name** and update the README: browsers (and GitHub's image proxy)
cache an image by URL, so a replaced file under the same name keeps showing the
old picture to anyone who saw it before.

## What is shown

| File | Page | Must show |
|------|------|-----------|
| `chat-030.png` | Chat + Source tab | The hero image: a cited answer with checked numbers (green ticks) and the source page open beside it, passage marked. |
| `reading-run-030.png` | Dashboard > Reading run | Several documents with their Docling / model / embedding phases. |
| `chart-answer-030.png` | Chat | A value read off a chart, with the chart in the answer. |
| `inbox-030.png` | Document inbox | Suggestions with their origin (Paperless, archive, AI). |
| `findings-030.png` | Findings | A dossier with state and open questions, chat docked beside it. |
| `vault-030.png` | Note vault | The folder tree with memories and memos, a note with table, tasks and link. |
| `dashboard-030.png` | Dashboard | Documents card with inbox and reading queue, system status, deadlines. |
| `browser-030.png` | Browser | The filter panel with live counts and document cards. |
| `mobile-030.png` | Phone (PWA) | Three phone shots side by side — chat, dashboard, inbox. Built from three single captures, see below. |

## How to shoot

- **Size:** capture at any HiDPI size, then scale to 2000 px wide — the README
  shows them at 820 px, so that is still sharp at 2×:
  `magick f.png -resize '2000x>' -strip f.png`
- **Theme:** light (the default), for all of them.
- **Language:** English UI (Settings → Language).
- **Content:** these ship in a public repo. The 0.30 set shows an invented archive
  in a separate Paperless-ngx (documents generated for it, nothing blurred) — the
  best way to do it. If you use a real archive, blur names, addresses, account and
  policy numbers — of other people especially — and check that the chat text
  does not name what the document view blurs.

## The phone strip

Three 1080 px phone captures, status bar cropped, rounded corners, transparent
gaps (works on GitHub's light and dark background):

```bash
magick -size 600x1244 xc:black -fill white -draw "roundrectangle 0,0,599,1243,36,36" mask.png
for i in 1 2 3; do
  magick shot$i.jpg -strip -crop 1080x2240+0+100 +repage -resize 600x1244! \
    mask.png -alpha off -compose CopyOpacity -composite p$i.png
done
magick p1.png p2.png p3.png -background none -splice 40x0 +append -chop 40x0 mobile.png
```

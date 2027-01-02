---
paths:
  - "proactive/**"
  - "services/background_access.py"
---

# Proactive system

## Proactive system

Reference: `docs/proactive-architecture.md`, tasks: `docs/proactive-tasks.md`, diagnostics: `docs/proactive-diagnostics.md`.

### Invariants
- Switched off (Admin > Proactive; `PROACTIVE_ENABLED` only seeds it) means nothing proactive runs or is registered: worker waits (exits without an admin), no UI, no tools, no DB file, no embedding of findings. Every new proactive code path checks `proactive_settings()` when it runs, never `os.environ` or a copy kept over time.
- The proactive system is **read-only on Paperless-ngx**. It never writes documents, tags or custom fields.
- Every user-specific job runs with **that user's Paperless token**. Access is checked against Paperless (`GET /api/documents/{id}/`) before any user-specific analysis. Never use the ingestion superuser token for user-facing work.
- One finding belongs to one user. Notifications go only to channel addresses linked by that user.
- The app never delivers a proactive message itself; it enqueues a job and the worker sends it. (Telegram was a channel until 2026-10-27 and was removed in favour of push.)
- **Web Push (`proactive/notify/webpush.py`) has no buttons** — iOS shows none; a tap opens the link, and the reactions live on the finding page. Devices are registered from the user's own session (`proactive/push_routes.py`, same-origin only), endpoints only on the browser vendors' push hosts. "Sync finished" / "Werkbank run done" go to push only, each behind its own switch, never to email.
- Findings/dossiers/`_interests.md` in the user's vault are the source of truth for status. `proactive.db` is disposable except channel links and push subscriptions; notification dedupe derives from finding frontmatter.
- The findings folder (`proactive/paths.py`) is never written to by `vault/sync._embed_file`, and only `proactive/retrieval.index_meta` decides what of it is indexed: surfaced/interested/researched/done findings and dossiers, with `source_type` and `trust: low`; held, snoozed, dismissed, new and `_interests.md` never; nothing while the switch is off. Retrieval marks such hits as not evidence, and `FINDINGS_RULE` tells the model to cite the documents.
- **The worker never imports `services.clients`** (embedding model + Chroma). Work that needs Chroma or the chat tools (similar documents, deep dives, dossiers) goes through the app's signed internal API (`proactive/internal_api.py`, HMAC from `STORAGE_SECRET`); a request names the user, the app takes the token from their grant.
- Proactive Werkbank runs set `werkbank.v2.tools.web_query_guard`, so the guard screens every agent's `web_search`; interactive runs leave it unset.
- Every finding write goes through `proactive/findings.update` (→ `vault.notes.save_note`: cross-process lock, hash check, per-key merge, re-read and re-decide once). Reactions from any channel go through `proactive/reactions.react`; the state machine is `proactive/states.py`.
- Code computes priority, interest weights, trust levels, caps and the disclaimer. The LLM proposes topic, urgency and content only.
- Every recommendation needs a verbatim document quote and a web URL fetched in the same run; otherwise the recommendation is dropped by the validator.
- Every proactive web query passes the code-level query guard. Prompt instructions are not a substitute.
- Default notification content is title + urgency + link. Full text only with per-channel user opt-in.
- The worker never wakes or shuts down the inference host itself. A proxy in front of a sleeping host does; the worker only marks its requests (`X-Idle-Profile: background`, outside windows `X-No-Wake: 1`).
- No admin role. Operator settings live in `.env`; channels, model, offsets, quiet hours, findings language and opt-in are per-user settings.
- **No weekly message limit** (removed 2026-10-27): every finding over the push threshold is sent; a busy week while the archive is swept is accepted. What stays held: low priority and muted topics (critical ones are never held).
- **Push and email are send-only.** A message is a title, the urgency and one link to the finding; answers happen on the finding page. Nothing reads a mailbox: the IMAP reply poller moved every unread mail of a personal inbox into its "processed" folder, and was removed (2026-10-27).
- Model resolution order: `PROACTIVE_MODEL_FIXED` → user choice (must be in `PROACTIVE_MODEL_ALLOWLIST` if set) → `PROACTIVE_MODEL_DEFAULT` → chat model. Resolved in one function only. LLM jobs are grouped by model within a window.
- No proactive LLM job runs on a cloud backend unless `PROACTIVE_CLOUD_ALLOWED=true`, and then within the per-user daily cap.
- Proactive LLM work outside new-doc triage happens only inside configured sweep windows and within the doc budget — or when the user asks for it ("Analyse now", `sweep.start_now`, one document per job on the same cursor).
- **A chatting user gets the GPU first.** The worker starts no LLM job while the app made an inference request within `gpu_yield.APP_YIELD_S` (`app_busy`); a running job finishes first. A deep dive runs in the app, so it yields on its own: `werkbank.llm_lane.yield_to_chat` makes every local-lane call of that run wait while `chat_busy()` (a chat request within `APP_YIELD_S`, process-local).
- **A deep dive does not hold a request open for the length of a run.** `deep_dive` starts the Werkbank run in the app (listed at once, status "running"), writes `research_run` into the finding, and `deep_dive_poll` (not gated: the run keeps `app_busy` true) asks for the result. A deleted run leaves the finding interested and unresearched; a run nothing works on (app restart) waits for the user to resume it in the Werkbank. Every "Interesting" clears `research_run`/`research_note` — a new interest is a new research (reusing a deleted run's id polled nothing forever); the finding page offers "Research again" when nothing runs or is queued. Links to a deleted run or note render as deleted.
- **The user sees an inbox: open, relevant, done, dismissed** (`states.DISPLAY` / `display_status`). The stored statuses stay — new / surfaced / held / snoozed are the notification bookkeeping behind "open", relevant / interested / researched sit behind "relevant" — but no UI lists them as statuses; the notification and the research are hints on the card (`findings_view.notice` / `research`). "Relevant" takes a finding out of the inbox and counts as interest for its topic; a deadline reminder puts it back (`remind` → surfaced). "Later" is no longer offered (the reaction stays for old message links).
- **A finding body is a timeline, newest first** (`findings.split_timeline` / `join_timeline`): research results (`## Research result (date)`) and the user's notes (`## Note (date)`, `findings.add_note`; edited or deleted with `change_note`, which names the note by its whole entry as read, never by position — a research result landing on top shifts positions), each closed by `---`, above the original finding, which has no heading of its own in the file (the page and the PDF label it `original_heading`). A second research — "Research again" on a researched finding, `researched → interested` — stacks above the first instead of replacing it. Series merges rebuild only the original and keep the entries above it. The research request carries the user's notes and ends with the findings language (`RESEARCH_LANGUAGE`): the request is English, and every Werkbank role answers "in the language of the request".
- **Paperless ignores filters it does not know** (`id__gt` among them) and answers as if unfiltered. Id ranges are filtered in code (`paperless_ro.ids_after`); never trust a document filter that no test pins against a real response.
- **Every proactive message waits out the user's quiet hours** (`notify.quiet_wait`, per user, default 22:00–07:00) — the night sweep's findings go out when they end; only the test message and a reminder the user set for a time of their own (`remind_on` with a time), which they just asked for, do not. App events (sync, Werkbank) are not proactive messages.
- **Reminders follow the user's clock** (`tasks/daily.deadline_tick`, every 5 min, no LLM): the offsets at their reminder time (`prefs.reminder_time`, Settings, else `PROACTIVE_DAILY_RUN_TIME`), their own reminder at the day and time they picked (`remind_on` = `YYYY-MM-DDTHH:MM`; an older bare date means that day's reminder time). Idempotent by the finding (`reminders_sent`, `remind_on` cleared). Work the user started (`windows.USER_REQUESTED_KINDS`) queues the ledger scan at once (`jobs._announce_soon`), so its findings are not left for the next 5-minute tick.
- **Triage judges from today, in the findings language.** It gets today's date and a rule that an option whose window has closed is history; the language instruction is repeated last, because a German document otherwise pulls the answer into German. Findings language is its own per-user setting (`content_language`), not the app language.
- **A background process gets a user's token only from `services/background_access.token_for(user)`** — an explicit, revocable grant the user made in their own session. No grant (None) → skip the user; a 401 → `mark_needs_reauth()`. Never persist a token anywhere else, never create a grant without the user's action.
- **`_interests.md` survives a sync client's conflict copy** (`interests._backups`): OneDrive's
  Linux client, when the file changed during an upload, renamed it to
  `_interests-<host>-safeBackup-0001.md`, and the app started a new file from zero
  (2026-11-07). Such copies are read with the file and folded in on the next write, then
  deleted — added up when they are another record (`pbrain_id`), the larger count when they
  are a copy of the same one.
- **The vault lock is cross-process** (`vault/locks.py`: `asyncio.Lock` + `flock` on `data/vault_locks/{user}.lock`). Worker and app both take `get_user_lock(user)` for every vault write and sync.

### Do not
- Do not add APScheduler, Celery, arq, Redis, n8n or LiteLLM. Tick loop + SQLite only.
- Do not use a Paperless webhook as the primary trigger; poll with the `id__gt` cursor.
- Do not add adaptive scan-frequency heuristics.
- Do not let the LLM write `_interests.md` or set priority/trust values.
- Do not read, mark, move or delete mail in any mailbox. Email is send-only.
- Do not send to any address other than the user's linked (code-confirmed) one.
- Do not cite findings or dossiers as evidence in RAG answers.
- Do not produce reminders for past dates.
- Do not add SSH/shutdown logic to the worker or an admin settings UI.
- Do not add per-channel `.env` switches; availability derives from config presence.
- Do not overwrite a finding file that changed on disk since it was read (hash check as in `vault/notes.save_note`, re-read, retry once).

---

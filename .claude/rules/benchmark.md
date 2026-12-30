---
paths:
  - "services/benchmark/**"
  - "services/test_docs.py"
  - "services/sampling.py"
  - "app_ui/pages/benchmark.py"
  - "app_ui/benchmark_case_dialog.py"
  - "tests/test_benchmark.py"
---

# Model benchmark

## Model benchmark

Page `/benchmark` (`app_ui/pages/benchmark.py`, module hidden by default), code
`services/benchmark/` (`store`, `score`, `runner`, `testset`), hidden documents
`services/test_docs.py`, editor `app_ui/benchmark_case_dialog.py`, admin section
in `app_ui/pages/admin.py`.

- **Hard facts are scored in code, never by a model** (`benchmark/score.py`): expected
  facts go through `fact_check` (numbers by value, dates by day, ids without
  separators), documents through the answer's own `[^id-pN]` markers, forbidden facts
  in code only; "must refuse" through a refusal phrase and no forbidden fact. An
  asterisk makes a word match inside a compound (`*grau`, `Halteverbot*`).
- **A judge model confirms only soft criteria, with proof** (`benchmark/judge.py`, pref
  `bench_judge`, "" = code only): words of a fact whose numbers/dates/ids code already
  found, expected words, a refusal — only what code could not confirm
  (`score.judge_criteria`). A "yes" counts only with a quote code finds in the answer
  (`judge.verify`). Verdicts are stored with the judge's model id and count only while
  that model is the judge (`details["judge_id"]`); switching judges rescores. The judge
  reads answers in a background pass after a run, never between its timed answers.
  A forbidden fact (a look-alike) counts only when the answer gives it *instead
  of* the expected facts — named beside them it is context. The answer is read
  without Markdown emphasis and LaTeX number formatting (`1{,}250`), singular
  and plural as one word ("three-month" states "three months"). A change to
  the scoring bumps `score.SCORE_VERSION`; stored answers are scored again on
  page load (`runner.rescore`, only where the test is unchanged).
- **The chart plots the score against any measure of the ranking** (`X_METRICS`, pref `bench_x`:
  times, tool calls, tokens, output / prefill tok/s — the last two "more is better"); a run
  without the measure (`metric_value` None) is left out and counted below. **Speeds are
  ratios of sums** (`tok_rate`): output = tokens after each request's first token over that
  time, prefill = tokens the server evaluated (`input_tokens + cache_write`; a cached prefix
  is not read again) over the time to the first token — stored per answer
  (`bench_results.gen_*` / `prefill_*`), summed over a batch. The legend is the chart's
  filter (`bench_hide`, pref `bench_hidden`; the axes fit what is shown); hovering a mark or
  entry picks out the model's family (`.fam fN`, `.bm-chart:has(...)`, no JS). Spread,
  single runs and temperature lines are switches (`bench_chart_sd`, `bench_scatter`,
  `bench_chart_lines`). Scores show one decimal (`_pct`).
- **The chart has no text on the plot** — a legend below it names every mark; the ranking
  sorts by any column (score, passed, median, first word, tools and tokens per test; pref
  `bench_sort`). Its axes start where the marks start (`nice_ticks`), never at 0: the models
  sit close together near 100. **A model's colour is the model's, the shape its setting**
  (`series_of` → (colour, shape)); its temperatures are joined by a dashed line, the ranking
  groups them (pref `bench_group`), and "Settings by model" is a model × setting table.
  Bars and heat-map cells take the model's colour; a model's other settings are dimmed
  (`series_colour`, `bm-sub`, `td.dim`).
- **"Temperature variation"** (`runner.start_many(temperatures=…)`) runs every ticked model
  once per temperature (None: the model's own), each a run of its own; the temperature is
  that run's only (`runner.with_temperature`) — the model entry is never changed. Clicks inside `ui.html` go through the page's one delegated listener
  (`data-bm-*` attributes): its sanitizer strips inline `onclick`.
- **"Runs each" repeats every model and setting n times** (`start_many(repeats=…)`, pref
  `bench_repeats`): the repeats share a `batch` (column of `bench_runs`), and the ranking, chart
  and heat map show the **mean of the latest batch** per series (`benchmark.batch_row`, ± = the
  runs' standard deviation); a run without a batch is a batch of its own. One run of a local
  model swung 33 ↔ 100 on the same hard test, so a single run ranks noise.
  **Nothing hides behind the mean**: the ranking has a sortable "Spread" column (SD, single
  runs last) and a band of ± SD on the bar; a batch row unfolds into its runs (state keyed by
  batch, so a finishing run does not fold it); the chart draws ± SD and, toggled (pref
  `bench_scatter`), each run as a dim dot in the model's colour tied to its mean; a heat-map
  tooltip lists each run's score. Chart and "Settings by model" share a row (`.bm-pair`).
- **The ranking's bar shows the column it is sorted by** (`bar_value` / `bar_scale`: shares
  and the score on 0–100, everything else against the largest value shown); the score stays
  beside it, and its head stays tappable. **"Best setting only"** (pref `bench_best_only`,
  `best_setting_only`) shows each model once, with its highest-scoring setting, in the ranking and
  in "Where models differ"; the chart and "Settings by model" keep every setting.
- **Run controls stay at reading width** (`.bm-narrow`, 1080 px); only the results use a wide screen.
- **A redraw never moves the reader** (`benchmark._KEEP_SCROLL_JS`): every control and the
  run poll rebuild a refreshable, and the page, briefly shorter, was clamped to the top. The
  page keeps its height while a redraw is under way (`min-height` from a MutationObserver,
  before layout) and the window and every `bm-*` scroll box return to where the reader was;
  only the reader's own scrolling moves that place. Opening a run goes to the top
  (`__bmTop`). A new control needs nothing extra.
- **Completion time is every test's answer added up** (`total_ms`, column "Total"): no warm-up,
  no judge pass. The chart's time axis is median per answer or completion time (pref `bench_x`);
  legend and "Settings by model" follow it.
- **Loading time is measured, never counted** (`runner._cold_load`, `bench_runs.load_ms`):
  one token from another model on the same server first (the user's own entry there, else
  one the server lists), so the tested model has to load again; the warm-up's time is the
  loading time. Standard requests only — no proxy or engine API. Where the server reports
  the tested model still loaded (`/v1/models` status, Ollama's `/api/ps`), Ollama is asked
  to drop it (`keep_alive: 0`); still there, no other model, or a cloud model: "–".
- **The model is loaded before the clock starts** (`runner._warm_up`): one
  untimed request with the run's prompt and tools, so a model switch in Ollama
  is not timed as the first test.
- **The user overrules the check, nobody else** ("Mark as correct" on any result below 100,
  `store.set_override`, undoable): the code's score is kept beside the decision
  and a rescore keeps it.
- **Each user benchmarks on their own archive, frozen** (`bench_snapshots`): the
  first run stores the ids the user sees; every run sees exactly those
  (`test_docs.set_run_ids` → `ScopedPaperlessClient`). A snapshot id the user can
  no longer open invalidates every run of that user (`runner.check_snapshot`,
  on page load and before a run). New uploads change nothing.
- **A test is shown only to users who can open every document it expects**
  (`store.cases_for`). `owner=''` = the admin's (synthetic or on a real
  document, which keeps its owner); a user's own tests are theirs alone.
- **Results are keyed by the model id** (`model_id`, what the backend is asked
  for), never the display name, which can be renamed — and by the settings the run
  sent (`store.series_key`): two temperatures of one model are two rows.
- **Sampling: an empty field sends nothing** (`services/sampling.py`), so the model's
  own values apply (Ollama's Modelfile: Qwen T 1 / top_k 20, Gemma top_k 64); a fixed
  app default of 0.3 overrode exactly the value every model agreed on. Chat and
  benchmark build their backend from the same entry; a run stores what it sent and
  the model's own values (`bench_runs.settings`), a resumed run keeps them. Only
  temperature, top_p and the presence/frequency penalties are overrides: Ollama's `/v1`
  ignores `top_k`, `min_p`, `repeat_penalty` per request (measured), so those are shown,
  never sent. The Anthropic backend sends none.
  **"Thinking off" reaches Ollama as `reasoning_effort: "none"`**: its `/v1` ignores
  `think` (measured: thinking stayed on), and its other efforts (low/medium/high) change
  nothing measurable. Sent only to a server that answered the Ollama context probe.
- **A run measures the model on the archive and nothing else**: tools
  `chat_service.BENCHMARK_TOOLS` only (`execute_tool` refuses any other inside a
  run) — visual analysis (`view_document_page`, group `visual` with its prompt rule)
  among them, for picture tests; it looks with **the model under test** (`chat_service._current_backend`), never the ingestion model — a picture test measures the model's own eyes, and a second model on one GPU swapped both in and out on the clock. No memory/note hints in `search`, no manual deadlines in `get_actions`,
  the Universal prompt without map, briefing, skills or personality. It does
  **not** yield to a chat (timing), but marks the GPU busy (`gpu_yield.touch`,
  `chat_touch`). One run at a time; a restart stops it, the user continues it.
- **Several models run one after the other** (`runner.start_many`, ticked in a checkbox list
  grouped by service, pref `bench_models`): each is a run of its own; a failed model is
  passed, a stopped one ends the queue (`runner.queue_of`, process-local — a restart forgets
  it). The run list keeps its open state across a refresh (a delete folded it).
- **Test documents carry the admin's tag and are hidden from everything but a
  run** (`services/test_docs.py`, superuser lookup cached 60 s): the scoped
  client (every user-facing path — `get_session_paperless`, chat tools,
  `expert_prompt`) and `proactive/paperless_ro` drop them. The sync (superuser)
  still ingests them. A new user-facing document path goes through
  `scoped_client`, never a bare `PaperlessClient(token)`.
- **The shipped set is only what separates models** (2026-12-04): single-fact lookups every
  model passed in every run were retired. A test's number is its id (`en-1-NN`) for good —
  results and overrides are keyed by it — so a removed test goes into `RETIRED` (and
  `write_cases` deletes it), never renumbered.
- **The shipped set is English** (`benchmark/testset.py`): invented, distinctive
  names so a real archive does not answer by accident; uploaded without owner
  and with only the test tag (an inbox tag would keep the sync from reading
  them). `tests/test_benchmark.py` checks every expected fact is in its
  documents. **The install is a background job** (`testset.start_install`,
  polled by the admin page): Paperless reads uploads one after the other,
  behind whatever else it imports, so the wait is up to an hour; a document a
  cut-off install left behind is taken over (by title under the tag, or the id
  in Paperless' "duplicate" refusal), never uploaded twice.

# Hybrid Search (Dense + BM25 + RRF) — Evaluation & Gated Implementation Plan

> **Status:** Evaluation first. Implementation phases (P4–P7) are **inactive** until Phase 3 produces a documented GO decision.
> **Audience:** Claude Code session working against the real PaperlessBrain codebase and the real Paperless-ngx document base.
> **Execution:** One or two phases per session, `/clear` between phases. Diagnostic phases (P0–P3) make **no changes to production code or data**.

---

## 1. Context

- Current retrieval: dense embedding search (ChromaDB, `intfloat/multilingual-e5-large-instruct`) plus an LLM-selectable "analytic" mode (metadata filter / ordering / full-text filter).
- Current retrieval quality is subjectively good. **There is no known failure to fix.** This plan exists to find out whether hybrid retrieval adds measurable value, especially for:
  - exact identifiers (contract numbers, file references, invoice numbers, licence plates, IBAN fragments)
  - rare proper names and product/type designations
  - long, complex documents where a single chunk has lost its document context
- Candidate addition: a lexical BM25 ranker fused with dense via (weighted) Reciprocal Rank Fusion, optionally fed by **dynamic keywords** that the agent LLM supplies in the tool call (an LLM-generated "thesaurus" at query time, no stored synonym list).

### Hypotheses to test

| ID | Hypothesis |
|---|---|
| H1 | BM25 + RRF improves recall on identifier/rare-term queries without degrading synonym/paraphrase queries. |
| H2 | Weighted RRF (dense > lexical) beats equal-weight RRF on this corpus (office documents, semantic query style). |
| H3 | Agent-supplied keywords (dynamic thesaurus) fix the synonym weakness of BM25 (e.g. "Auto Haftpflicht" vs "KFZ-Haftpflicht") and add value over H2. |
| H4 | Paperless-ngx's built-in full-text index is good enough as the lexical ranker, which would avoid a new persistence layer. |

---

## 2. Invariants (apply to every phase)

- Paperless-ngx is Layer 1 and the single source of truth. Any lexical index must be **fully reconstructable** from Paperless + the existing chunking pipeline.
- No new services (no Elasticsearch, OpenSearch, Meilisearch, Typesense). Acceptable: SQLite FTS5 (stdlib `sqlite3`), or Paperless-ngx's existing full-text search API.
- Strictly on-premises. No cloud calls in the eval harness, including the keyword-generation step.
- **Permissions:** lexical results must be filtered to the requesting user's readable documents **exactly as** the dense path does it (or better). If dense currently relies on session context rather than data-layer filtering, record that as a finding. Do not silently replicate a weakness into a second index.
- No speculative features. Chunking changes (contextual chunk headers) are **out of scope** here. They are a separate follow-up and must not be mixed into this evaluation, or the results become uninterpretable.
- **Privacy / open source:** the eval set contains real document content and real queries. It lives in a git-ignored directory (`eval/local/`). Only the harness code and an anonymized example file may be committed.

---

## 3. Phase overview

| Phase | Type | Output | Gate |
|---|---|---|---|
| P0 | Diagnostic | Code reconnaissance report | — |
| P1 | Diagnostic | Eval dataset (git-ignored) | Human review of ground truth |
| P2 | Diagnostic | Offline eval harness | Harness reproduces C0 baseline deterministically |
| P3 | Diagnostic | Results report + GO / NO-GO / PARTIAL-GO | **Decision gate** |
| P4 | Implementation | Lexical index | GO from P3 |
| P5 | Implementation | Fusion in `search_documents` behind a feature flag | P4 done |
| P6 | Implementation | `keywords` tool parameter | GO for H3 from P3 |
| P7 | Verification | Regression run + docs | P5 (and P6, if done) |

---

## 4. P0 — Code reconnaissance (read-only)

Locate the following and record each with file path, function and a short description in `eval/P0-recon.md`:

1. **Search entry point:** the `search_documents` tool (or equivalent). Signature, tool schema/description as the LLM sees it, return shape (chunk text, metadata, scores?), and the default `k`.
2. **Dense query path:** how the query is embedded. **Check the e5-instruct query prefix** (`Instruct: …\nQuery: …`) is applied to queries and not to passages. Note inconsistencies, but do not fix them in this plan. Fixing would shift the baseline; report it as a separate finding.
3. **Chunking pipeline:** chunk size/overlap, splitter, chunk ID scheme, which metadata is stored per chunk (Paperless doc ID, title, correspondent, type, page/section?). Any lexical index must reuse the **same chunks and chunk IDs**.
4. **Ingest / update / delete flow:** how Chroma stays in sync with Paperless (full rebuild, incremental, triggers). A lexical index must hook into exactly these points.
5. **Permission filtering:** where and how per-user document visibility is enforced for dense search (Chroma `where` filter on doc IDs? post-filter? Paperless per-user token?).
6. **Analytic mode:** what "full-text" currently does. Is it the Paperless `/api/documents/?query=…` endpoint, a Chroma `$contains` filter, or something else? Is the output ranked or only filtered?
7. **Paperless full-text search (H4):** confirm the Paperless-ngx version and that `/api/documents/?query=` returns relevance-ranked results (Whoosh-based). **Verify the actual scoring function and the German tokenization/stemming behaviour empirically.** Don't assume BM25F. Note: this index is **document-level**, not chunk-level.
8. **Agent model + tool calling:** which model and backend serve the agent, and how tool calls are generated. This is needed to simulate the `keywords` parameter faithfully in P2.
9. **Corpus stats:** number of documents, number of chunks, distribution of document length (in chunks), languages, top document types.

**Acceptance:** `eval/P0-recon.md` answers all nine points, each with code references. No code changes.

---

## 5. P1 — Eval dataset

### 5.1 Format

`eval/local/queries.jsonl`, one object per line:

```json
{
  "id": "q017",
  "query": "Auto Haftpflicht Beitrag 2025",
  "category": "synonym",
  "user": "valentin",
  "relevant_docs": [1234],
  "partially_relevant_docs": [1301],
  "notes": "Doc 1234 uses only 'KFZ-Haftpflicht'; doc 1301 is private liability (distractor)."
}
```

- Ground truth is at **document level** (Paperless doc IDs). Chunk-level truth is optional (`relevant_chunks`) and only for the `long_doc` category.
- `user` matters: the ground truth must respect that user's permissions.

### 5.2 Categories and target counts (≈ 60 queries in total)

| Category | n | Description | Example pattern |
|---|---|---|---|
| `semantic` | 12 | Paraphrase, natural language, no exact term overlap | "Wann muss ich die Wohnung spätestens kündigen?" |
| `identifier` | 10 | Exact numbers / codes from the documents | "Vertrag 4711-883", "Rechnung RE-2025-0042" |
| `entity` | 8 | Rare proper names, products, type designations | correspondent names, product codes |
| `synonym` | 10 | Query wording ≠ document wording; **includes distractors** | "Auto Haftpflicht" vs "KFZ-Haftpflicht" with a private-liability doc present |
| `compound` | 6 | German compounds split differently from the document | "Haftpflicht" vs "Privathaftpflichtversicherung" |
| `long_doc` | 8 | Answer sits deep inside a long document (≥ 10 chunks), the chunk lacks document context | clause in § 7 of a multi-page contract |
| `no_answer` | 6 | Plausible query with no relevant document | for false-confidence analysis only |

### 5.3 Construction

1. **Prefer real queries** if any logs or chat histories exist. Anonymize before writing.
2. Otherwise, sample documents per category and draft queries with the local LLM ("Write a query a user would type to find this document **without** reusing its key terms"). Do this for the `semantic` and `synonym` categories especially.
3. **Human confirmation is required** (invariant): Valentin reviews every query and its ground truth before P2 uses it. Provide a review table (`eval/local/review.md`) with query, category, relevant doc titles and a one-line rationale.
4. Freeze the reviewed set (`queries.v1.jsonl`). Any later change creates `v2`. Never edit a frozen set.

**Acceptance:** frozen set of ≥ 50 reviewed queries covering every category.

---

## 6. P2 — Offline eval harness

Location: `eval/harness/` (committed), data and results in `eval/local/` (git-ignored).

### 6.1 Requirements

- **Retrieval only.** No answer generation, no LLM judge. The only LLM step allowed is keyword generation for C6/C7.
- Reads production data **read-only**: Chroma collections opened read-only (or copied), the lexical index built into a **separate** eval DB file.
- Deterministic and reproducible: fixed candidate depth, fixed seeds, results written with config hash + timestamp.
- Collapse chunk rankings to document rankings by **first occurrence**: a doc's rank is the rank of its best chunk.

### 6.2 Configurations

| ID | Ranker | Notes |
|---|---|---|
| C0 | Dense only (current production path) | **Baseline.** Must reproduce production results exactly. |
| C1 | BM25 only, FTS5 `unicode61` (`remove_diacritics 2`) | Chunk-level |
| C2 | BM25 only, FTS5 `trigram` | Compound handling vs noise |
| C3 | BM25 only, Paperless full-text API | Doc-level (H4). No chunks, so only fusable at doc level |
| C4 | RRF equal weight: C0 + best of C1/C2 | `k = 60` |
| C5 | Weighted RRF: C0 + best lexical, `w_dense = 1.0`, sweep `w_lex ∈ {0.25, 0.5, 0.75}` | H2 |
| C6 | C5 + agent keywords as a **separate** lexical list | H3, see 6.3 |
| C7 | C0 + agent keywords only (no original-query BM25) | Control: does the keyword list alone do the work? |
| C4d/C5d | Doc-level fusion with C3 instead of chunk-level BM25 | Only if C3 is competitive with C1/C2 |

Fixed parameters: candidate depth 50 per ranker, final `k` = production default (from P0). Sanity sweep RRF `k ∈ {20, 60}` once on the best config only. Results are expected to be insensitive; do not tune on it.

### 6.3 Dynamic thesaurus (agent keywords) — simulation

The point is to measure what the **real agent** would send, not an idealized expansion.

1. Add an **eval-only** extended tool schema with an optional parameter:
   ```
   keywords: list[str]  — "Exact terms, synonyms, abbreviations and spelling variants likely to appear
                           verbatim in the target documents (e.g. 'KFZ' for 'Auto'). 3–8 items."
   ```
2. For each eval query, run the **production agent model and system prompt** on a single-turn conversation containing just the query, with the extended schema. Capture the `keywords` from the resulting `search_documents` call. Cache them in `eval/local/keywords.v1.jsonl` so the LLM step runs **once** and later configs are deterministic.
3. Lexical query for keywords: OR-combine the terms as FTS5 phrases (quote each term; escape FTS5 syntax characters). **Caveat:** FTS5 cannot weight individual terms within one query, which is why the keywords run as a separate BM25 list and are weighted in RRF, never concatenated into the original query.
4. Log failure modes per query: no keywords emitted, hallucinated terms that occur nowhere in the corpus (check against the FTS vocabulary via `fts5vocab`), over-expansion (> 8 terms), drift (keywords pulling a distractor up).
5. Record token cost: the mean number of additional output tokens per tool call.

### 6.4 Metrics

Per config, overall **and per category**:

- Recall@5, Recall@10 (doc-level, `relevant_docs` only)
- MRR@10
- nDCG@10 (relevant = 2, partially relevant = 1)
- `no_answer` category: report only the score/rank distribution of the top hit (no recall)
- Latency p50/p95 per retrieval call (excluding LLM keyword generation, which is reported separately)
- **Paired comparison vs C0:** count of queries improved / unchanged / degraded (rank of first relevant doc). With ~60 queries one query ≈ 1.7 pp, so absolute counts are the primary evidence and percentages secondary.

**Acceptance:** `python -m eval.harness run --config C0` reproduces the production top-k for 100 % of the queries; the full matrix runs in a single command and writes `eval/local/results/<timestamp>/report.md`.

---

## 7. P3 — Results & decision gate

Write `eval/local/P3-decision.md` containing the result tables, the paired comparisons, ≥ 5 annotated example queries (wins **and** losses), and one of the decisions below.

### 7.1 Decision criteria (fixed **before** running P2; do not move them afterwards)

**GO for hybrid (P4 + P5)** requires **all** of:
1. The best fused config (C4/C5) beats C0 on Recall@10 overall by **≥ 3 queries net** (improved − degraded).
2. `identifier` + `entity` combined improve by **≥ 3 queries net**.
3. **No category** degrades by more than **1 query net**, with particular attention to `synonym` and `semantic`.
4. Retrieval latency p95 increase **≤ 50 ms**.

**GO for dynamic keywords (P6)** additionally requires:
1. C6 beats the best of C4/C5 by **≥ 2 queries net**, mainly in `synonym`/`compound`.
2. Hallucinated or drifting keywords cause **≤ 1** net degradation.
3. Keyword generation adds **≤ 30 output tokens** per call on average.

**PARTIAL-GO**: hybrid is worthwhile only for a sub-case (e.g. only identifiers). Then propose the minimal variant, e.g. lexical ranking triggered only when the query contains digit/code patterns, and justify it with numbers. Do not implement it without a new decision from Valentin.

**NO-GO**: document the results, keep the harness and the frozen eval set (they are reusable for the later chunk-context-header work), and stop. Do not start P4.

**Lexical backend choice** (if GO): prefer C3 (Paperless full-text, **no new persistence**) if it is within 1 query net of the best FTS5 variant. Otherwise use FTS5 with the better tokenizer from C1/C2.

---

## 8. P4 — Lexical index *(inactive until GO)*

Only if FTS5 was chosen. If Paperless full-text won, skip to P5 and implement a thin adapter instead.

- SQLite FTS5 table, one row per chunk: `chunk_id` (same ID as Chroma), `paperless_doc_id`, `text`. Tokenizer as chosen in P3.
- Lives next to the Chroma data and is treated as **derived state**: a `rebuild-lexical-index` command reconstructs it from Paperless + the chunking pipeline.
- Hooked into the **same** ingest/update/delete points identified in P0. Chroma and FTS must never diverge; add a consistency check (chunk-ID set equality) to the rebuild/health command.
- Permission filtering uses the same doc-ID visibility mechanism as dense (P0 point 5).

**Acceptance:** rebuild from scratch yields the same chunk-ID set as Chroma; an incremental ingest + delete of a test document keeps both in sync; the permission test shows user A cannot get user B's chunks via the lexical path.

---

## 9. P5 — Fusion in `search_documents` *(inactive until GO)*

- Inside the existing tool: run dense and lexical retrieval (candidate depth 50 each; run concurrently if both are I/O-bound), fuse with weighted RRF, return top `k` in the **unchanged return shape**. The agent LLM sees no difference.
- Config (in `.env`/config, defaults from P3): `HYBRID_SEARCH=false` (feature flag, default **off** until P7 passes), `HYBRID_W_DENSE`, `HYBRID_W_LEX`, `HYBRID_RRF_K=60`, `HYBRID_CANDIDATES=50`.
- Analytic mode stays untouched. It answers a different question type (filter/sort/aggregate, not relevance).
- If the lexical path fails (missing index, SQLite error), log it and fall back to dense-only. Search must never fail because of the lexical path.

**Acceptance:** with the flag off, output is byte-identical to before; with the flag on, the harness reproduces the P3 numbers of the chosen config.

---

## 10. P6 — `keywords` tool parameter *(inactive until GO for H3)*

- Add the optional `keywords: list[str]` parameter to the production tool schema with the description validated in P2. Keep it **optional**: an empty or missing value means no keyword list (not an error).
- Keywords form their own lexical list in the RRF with their own weight (`HYBRID_W_KW`), never concatenated into the dense query.
- Sanitize: max 8 terms, strip FTS5 syntax characters, drop terms < 2 chars.
- Curated thesaurus entries (internal abbreviations, product codes) are **not** part of this phase. If needed later, they become atomic facts in `brain/`, which surface through normal memory retrieval and thereby inform the agent's keywords. No separate thesaurus store.

**Acceptance:** the harness on C6 with **live** (uncached) keyword generation stays within 1 query net of the cached P3 result.

---

## 11. P7 — Verification & rollout

- Full harness rerun against the production code path (not the eval reimplementation), with the flag on.
- Manual smoke test of 10 queries from different users through the real UI/agent, checking permissions.
- Turn on the flag, then document in the README: what hybrid search does, the config knobs, `rebuild-lexical-index`, and the known limitation (BM25 does not split German compounds; the dense path covers them).
- Keep `eval/harness` as a regression suite. Rerun it after any change to embeddings, chunking or retrieval.

---

## 12. CLAUDE.md section (append on GO)

```markdown
## Hybrid search — invariants
- Lexical index is derived state: always rebuildable from Paperless + chunking pipeline. Never the source of truth.
- Lexical and dense indexes share chunk IDs; any ingest/update/delete touches both.
- Permission filtering on the lexical path must match the dense path exactly.
- Hybrid is behind HYBRID_SEARCH; lexical failures fall back to dense-only, never raise to the agent.
- `search_documents` return shape is stable; fusion is invisible to the LLM.

## Do not
- Do not add a search service (Elasticsearch/OpenSearch/Meilisearch/Typesense).
- Do not concatenate keywords into the dense query or the original BM25 query; they are a separate RRF list.
- Do not tune weights on the frozen eval set without creating a new eval set version.
- Do not mix chunking changes into retrieval changes in the same phase.
- Do not commit anything from eval/local/.
```

---

## 13. Explicit follow-up (not part of this plan)

**Contextual chunk headers** (prepend `[doc title | type | correspondent | section]` before embedding and indexing) are the expected main lever for `long_doc` queries. They require re-embedding and therefore get their own evaluation using the **same frozen eval set and harness**. That is one reason to build P1/P2 carefully even if P3 ends in NO-GO.

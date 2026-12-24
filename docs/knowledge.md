# Knowledge base

From an uploaded file to the passages the AI reads, who may see them, and how to measure the search.

## Knowledge ingestion

Uploads and pasted text are stored as files (`STORAGE_DIR`, default `./storage`) and indexed in
the background, so the endpoints answer **202** with status `uploaded` at once. A worker inside the
API process (`app/features/knowledge/worker.py`) claims jobs from a Postgres queue with
`FOR UPDATE SKIP LOCKED`, so several API processes can share the work safely. Document statuses:
`uploaded → processing → ready`, or `failed` with the reason in `error`.

- An unreadable or empty file fails at once; retrying can't fix it.
- A temporary failure (embeddings API down) is retried with backoff: 15 s, doubling, up to
  `KNOWLEDGE_INGESTION_MAX_ATTEMPTS` (3). If embeddings still fail on the last attempt, the document
  is indexed for keyword search only, and `error` says so.
- `POST /api/knowledge/documents/{id}/reprocess` indexes the stored file again. A ready document
  stays searchable on its current version until the new one is written.
- A job left `processing` by a crashed worker is retried after `KNOWLEDGE_INGESTION_LEASE_SECONDS`.
- `KNOWLEDGE_WORKER_ENABLED=false` turns the worker off in that process (tests do this and run
  jobs with the `ingest` fixture).

Documents added before stored files existed (migration 0002) have no file, so they can't be
reprocessed; upload them again.

## Formats, structure and scanned pages

Every format is parsed into the same blocks (headings, paragraphs, list items, table rows), then
chunked by structure (`app/features/knowledge/parsing.py`, `chunking.py`):

| Format | What is kept |
|---|---|
| PDF | text per page, with page numbers; scanned pages are read by Claude (below) |
| DOCX | Word heading styles as headings, lists, tables |
| XLSX | one section per sheet, every row labelled with its column headers |
| PPTX | slide titles as headings, slide numbers as pages, tables, speaker notes |
| HTML | h1–h6, paragraphs, lists, tables; scripts, styles and navigation are dropped |
| CSV | rows labelled "Header: value", delimiter detected (`,` `;` or tab) |
| MD, TXT, JSON | `#` headings, bullets, Markdown tables; short Title Case lines count as headings |

Old binary Office files (.doc, .xls, .ppt) are refused with 415: save them in the new format.

A chunk never crosses a heading of its own level or higher, starts with its heading, and records
its heading path ("Prices › Vaccination") and page range. Long paragraphs are split at sentence
boundaries, and the last sentences of a chunk are repeated at the start of the next one. Search
results and the AI tool return the section and pages with each excerpt.

Scanned PDF pages (images with almost no text) are sent to Claude one page at a time and come back
as Markdown. This counts against the workspace's monthly AI limits (it shows in `GET /api/ai/usage`).
With a limit reached, scanned pages are skipped and `error` says so. The text is cached on the
document, so reprocessing doesn't pay again. Settings: `KNOWLEDGE_OCR_ENABLED` (true),
`KNOWLEDGE_OCR_MAX_PAGES` (20), `KNOWLEDGE_OCR_MODEL` (defaults to `AI_MODEL`), `KNOWLEDGE_OCR_EFFORT`
(low).

## Visibility

Each document has a `visibility`:

- `internal`: staff only. **The default for new documents**, as in ShahAgent-BE, so nothing reaches
  customers until someone chooses that ("Staff only" in the staff app).
- `customer_safe`: the AI may use it when answering customers ("AI can use with customers").
- `public`: accepted by the API for parity with ShahAgent-BE and a future publishing feature, but
  today it behaves exactly like `customer_safe`. The staff app offers it only for documents that
  already have it.

The customer-facing AI only searches `customer_safe` and `public` documents. Staff search
everything; `GET /api/knowledge/search?audience=customer` shows what customers' AI would find.
Change it, the title or the tags with `PATCH /api/knowledge/documents/{id}`; visibility applies at
once. Existing documents kept their visibility when the default changed (migration 0007).

## Restricted documents

An internal document can also be restricted to chosen **custom roles** and/or chosen **team
members** (both optional), like restricted files in ShahAgent-BE:

- `PUT /api/knowledge/documents/{id}/access` with `{"restricted": true, "role_ids": [...],
  "user_ids": [...]}` (needs `knowledge.manage`); `{"restricted": false}` lifts it.
  `GET .../access` shows the grants, `GET /api/knowledge/access-subjects` lists the roles and members
  to choose from. In the staff app: "Restrict access" in a staff-only document's edit popover.
- A restricted document is readable by its uploader, anyone with `knowledge.manage` (owners,
  admins, custom roles carrying it) and the members granted access, by name or through an active
  custom role. Restricted with no roles or members: uploader and knowledge managers only.
- Everyone else doesn't see it anywhere: not in the list, search, retrieval-log results or
  evaluation questions, and `GET .../access` answers 404.
- Only internal documents can be restricted, and a restricted one can't be made customer-facing
  (422), so the customer AI never searches one. Searches with no staff member behind them
  (customers, background work) skip restricted documents.
- Taking a role from a member, deactivating it or deleting it takes the access away at once.

Grants live in one generic table (`access_grants`: resource type and id, role or user) in the roles
module, so AI tools and modules can be restricted the same way later.

## Knowledge search

Search is hybrid: Postgres full-text search for keywords plus pgvector similarity over
[Voyage AI](https://docs.voyageai.com/) embeddings (`VOYAGE_API_KEY`, `EMBEDDING_MODEL`, default
`voyage-4`). The two result lists are merged with reciprocal rank fusion. Without a key, search is
keyword-only. `EMBEDDING_DIMENSIONS` (default 1024) is fixed when the table is created, so changing
it means a migration and re-embedding.

Keywords work for Azerbaijani and Turkish word forms (`terms.py`): each word is stored as itself,
without diacritics (qiymət → qiymet) and as a light stem (qiymətlərimizdən → qiymet), and queries go
through the same steps. So "qiymetler" finds "qiymətlərimizdən". The document title and section
path are part of every chunk's keyword vector and rank higher than body text.

When a document is reindexed, chunks whose text, section and title didn't change keep their
vectors, so reprocessing only pays for what changed. A new title is applied to keyword search at
once and queues a re-embed.

## From candidates to what the AI reads

1. **Several phrasings.** The agent's `search_knowledge_base` tool takes 1 to 3 phrasings of one
   question (the customer's words, the terms a document would use, another language). Each one is
   searched, and all result lists are fused. The search endpoint does the same with a repeated `q`.
2. **Reranking.** With `VOYAGE_API_KEY` set, a Voyage reranker (`KNOWLEDGE_RERANK_MODEL`, default
   `rerank-3`) scores the top candidates (`KNOWLEDGE_RERANK_CANDIDATES`, 20) against each phrasing
   and keeps the best score. Candidates below `KNOWLEDGE_RERANK_MIN_SCORE` (0.25) are dropped, so an
   unanswerable question returns nothing instead of loosely related text. Voyage publishes no
   recommended cut-off, so tune it on real questions. If the reranker is off or fails, results keep
   the fusion order and the semantic similarity cut-off (`KNOWLEDGE_MIN_SIMILARITY`) applies.
3. **Shaping.** At most `KNOWLEDGE_MAX_CHUNKS_PER_DOCUMENT` (2) hits per document while other
   documents have hits; each hit is merged with `KNOWLEDGE_NEIGHBOR_CHUNKS` (1) chunk on either side,
   nearby hits become one passage, and the overlap between chunks is removed. Passages are cut to
   `KNOWLEDGE_CONTEXT_CHARS` (6000) in total. Each passage carries its document, section and pages.
4. **Retrieval log.** Every search (the AI's and staff tests) is logged with its phrasings, each
   stage's time and counts, and the results: `GET /api/knowledge/retrieval-logs` (filter by
   `source` or `conversation_id`), and "Recent searches" on the staff knowledge page. Entries are
   kept for `KNOWLEDGE_RETRIEVAL_LOG_DAYS` (30).

The database connection is released before the rerank call: candidates and their neighbours are
loaded first, then the session commits.

## Contextual retrieval

An option per workspace (`PATCH /api/knowledge/settings` with `contextual_retrieval`, or the toggle
on the staff knowledge page). Before a chunk is embedded, a small Claude model
(`KNOWLEDGE_CONTEXT_MODEL`, default `claude-haiku-5-5`, effort `KNOWLEDGE_CONTEXT_EFFORT` low) reads
the whole document and writes a sentence or two saying what the chunk is about, so "Dogs: 40 AZN per
dose" can be found by "rabies vaccine price" (`app/features/knowledge/context.py`).

- The context goes into the embedding input and the keyword vector. The chunk text the AI reads
  is unchanged.
- The document is sent as a prompt-cached system block. The first chunk goes alone to write the
  cache; the rest run `KNOWLEDGE_CONTEXT_CONCURRENCY` (4) at a time and read it. Documents longer
  than `KNOWLEDGE_CONTEXT_DOCUMENT_CHARS` (200 000) are cut for this step.
- It counts against the workspace's monthly AI limits (purpose `knowledge_context`, cache reads
  and writes weighted as billed, batches at half). With a limit reached, chunks are indexed without context and `error`
  says so.
- Contexts are stored with the chunks and reused on reindex while the chunk and the model are
  unchanged. Turning the option on or off queues every document for re-indexing.
- Large jobs (`KNOWLEDGE_CONTEXT_BATCH_MIN_CHUNKS`, 20 new contexts or more) go through the
  [Message Batches API](https://docs.claude.com/en/docs/build-with-claude/batch-processing): half
  the price, no load on the live rate limits, usually done within the hour. The document is indexed
  at once without context, so it is searchable meanwhile; a follow-up job checks the batch every
  `KNOWLEDGE_CONTEXT_BATCH_POLL_SECONDS` (120) without using up retry attempts, then indexes again
  with the contexts. Requests the batch failed on are written live. The document is cached for an
  hour in batches, since they can run that long. `0` turns batches off.

## AI usage beyond Claude

`GET /api/ai/usage` also returns `provider_usage`: this month's Voyage embedding and rerank tokens,
requests and cost, per purpose and model (document indexing, search queries, reranking). They are
shown on the AI page and don't count against the AI limits.

## Automatic re-indexing

Each document records what its index was built with: `index_version`, `embedding_model` and
`context_model`. When the worker starts, it queues every ready document whose index is out of date:
an older `INDEX_VERSION` (in `ingestion.py`, raised when parsing or chunking changes), a different
`EMBEDDING_MODEL`, or a contextual-retrieval setting or `KNOWLEDGE_CONTEXT_MODEL` that changed. So a
model change is picked up on the next deploy. Unchanged chunks keep their vectors, so re-indexing
only pays for what differs. After migration 0005 every document is re-indexed once this way.

## Evaluation sets

Staff save questions with what should happen (`POST /api/knowledge/evals`, edit with `PATCH`):

- **Answerable**: the document that should answer it, and optionally the facts a correct answer
  states ("Rabies vaccine costs 40 AZN").
- **Unanswerable**: no document. Search should return nothing and the AI should say it doesn't
  know. These keep the checks and the tuning honest.
- **From real traffic**: pass `retrieval_log_id` instead of a question, or use "Save as quality
  check" on a recent search in the staff app, to turn what customers actually asked into a check.

`POST /api/knowledge/evals/run` runs them all (as `customer` by default; not written to the
retrieval log):

- `mode: "retrieval"`: hit@1, hit@k and MRR over answerable questions, `no_answer_rate` over
  unanswerable ones, and `score` (their average).
- `mode: "answer"`: the customer AI also answers each question (knowledge tool only, nothing saved
  or sent), and Claude (`KNOWLEDGE_EVAL_JUDGE_MODEL`, default `AI_MODEL`) grades it against the
  expected facts with a JSON-schema result. Reports `answer_pass_rate` and `fact_recall`. Counts against
  the AI limits (409 once one is reached), at most 50 questions.

`tests/test_knowledge_quality.py` runs a small EN/AZ dataset through the same endpoint on every
test run.

## Tuning the relevance cut-off

`POST /api/knowledge/evals/tune` searches every question once without a cut-off and works out the
metrics for cut-offs from 0 to 0.7. Results are sorted by score, so a higher cut-off keeps a prefix
of the same list and needs no new searches. It recommends the best `score` (the stricter value on a
tie) and warns about too few questions (`few_cases`, under 10) or no unanswerable ones
(`no_unanswerable`: then nothing argues for a lower cut-off). `PATCH /api/knowledge/settings
{"rerank_min_score": 0.4}` applies it to the workspace (`null` returns to
`KNOWLEDGE_RERANK_MIN_SCORE`); the staff page has a button for it. Needs the reranker. Chunk size
and other ingestion settings need a re-index per value, so they aren't tuned this way.

# PLAN.md — Lexi-Dict (Offline-First English–Myanmar Dictionary Pipeline)

## 1. Project Overview
Build a high-quality, offline-first, multi-language-ready English–Myanmar dictionary database (`dictionary.db` / `dictionary.db.gz`) optimized for vocabulary memorization apps (**Lexi Recall**).

### Core Goals
- **High Accuracy:** Verified IPA, US/UK audio URLs, inflections, and frequency ranks sourced from Wiktionary via Kaikki.org (CC BY-SA).
- **Learner-Friendly Enrichment:** Plain-English definitions, natural Myanmar translations (optimized for reverse search), EN/MY example sentences, collocations, usage notes, memory hooks, and CEFR levels generated via Gemini API.
- **Zero "Not Found" Experience:** 3-Layer Hybrid Architecture combining 20,000 fully enriched core words, on-demand AI lookup with local caching, and 60,000 offline Kaikki fallback words.
- **Automated & Cost-Safe:** Local one-time seed extraction, incremental/auto-resumable cloud generation via GitHub Actions, and free distribution via GitHub Releases.

---

## 2. Architecture: 3-Layer Hybrid Lookup

| Layer | `source` Value | Scope | Content | Trigger / Behavior |
| :--- | :--- | :--- | :--- | :--- |
| **Layer 1: Core Offline** | `'core'` | Top 20,000 headwords (Rank 1–20,000) | Full Gemini enrichment + Kaikki IPA/Audio/Inflections | Instant offline lookup. No API call. |
| **Layer 2: On-Demand AI** | `'ai_ondemand'` | Rare words not in Core (or upgraded from Layer 3) | Full Gemini enrichment fetched live & cached into local SQLite | Triggered when online and word is missing or `'kaikki_basic'`. Cached permanently on device. |
| **Layer 3: Offline Safety Net** | `'kaikki_basic'` | 60,000 headwords (Rank 20,001–80,000) | Kaikki IPA, POS, Audio URLs, English glosses, optional `my` hints | Displayed immediately when offline or if Gemini API is unavailable (503 / quota limit). |

---

## 3. Tech Stack & Data Sources
- **Source Data:**
  - `raw-wiktextract-data.jsonl.gz` from [Kaikki.org](https://kaikki.org/dictionary/rawdata.html) (streamed via Python `gzip`, never decompressed to disk).
  - `wordfreq` Python package for English frequency ranking.
- **AI Enrichment:**
  - Google Gemini API (`google-genai`, `pydantic` structured JSON output).
  - Model fallback chain: `gemini-4-hydrogen` → `gemini-3.8-flash` → `gemini-3.6-flash` → `gemini-3.5-flash-lite`.
  - Strict Myanmar Unicode regex validator to reject and auto-retry corrupted/mixed-script outputs.
- **Database:**
  - SQLite 3 with FTS5:
    - `entries_fts` (`prefix='2 3'`) for fast English autocomplete.
    - `translations_fts` (`tokenize='trigram'`) for Myanmar (and future CJK/Thai) reverse lookup.
    - Short-word fallback (`LIKE '%query%'`) for Myanmar queries under 3 characters.
- **Automation & Hosting:**
  - **GitHub Actions** (Private Repo) for scheduled/manual batch generation with auto-commit & push.
  - **GitHub Releases** for hosting `dictionary.db.gz` (free, no egress limits, no inactivity pause).

---

## 4. Repository Structure

```text
lexi-dict/
├── .github/
│   └── workflows/
│       └── generate.yml               # GitHub Actions batch runner (auto-commit progress)
├── .gitignore                         # Ignores data/raw-wiktextract-data.jsonl.gz, dist/, *.db, *.db.gz
├── PLAN.md                            # This specification
├── requirements.txt                   # google-genai, pydantic
├── scripts/
│   ├── build_seed.py                  # Local script: Kaikki -> data/seed_words.jsonl + data/fallback_words.jsonl
│   ├── generate_full.py               # Cloud/Local script: data/seed_words.jsonl -> data/dictionary_entries.jsonl
│   └── build_db.py                    # Builds dist/dictionary.db + dist/dictionary.db.gz
├── data/
│   ├── extra_words.txt                # Optional custom word list (e.g., IELTS/GRE)
│   ├── seed_words.jsonl               # Top 20,000 verified seeds (~10 MB, tracked in Git)
│   ├── fallback_words.jsonl           # Ranks 20,001–80,000 basic fallback (local or tracked)
│   ├── dictionary_entries.jsonl       # Append-only AI-enriched entries (auto-resume, tracked in Git)
│   └── raw-wiktextract-data.jsonl.gz  # Local only (gitignored, ~3 GB)
└── dist/                              # Local build output (gitignored)
    ├── dictionary.db
    └── dictionary.db.gz
```

---

## 5. SQLite Database Schema (`dictionary.db`)

- **`metadata`**: `key`, `value` (`version`, `word_count`, `languages`, `built_at`).
- **`entries`**: `id`, `headword`, `normalized`, `pos`, `ipa`, `cefr`, `freq_rank`, `source` (`'core' | 'kaikki_basic' | 'ai_ondemand'`), `memory_hook`, `usage_note`, `collocations` (JSON), `audio_us`, `audio_uk`.
- **`senses`**: `id`, `entry_id`, `sense_order`, `definition`, `examples_en` (JSON), `synonyms` (JSON), `antonyms` (JSON).
- **`translations`**: `id`, `sense_id`, `lang_code` (`'my'`, extensible to `'th'`, `'ja'`, etc.), `meaning`, `examples_translated` (JSON).
- **`inflections`**: `form`, `entry_id` (maps *ran → run*, *mice → mouse*, etc.).
- **Virtual Tables:**
  - `entries_fts` (`headword`, `prefix='2 3'`)
  - `translations_fts` (`meaning`, `tokenize='trigram'`)

### Data Integrity Safeguards
- **Idempotency / Auto-Resume:** `generate_full.py` reads existing `dictionary_entries.jsonl` into `done_words` and only processes remaining seeds, appending each batch immediately.
- **Deduplication:** `build_db.py` enforces a `seen` set on `headword.lower()` so neither core nor fallback entries can ever duplicate.
- **Audio Strategy:** Store Kaikki Wikimedia URLs (`audio_us`, `audio_uk`) for online playback; fall back to device TTS when offline.

---

## 6. Execution Roadmap

### Phase 1: Local Seed Extraction
1. Place `raw-wiktextract-data.jsonl.gz` in `lexi-dict/data/` (do not unzip).
2. Install `wordfreq`: `pip install wordfreq`.
3. Run `py scripts/build_seed.py` with `CORE_COUNT = 20000` and `FALLBACK_COUNT = 60000`.
4. Verify `data/seed_words.jsonl` (20,000 lines) and `data/fallback_words.jsonl`.

### Phase 2: Local Smoke Test
1. Run 10 words locally to verify end-to-end quality:
   ```powershell
   $env:MAX_WORDS_PER_RUN="10"
   py scripts/generate_full.py
   py scripts/build_db.py
   ```
2. Verify English autocomplete (`entries_fts`), inflection lookup, Myanmar reverse search (`translations_fts`), and fallback entries in `dist/dictionary.db`.

### Phase 3: Cloud Batch Generation (GitHub Actions)
1. Push `data/seed_words.jsonl`, `scripts/`, `requirements.txt`, `.gitignore`, and `.github/workflows/generate.yml` to a **GitHub Private Repo**.
2. Add `GEMINI_FETCH_WORD` in **Repo Settings → Secrets and variables → Actions**.
3. Run workflow (`workflow_dispatch` or `cron: "0 */4 * * *"`) with `max_words: 250` per run until all 20,000 core words are generated.
4. Disable the cron schedule once `data/dictionary_entries.jsonl` reaches 20,000 entries.

### Phase 4: Final Build & Distribution
1. Pull latest `data/dictionary_entries.jsonl` locally (`git pull`).
2. Run `py scripts/build_db.py` to generate final `dist/dictionary.db` and `dist/dictionary.db.gz` (with `VACUUM` and `journal_mode = OFF`).
3. Upload `dist/dictionary.db.gz` to **GitHub Releases** (e.g., `v1.0.0`).
4. Add attribution in app Credits: *"Dictionary data adapted from Wiktionary via Kaikki.org (CC BY-SA)."*

### Phase 5: Future Enhancements (Post-v1)
- **Light Mode Myanmar Fallback:** Optional 600-call batch (100 words/call) to add 1-line Myanmar meanings to the 60,000 `kaikki_basic` entries.
- **Phrasal Verbs & Idioms Pack:** Add top 500–1,000 multi-word expressions via `extra_words.txt`.
- **Additional Language Packs:** Populate `translations` table with new `lang_code`s without regenerating English core data.
- **Shared Rare-Word Cache (Optional):** Use Supabase/Firebase only after app launch if needed to share Layer 2 (`ai_ondemand`) lookups across users.
# Kurdish Dictionary & Game Asset Pipeline
## Final Roadmap — v2

---

## Overview

A five-phase NLP pipeline that transforms raw OCR Kurdish text into a structured, game-ready word engine. KLPT has been removed — lemmatization is handled entirely by the AI, which produces richer and more reliable output. Frequencies are computed post-AI from verified lemmas.

```
Corpus (.txt) → Normalizer → raw_tokens → Dry Run → AI Ingest → Reconcile → master.json + FTS5
```

---

## Word Entry Schema

Every entry stored in `word_engine.data_json` must conform to this structure:

```json
{
  "word": "avêtin",
  "homograph_id": 1,
  "pos": "verb",
  "stats": {
    "syllables": ["a", "vê", "tin"],
    "has_circumflex": true
  },
  "game_data": {
    "difficulty": 2.15,
    "forbidden": ["kevir", "dest", "dûr", "top"],
    "clues": ["Bi hêza destan tiştekî dûr xistin."]
  },
  "nlp_data": {
    "lemma": "avêtin",
    "freq": "high",
    "vectors": ["avetin", "avîtin", "bavêje", "havêtin", "bavêjin"],
    "morph": { "is_comp": false, "trans": "transitive" }
  },
  "meanings": [
    {
      "lang": "tr",
      "def": ["atmak", "fırlatmak"],
      "examples": [
        { "ku": "Wî kevir avêt çemî.", "tr": "Taşı nehre attı." },
        { "ku": "Topê bavêje min!", "tr": "Topu bana at!" },
        { "ku": "Pêngaveke nû avêt.", "tr": "Yeni bir adım attı." }
      ]
    },
    {
      "lang": "ku",
      "def": ["Tiştek ji destê xwe berdan û bi hêz birêkirina cihekî."],
      "examples": []
    }
  ]
}
```

### Field Reference

| Field | Type | Notes |
|---|---|---|
| `word` | string | The canonical dictionary headword |
| `homograph_id` | int | `1` for the primary sense; increments for homographs (e.g. two unrelated words spelled the same) |
| `pos` | string | `verb \| noun \| adj \| adv \| pron \| prep \| conj \| interj \| particle \| aux` |
| `stats.syllables` | string[] | Syllable-split array; computed by a local function, not AI |
| `stats.has_circumflex` | bool | `true` if any circumflex char (`ê î û`) is present |
| `game_data.difficulty` | float | Computed via the difficulty formula (Phase 3) |
| `game_data.forbidden` | string[] | Words the player cannot say when describing this word — AI-generated from context sentences |
| `game_data.clues` | string[] | Kurdish-language description clues for the game UI — AI-generated |
| `nlp_data.lemma` | string | Canonical lemma returned by AI |
| `nlp_data.freq` | string | `"high" \| "medium" \| "low"` — bucketed from `frequency_global` post-reconciliation |
| `nlp_data.vectors` | string[] | All inflected / variant surface forms seen in corpus |
| `nlp_data.morph.is_comp` | bool | Is it a compound word? |
| `nlp_data.morph.trans` | string | `"transitive" \| "intransitive" \| "ditransitive"` (verbs only) |
| `meanings` | object[] | One object per language; always include `"tr"` and `"ku"` |
| `meanings[].lang` | string | ISO 639-1 language code |
| `meanings[].def` | string[] | One or more definitions in that language |
| `meanings[].examples` | object[] | `{ "ku": "...", "tr": "..." }` sentence pairs; `ku`-only is fine for Kurdish-lang meaning |

---

## Phase 0 — Database Initialization (`init_db.py`)

**Goal:** Create the SQLite database with WAL mode, all tables, and triggers.

### Tables

| Table | Purpose |
|---|---|
| `sources` | Ranked source registry (Academic / Lexicon / Literature) |
| `raw_tokens` | OCR surface forms with page and sentence context |
| `frequency_global` | Per-lemma frequency counts and difficulty scores — populated post-AI |
| `word_engine` | Core entry store — full entry JSON + pipeline metadata |
| `telemetry` | Per-batch AI cost, latency, and error tracking |
| `word_fts` | FTS5 virtual table for mobile search |

> `lemma_map` has been removed. There is no KLPT pre-processing step.

### Schema

**sources**
```sql
id          INTEGER PRIMARY KEY
short_name  TEXT UNIQUE          -- e.g. "Bedirxan", "Zana_Farqini"
full_citation TEXT
rank        INTEGER CHECK(rank IN (1,2,3))  -- 1=Academic, 2=Lexicon, 3=Literature
is_active   BOOLEAN DEFAULT 1
```

**raw_tokens**
```sql
id                INTEGER PRIMARY KEY AUTOINCREMENT
source_id         INTEGER REFERENCES sources(id)
page_num          INTEGER
raw_surface       TEXT    -- the OCR string before any cleaning
normalized_surface TEXT   -- after normalizer.py
full_sentence     TEXT    -- surrounding sentence context sent to AI
```

**frequency_global**
```sql
lemma           TEXT PRIMARY KEY
total_count     INTEGER NOT NULL
book_count      INTEGER NOT NULL
freq_bucket     TEXT     -- "high" | "medium" | "low" — derived after ingestion
difficulty_score REAL
```

**word_engine**
```sql
id             INTEGER PRIMARY KEY AUTOINCREMENT
temp_id        TEXT UNIQUE   -- SHA256(normalized_surface + full_sentence)
fingerprint    TEXT UNIQUE   -- SHA256(lemma + homograph_id), set during reconciliation
word           TEXT NOT NULL
pos            TEXT NOT NULL
data_json      TEXT NOT NULL -- full entry JSON string
source_id      INTEGER REFERENCES sources(id)
source_rank    INTEGER
confidence     REAL
review_status  TEXT DEFAULT 'pending'  -- 'approved' | 'pending_review' | 'rejected'
is_valid_game_word BOOLEAN DEFAULT 0
created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
```

**telemetry**
```sql
id           INTEGER PRIMARY KEY AUTOINCREMENT
timestamp    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
batch_id     TEXT
model_name   TEXT
tokens_used  INTEGER
cost_usd     REAL
error_count  INTEGER
latency_ms   REAL
needs_human_review BOOLEAN  -- true if any entry in batch had confidence < 0.7
```

**word_fts** (FTS5 virtual table)
```sql
CREATE VIRTUAL TABLE word_fts USING fts5(
  word,
  search_terms,   -- lemma + space-joined vectors
  content='word_engine',
  content_rowid='id'
);
```

### Trigger
`trg_word_engine_ai` — AFTER INSERT ON `word_engine`:  
When `review_status = 'approved'`, extract `nlp_data.vectors` from `data_json` via `json_each`, join with the `word` value, and insert into `word_fts`.

### Manual Check
- [ ] `kurdish_dict.db` created
- [ ] All 6 tables + 1 trigger present (verify with `.schema`)

---

## Phase 1 — OCR Normalization (`normalizer.py`)

**Goal:** Fix Kurdish-specific OCR corruption before any linguistic processing.

### Normalization Rules

| Rule | Example |
|---|---|
| Circumflex repair (`e/i/u` + non-alpha) | `dibę` → `dibê` |
| Dotless-i conversion | `ı` → `î` |
| Digit-after-vowel fix | `e1` → `ê` |
| Strip floating diacritics | `^ ` → removed |
| Whitespace normalization | tabs / double spaces → single space, trim |
| Punctuation separation | `word.` → `word .` |
| Arabic script detection | Prefix with `[ARABIC]` if majority chars are U+0621–U+064A |

### Test Case
```
Input:  "Ew her roj diçû dibistanê, û digot: 'Ez ẻ me.'"
Output: "Ew her roj diçû dibistanê , û digot : 'Ez ê me .'"
```

### Helper: Syllable Splitter

Add `split_syllables(word: str) -> list[str]` to this module.  
Rules for Kurmanji:
- Each vowel (`a e ê i î o u û`) anchors a syllable.
- A consonant cluster between two vowels splits after the first consonant.
- This output populates `stats.syllables` in every entry — computed locally, never sent to AI.

### Helper: Stats Block Builder

Add `build_stats(word: str) -> dict`:
```python
{
  "syllables": split_syllables(word),
  "has_circumflex": any(c in "êîû" for c in word)
}
```

### Manual Check
- [ ] Test case passes
- [ ] `split_syllables("avêtin")` returns `["a", "vê", "tin"]`

---

## Phase 2 — Raw Token Ingestion (`build_raw_tokens.py`)

**Goal:** Walk the corpus, normalize every surface form, store with sentence context. No lemmatization at this stage.

### Pipeline per File

```
Read .txt → join lines → normalize_kurdish()
    → sentence-split on [.?!] → for each sentence:
        → regex tokenize
        → for each token: insert into raw_tokens (raw_surface, normalized_surface, full_sentence, page_num, source_id)
```

### Tokenizer Regex
```python
re.findall(r'[A-Za-zêîûÉÎÛçşÇŞğĞȩḧẍ\u0621-\u064A]+', text)
```

- Skip tokens prefixed with `[ARABIC]` — deferred to a future Arabic pass.
- Store the **full sentence** alongside every token — this is what gets sent to the AI.

### Manual Check
- [ ] `raw_tokens` row count is plausible for corpus size
- [ ] Spot-check 20 rows: `normalized_surface` looks clean, `full_sentence` is intact

---

## Phase 3 — Difficulty Calibration (`dry_run.py`)

**Goal:** Tune the difficulty formula on a 100-token sample before spending AI credits.

> Frequencies at this stage are surface-form counts, not lemma counts. That is fine for calibration — the formula will be re-run post-AI with true lemma frequencies.

### Character Rarity Scores

| Score | Characters |
|---|---|
| `0.0` | `a e i n r` |
| `0.2` | `ê î û` |
| `0.5` | `q w x` |
| `1.0` | `ḧ ẍ` |

### Rarity Weight
```python
# Average per character — keeps rarity independent of word length
R = sum(scores.get(c.lower(), 0.0) for c in word) / max(len(word), 1)
```

### Difficulty Formula
```
D = (0.6 / log(freq + 2)) + (0.01 × len(word)) + (0.2 × R)
```

### Frequency Buckets (for `nlp_data.freq`)

| D range | `freq_bucket` |
|---|---|
| `freq > 500` | `"high"` |
| `50 – 500` | `"medium"` |
| `< 50` | `"low"` |

### Manual Check
- [ ] Sorted output (easiest → hardest) looks linguistically reasonable
- [ ] Adjust `0.2` coefficient or bucket thresholds if needed
- [ ] **⚠️ GATE — confirm before proceeding to Phase 4**

---

## Phase 4 — Async AI Ingestion (`ai_ingest.py`)

**Goal:** Send batches of normalized tokens with sentence context to DeepSeek, validate responses, store complete entries.

### Pydantic Schema (`schemas.py`)

```python
class MorphBlock(BaseModel):
    is_comp: bool = False
    trans: Optional[str] = Field(None, pattern="^(transitive|intransitive|ditransitive)$")

class MeaningBlock(BaseModel):
    lang: str                          # "tr" or "ku"
    definition: List[str]
    examples: List[dict]               # [{ "ku": "...", "tr": "..." }]

class WordEntry(BaseModel):
    word: str
    homograph_id: int = 1
    pos: str = Field(pattern="^(verb|noun|adj|adv|pron|prep|conj|interj|particle|aux)$")
    game_data: dict                    # difficulty filled post-AI; AI fills forbidden + clues
    nlp_data: dict                     # lemma, vectors, morph — AI fills all
    meanings: List[MeaningBlock]       # must include "tr" and "ku"
    confidence: float = Field(ge=0.0, le=1.0)
    model_version: Optional[str] = "deepseek-v3"
```

> `stats` (syllables, has_circumflex) and `game_data.difficulty` are **not sent to AI** — they are computed locally by `normalizer.py` helpers and the difficulty formula, then merged before insertion.

### System Prompt (immutable — never modify between batches)

```
You are a Kurdish (Kurmanji) lexicographer.
Input: JSON with "word" (normalized surface form) and "sentence" (its source sentence).
Output: a JSON object with these exact fields:
  - word: canonical dictionary headword / infinitive
  - homograph_id: integer, 1 unless this is a known homograph
  - pos: one of [verb, noun, adj, adv, pron, prep, conj, interj, particle, aux]
  - game_data:
      forbidden: array of 3–6 Kurdish words closely associated with this word
                 (words the player must not say when describing it)
      clues: array of 1–3 Kurdish-language description sentences usable as game clues
  - nlp_data:
      lemma: canonical lemma
      vectors: all inflected / variant forms visible in the sentence
      morph: { is_comp: bool, trans: "transitive"|"intransitive"|"ditransitive" or null }
  - meanings: array of objects, one per language ("tr" and "ku" required):
      { lang, def: [string], examples: [{ ku, tr }] }
  - confidence: float 0.0–1.0

Return only valid JSON. No markdown, no explanation.
```

### Confidence Routing

| Confidence | `review_status` | `is_valid_game_word` |
|---|---|---|
| `> 0.7` | `approved` | `1` |
| `0.5 – 0.7` | `pending_review` | `0` |
| `< 0.5` | `rejected` | `0` |
| Pydantic / JSON fail | Not inserted → `errors.log` | — |

### Entry Assembly (before INSERT)

```python
entry = ai_response  # validated WordEntry dict

# Merge locally-computed fields
entry["stats"] = build_stats(entry["word"])
entry["game_data"]["difficulty"] = compute_difficulty(entry["word"], freq)
entry["nlp_data"]["freq"] = freq_bucket(freq)

# Serialize
data_json = json.dumps(entry)
temp_id   = sha256((normalized_surface + full_sentence).encode()).hexdigest()
```

### Operational Constraints

- Batch size: **50 tokens**
- Concurrency: `asyncio` + `httpx`
- Retry: exponential backoff — 1s → 2s → 4s → … → max 60s
- Pre-batch deduplication: group tokens by `normalized_surface`, send one request per unique surface form with the best available sentence
- Telemetry row after every batch; set `needs_human_review=1` if any entry had `confidence < 0.7`

### Manual Check
- [ ] Smoke test: 1 batch against sandbox or mock
- [ ] Inspect assembled JSON — all 7 top-level keys present
- [ ] `errors.log` reviewed after first real batch

---

## Phase 5 — Reconciliation (`reconcile.py`)

**Goal:** Build `frequency_global` from verified AI lemmas, assign final fingerprints, resolve conflicts.

### Step 1 — Build True Lemma Frequencies

```sql
SELECT json_extract(data_json, '$.nlp_data.lemma') AS lemma, COUNT(*) AS total_count
FROM word_engine
WHERE review_status IN ('approved', 'pending_review')
GROUP BY lemma;
```

Insert results into `frequency_global`. Update `freq_bucket` based on thresholds from Phase 3.  
Update `nlp_data.freq` in every `data_json` row to match.

### Step 2 — Fingerprint Generation

```python
fingerprint = sha256((lemma + str(homograph_id)).encode()).hexdigest()
```

Update every `word_engine` row. Rewrite `data_json` with any updated fields.

### Step 3 — Conflict Resolution

| Scenario | Action |
|---|---|
| Same fingerprint, different source ranks | Keep highest-rank entry |
| Same fingerprint, equal source ranks | Merge `meanings` arrays; set `pending_review` |

### Step 4 — Final Auto-Approval

```sql
UPDATE word_engine
SET review_status = 'approved'
WHERE review_status = 'pending'
  AND confidence > 0.7;
```

### Manual Check
- [ ] Zero duplicate fingerprints
- [ ] `frequency_global` row count matches distinct lemmas in `word_engine`
- [ ] `pending_review` queue reviewed by a human before export

---

## Phase 6 — Export & FTS5 Sync (`export.py`)

**Goal:** Populate the FTS5 index and write `master.json` for the game client.

### FTS5 Bulk Population

```python
for row in approved_entries:
    entry = json.loads(row["data_json"])
    search_terms = entry["word"] + " " + " ".join(entry["nlp_data"]["vectors"])
    cursor.execute(
        "INSERT OR REPLACE INTO word_fts(word, search_terms) VALUES (?, ?)",
        (entry["word"], search_terms)
    )
```

### Export Query

```sql
SELECT data_json
FROM word_engine
WHERE review_status = 'approved'
  AND is_valid_game_word = 1;
```

Output: `master.json` — JSON array of complete entry objects, `indent=2`.

### Manual Check
- [ ] Entry count in `master.json` matches approved count in DB
- [ ] Spot-check 10 entries: all 7 top-level keys present, `stats` and `difficulty` populated
- [ ] FTS5 test: query an inflected form from `vectors`, confirm it resolves to the correct `word`

---

## Execution Sequence

```
Step 0   init_db.py            → kurdish_dict.db created
Step 1   normalizer.py         → module ready, test + syllable splitter verified
Step 2   build_raw_tokens.py   → raw_tokens table populated
Step 3   dry_run.py            → ⚠️  MANUAL GATE — review D scores, confirm to proceed
Step 4   ai_ingest.py          → smoke test (1 batch) → full run
Step 5   reconcile.py          → frequency_global built, fingerprints set, conflicts resolved
Step 6   export.py             → master.json + FTS5 ready
```

---

## Environment Setup

```bash
# .env.example
DEEPSEEK_API_KEY=sk-...
DB_PATH=./kurdish_dict.db
CORPUS_DIR=./corpus
```

```bash
pip install pydantic httpx python-dotenv
```

```
project/
├── corpus/                   # one .txt per page
├── init_db.py
├── normalizer.py             # normalize_kurdish() + build_stats() + split_syllables()
├── build_raw_tokens.py
├── dry_run.py
├── schemas.py
├── ai_ingest.py
├── reconcile.py
├── export.py
├── errors.log                # generated at runtime
├── master.json               # generated at Phase 6
├── kurdish_dict.db           # generated at Phase 0
└── .env
```

---

## Key Design Principles

- **No KLPT** — AI handles lemmatization with greater coverage and richer output; no OS compatibility issues
- **AI fills linguistics, local code fills game data** — `difficulty`, `stats.syllables`, `has_circumflex` are computed locally and merged before insertion; AI is not asked to compute them
- **Immutable system prompt** — enables API-side context caching, reducing cost on large runs
- **Average rarity weight** — keeps the rarity term independent of word length; no double-counting with the length term
- **Two-stage hashing** — `temp_id` at ingest time (non-blocking), `fingerprint` after reconciliation assigns final `homograph_id`
- **Source-preserving conflict resolution** — never overwrite; merge or flag; let rank decide
- **Dry-run gate** — calibrate before spending credits; the 100-token sample is your insurance policy
- **Telemetry-first** — every batch logs cost and latency; `needs_human_review` flag turns the table into a triage queue

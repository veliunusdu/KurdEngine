# KurdEngine: The Kurdish Dictionary Pipeline

KurdEngine is an advanced, AI-powered NLP pipeline designed to build a high-quality Kurdish (Kurmanji) dictionary from raw text sources (PDFs, books, and corpus files). It features a **Self-Healing** architecture that identifies foreign loanwords, replaces them with pure Kurdish synonyms, and automatically enriches those new words.

---

## 🚀 Core Pipeline Commands

### 1. Data Preparation
*   **`python pdf_to_text.py`**
    *   **Purpose**: Extracts raw text from PDFs in the `/pdfs` folder.
    *   **Output**: Clean `.txt` files in `/corpus`.
*   **`python build_raw_tokens.py`**
    *   **Purpose**: Tokenizes corpus text into unique surface forms and sentences.
    *   **Action**: Tracks "Fingerprints" to avoid re-processing the same files twice.
    *   **Outcome**: Populates the `raw_tokens` table.

### 2. AI Ingestion & Enrichment
*   **`python ai_ingest.py`**
    *   **Purpose**: The main "Brain." Sends tokens to DeepSeek-v3 to identify lemmas, definitions, and game clues.
    *   **Key Flag: `--suggestions-only`**: Processes *only* the Kurdish replacements suggested during the audit phase.
    *   **Key Flag: `--mock`**: Runs without calling the actual API (for testing).

### 3. Auditing & Linguistic Purity
*   **`python revalidate_db.py`**
    *   **Purpose**: Scans the entire approved database using a strict "Kurdish Lexicographer" AI prompt.
    *   **Action**: Deletes non-Kurdish words and suggests correct Kurdish replacements.
    *   **Outcome**: Deletes from `word_engine` and queues replacements into `raw_tokens`.
*   **`python filter_turkish.py`**
    *   **Purpose**: Fast, heuristic cleanup of Turkish words.
    *   **Key Flag: `--apply`**: Actually deletes the words (default is dry-run).
    *   **Logic**: Uses orthography (ğ, ü, ö), double consonants (dd, tt), and blacklisted roots (arkadas, karakol).

### 4. Production Export
*   **`python reconcile.py`**
    *   **Purpose**: Merges entries from different sources, calculates global frequency (High/Med/Low), and removes duplicates.
*   **`python export.py`**
    *   **Purpose**: Generates the final `master.json` used by the app.

---

## 🔄 The Self-Healing Workflow (Recommended Loop)

This is the most efficient way to maintain a pure dictionary:

1.  **Ingest New Data**: Run `python ai_ingest.py` to process raw text.
2.  **Audit the Results**: Run `python revalidate_db.py` to find any "Kurdified" foreign words the AI missed.
3.  **Heal the Gaps**: Run `python ai_ingest.py --suggestions-only` to fully build the Kurdish replacements suggested in the previous step.
4.  **Finalize**: Run `python export.py` to update your production JSON.

---

## 🛡 Linguistic Strategy (Purity Rules)

The pipeline employs a multi-layered defense to keep out Turkish and English "Kurdified" words:

*   **Layer 1: Orthographic Filters**: Blocks Turkish characters (`ğ`, `ü`, `ö`, `ı`) and illegal double consonants (`dd`, `tt`, `pp`, `bb`) that don't belong in Kurdish roots.
*   **Layer 2: Root Blacklist**: A hardcoded list of forbidden Turkish/English roots like `belediye`, `ogrenci`, `arkadas`, `hospital`, etc.
*   **Layer 3: Strict AI Audit**: The AI is instructed to reject loanwords if a well-known Kurdish equivalent exists (e.g., rejecting `kanser` in favor of `şêrpence`).
*   **Layer 4: Manual Suffix Guard**: Detects Kurdified Turkish suffixes like `-lî`, `-mek`, and `-mak`.

---

## 📊 Database Reference (SQLite)

*   **`word_engine`**: The primary dictionary table. Stores full JSON objects for each lemma.
*   **`raw_tokens`**: The ingestion queue. Stores every occurrence of a word found in the corpus.
*   **`processed_tokens`**: A high-speed tracker that ensures the AI never pays for the same word twice.
*   **`revalidated_tokens`**: Stores the results of the `revalidate_db.py` audit to prevent redundant re-scanning.

---

## ⚙️ Configuration
The system uses a `.env` file for sensitive credentials:
```env
DEEPSEEK_API_KEY=sk-...
DB_PATH=kurdish_dict.db
```

---

## ⚠️ Troubleshooting
*   **JSONDecodeError**: Usually caused by the AI returning non-JSON text. `ai_ingest.py` has built-in fuzzy parsing to recover from this.
*   **KeyboardInterrupt**: You can safely stop `ai_ingest.py` or `revalidate_db.py` at any time; they save progress after every batch.
*   **Slow ETA**: API speed is limited by DeepSeek's rate limits. The scripts use a semaphore (concurrency) to maximize throughput.

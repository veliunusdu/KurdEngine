# KurdEngine: Lemma-First Kurdish NLP Pipeline

KurdEngine is a high-performance NLP pipeline designed to transform raw Kurdish text (PDFs/Books) into a structured, dictionary-grade JSON database. It specializes in **Lemma-First architecture**, ensuring that all inflected word forms are unified under their canonical dictionary roots.

---

## 🚀 Key Features

*   **Lemma-First Mapping**: Automatically maps inflected forms (e.g., *bişkîne*) to their roots (e.g., *şikandin*).
*   **Incremental Ingestion**: Add books one by one. The system automatically skips already processed files and tokens to save API credits.
*   **Linguistic Purity**: Strictly filters out Proper Nouns (People/Places), OCR artifacts, and nonsense strings.
*   **AI-Powered Enrichment**: Uses DeepSeek-v3 to generate Kurdish definitions, clues, and difficulty scores.
*   **Vectorized Storage**: Stores all surface variants of a word in a `vectors` array for search compatibility.
*   **FTS5 Search Engine**: Built-in Full-Text Search for lightning-fast word lookups.

---

## 🛠 Project Architecture & Lifecycle

### 1. Extraction Phase (`pdf_to_text.py`)
*   **Input**: PDFs in `/pdfs`.
*   **Action**: Uses `PyMuPDF` to extract raw text and save it to `/corpus` as `.txt` files.
*   **Outcome**: Cleaned text files ready for tokenization.

### 2. Tokenization Phase (`build_raw_tokens.py`)
*   **Input**: Text files in `/corpus`.
*   **Action**: Tokenizes text into sentences and words. It creates a "Fingerprint" for every file to ensure that re-running the script doesn't duplicate data.
*   **Outcome**: Populates the `raw_tokens` table in SQLite.

### 3. AI Enrichment Phase (`ai_ingest.py`)
*   **The "Brain"**: Sends unique tokens + their source sentences to DeepSeek-v3.
*   **Lemma Discovery**: The AI identifies the dictionary root (lemma).
*   **Exclusion Logic**: If the AI detects a Proper Noun (Trump, Paris) or OCR Garbage (lbob), it returns `null` and the word is discarded.
*   **Outcome**: Validated dictionary entries stored in the `word_engine` table.

### 4. Reconciliation Phase (`reconcile.py`)
*   **Conflict Resolution**: If different books produce slightly different data for the same word, this script merges them.
*   **Frequency Calculation**: Counts total occurrences across all books to assign `high`, `medium`, or `low` frequency tags.
*   **Deduplication**: Ensures one unique entry per `Lemma + Part of Speech` combination.

### 5. Production Export (`export.py`)
*   **Final Output**: Generates `master.json`.
*   **Quality Gate**: Only exports words marked as `approved` with high confidence scores.

---

## 📥 Getting Started

### 1. Installation
```powershell
pip install -r requirements.txt
```
Create a `.env` file in the root directory:
```env
DEEPSEEK_API_KEY=your_key_here
DB_PATH=kurdish_dict.db
```

### 2. Initial Setup (First Time Only)
```powershell
python init_db.py
```

### 3. The Production Loop (Incremental)
Repeat these steps as you acquire new books:
1.  Drop PDF into `pdfs/`.
2.  Run the pipeline:
    ```powershell
    python pdf_to_text.py
    python build_raw_tokens.py
    python ai_ingest.py
    ```
3.  Refresh the dictionary:
    ```powershell
    python reconcile.py
    python export.py
    ```

---

## 📊 Technical Specifications

### Database Schema
*   **`sources`**: Tracks which books/PDFs have been processed.
*   **`raw_tokens`**: Stores every single word found in the corpus for frequency analysis.
*   **`word_engine`**: The primary storage for AI-generated dictionary entries (JSON format).
*   **`processed_tokens`**: A high-speed tracker that prevents the AI from looking at the same word twice.

### Difficulty Scoring Logic
Difficulty is calculated using a custom algorithm in `dry_run.py`:
$$D = \frac{0.8}{\ln(freq + 2)} + (0.01 \times len(word)) + (0.2 \times Rarity)$$
*   **Rarity**: Based on Kurdish-specific characters (ê, î, û, ḧ, ẍ).
*   **Frequency**: High-frequency words are automatically pushed toward a lower difficulty score.

---

## 🛡 Security & Filtering Rules
The AI System Prompt is pre-configured to reject the following:
1.  **Proper Nouns**: People, Cities, Organizations.
2.  **OCR Artifacts**: Nonsense strings like "jjj", "abob", "lksdf".
3.  **Language Check**: Any entry where `is_kurdish` is false.
4.  **Translation Guard**: Vectors must **only** contain Kurdish variants, never English translations.

import sqlite3
import os
import sys

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")

def init_db():
    print(f"Initializing database at {DB_PATH}...")
    conn = sqlite3.connect(DB_PATH)
    
    # PRAGMA settings for performance and concurrency
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    
    cursor = conn.cursor()
    
    # 1. sources
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sources (
        id INTEGER PRIMARY KEY,
        short_name TEXT UNIQUE,
        full_citation TEXT,
        rank INTEGER CHECK(rank IN (1,2,3)),
        is_active BOOLEAN DEFAULT 1
    );
    """)
    
    # 2. raw_tokens
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS raw_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id INTEGER REFERENCES sources(id),
        page_num INTEGER,
        raw_surface TEXT,
        normalized_surface TEXT,
        full_sentence TEXT
    );
    """)
    
    # 3. frequency_global
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS frequency_global (
        lemma TEXT PRIMARY KEY,
        total_count INTEGER NOT NULL,
        book_count INTEGER NOT NULL,
        freq_bucket TEXT,
        difficulty_score REAL
    );
    """)
    
    # 4. word_engine
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS word_engine (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        temp_id TEXT UNIQUE,
        fingerprint TEXT UNIQUE,
        word TEXT NOT NULL,
        pos TEXT NOT NULL,
        data_json TEXT NOT NULL,
        source_id INTEGER REFERENCES sources(id),
        source_rank INTEGER,
        confidence REAL,
        review_status TEXT DEFAULT 'pending',
        is_valid_game_word BOOLEAN DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    
    # 5. telemetry
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS telemetry (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        batch_id TEXT,
        model_name TEXT,
        tokens_used INTEGER,
        cost_usd REAL,
        error_count INTEGER,
        latency_ms REAL,
        needs_human_review BOOLEAN
    );
    """)
    
    # 6. word_fts (FTS5)
    cursor.execute("""
    CREATE VIRTUAL TABLE IF NOT EXISTS word_fts USING fts5(
        word,
        search_terms,
        content='word_engine',
        content_rowid='id'
    );
    """)
    
    # 7. trg_word_engine_ai (Trigger)
    # When review_status becomes 'approved', or on insert if already approved.
    # The roadmap says: AFTER INSERT ON word_engine
    cursor.execute("""
    CREATE TRIGGER IF NOT EXISTS trg_word_engine_ai_insert
    AFTER INSERT ON word_engine
    WHEN NEW.review_status = 'approved'
    BEGIN
        INSERT INTO word_fts(rowid, word, search_terms)
        VALUES (
            NEW.id,
            NEW.word,
            json_extract(NEW.data_json, '$.nlp_data.lemma') || ' ' || json_extract(NEW.data_json, '$.nlp_data.vectors')
        );
    END;
    """)

    cursor.execute("""
    CREATE TRIGGER IF NOT EXISTS trg_word_engine_ai_update
    AFTER UPDATE OF review_status ON word_engine
    WHEN NEW.review_status = 'approved' AND OLD.review_status != 'approved'
    BEGIN
        INSERT OR REPLACE INTO word_fts(rowid, word, search_terms)
        VALUES (
            NEW.id,
            NEW.word,
            json_extract(NEW.data_json, '$.nlp_data.lemma') || ' ' || json_extract(NEW.data_json, '$.nlp_data.vectors')
        );
    END;
    """)
    
    conn.commit()
    conn.close()
    print("Database initialization complete.")

if __name__ == "__main__":
    init_db()

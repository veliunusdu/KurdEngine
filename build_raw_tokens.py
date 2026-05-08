import sqlite3
import os
import re
import glob
from normalizer import normalize_kurdish

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")
CORPUS_DIR = os.getenv("CORPUS_DIR", "corpus")

def ingest_corpus():
    if not os.path.exists(CORPUS_DIR):
        print(f"Corpus directory not found: {CORPUS_DIR}")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    txt_files = glob.glob(os.path.join(CORPUS_DIR, "*.txt"))
    if not txt_files:
        print(f"No .txt files found in {CORPUS_DIR}")
        return
        
    total_inserted = 0
    
    for filepath in txt_files:
        filename = os.path.basename(filepath)
        source_name = os.path.splitext(filename)[0]
        
        # Ensure source exists
        cursor.execute("INSERT OR IGNORE INTO sources (short_name, rank) VALUES (?, 3)", (source_name,))
        cursor.execute("SELECT id FROM sources WHERE short_name = ?", (source_name,))
        source_row = cursor.fetchone()
        source_id = source_row[0] if source_row else None
        
        # Check if this file has already been indexed to allow adding books one-by-one
        cursor.execute("SELECT COUNT(*) FROM raw_tokens WHERE source_id = ?", (source_id,))
        if cursor.fetchone()[0] > 0:
            print(f"Skipping {filename} - already indexed.")
            continue
        
        with open(filepath, 'r', encoding='utf-8') as f:
            text = f.read()
            
        normalized_text = normalize_kurdish(text)
        
        # If the entire file is tagged as Arabic, skip.
        if normalized_text.startswith("[ARABIC]"):
            print(f"Skipping {filename} - Arabic script detected for the whole file.")
            continue
            
        sentences = re.split(r'[.?!]', normalized_text)
        
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
                
            # Regex tokenize
            tokens = re.findall(r'[A-Za-zêîûÉÎÛçşÇŞğĞȩḧẍ\u0621-\u064A]+', sentence)
            
            for token in tokens:
                # Arabic token skip check
                if re.search(r'[\u0621-\u064A]', token):
                    continue
                
                raw_surface = token
                normalized_surface = token.lower()
                
                cursor.execute("""
                INSERT INTO raw_tokens (source_id, page_num, raw_surface, normalized_surface, full_sentence)
                VALUES (?, ?, ?, ?, ?)
                """, (source_id, 1, raw_surface, normalized_surface, sentence))
                
                total_inserted += 1
                
    conn.commit()
    conn.close()
    
    print(f"Phase 2 complete. Inserted {total_inserted} tokens into raw_tokens.")

if __name__ == "__main__":
    ingest_corpus()

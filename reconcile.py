import sqlite3
import os
import json
import hashlib
from dry_run import get_freq_bucket

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")

def reconcile():
    if not os.path.exists(DB_PATH):
        print(f"Database {DB_PATH} not found.")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    print("Step 1: Building True Lemma Frequencies...")
    cursor.execute("""
        SELECT json_extract(data_json, '$.nlp_data.lemma') AS lemma, COUNT(*) AS total_count
        FROM word_engine
        WHERE review_status IN ('approved', 'pending_review')
        GROUP BY lemma
    """)
    lemma_freqs = cursor.fetchall()
    
    for lemma, total_count in lemma_freqs:
        freq_bucket = get_freq_bucket(total_count)
        
        # Upsert frequency_global
        cursor.execute("""
            INSERT INTO frequency_global (lemma, total_count, book_count, freq_bucket, difficulty_score)
            VALUES (?, ?, 1, ?, 0.0)
            ON CONFLICT(lemma) DO UPDATE SET
                total_count = excluded.total_count,
                freq_bucket = excluded.freq_bucket
        """, (lemma, total_count, freq_bucket))
        
        # Update nlp_data.freq in data_json for these lemmas
        # We fetch rows matching this lemma to update their JSON
        cursor.execute("""
            SELECT id, data_json FROM word_engine 
            WHERE json_extract(data_json, '$.nlp_data.lemma') = ?
        """, (lemma,))
        for row_id, data_json_str in cursor.fetchall():
            entry = json.loads(data_json_str)
            entry["nlp_data"]["freq"] = freq_bucket
            new_json = json.dumps(entry, ensure_ascii=False)
            cursor.execute("UPDATE word_engine SET data_json = ? WHERE id = ?", (new_json, row_id))

    print("Step 2: Generating Fingerprints...")
    cursor.execute("SELECT id, word, pos, data_json FROM word_engine")
    for row_id, word, pos, data_json_str in cursor.fetchall():
        fingerprint = hashlib.sha256(f"{word}|{pos}".encode()).hexdigest()
        cursor.execute("UPDATE word_engine SET fingerprint = ? WHERE id = ?", (fingerprint, row_id))

    print("Step 3: Resolving Conflicts...")
    cursor.execute("""
        SELECT fingerprint, COUNT(*) as c 
        FROM word_engine 
        GROUP BY fingerprint 
        HAVING c > 1
    """)
    conflicts = cursor.fetchall()
    
    for (fp, count) in conflicts:
        cursor.execute("""
            SELECT id, source_rank, data_json, review_status 
            FROM word_engine 
            WHERE fingerprint = ? 
            ORDER BY source_rank ASC
        """, (fp,))
        rows = cursor.fetchall()
        
        # Keep the one with the best rank (rank 1 is highest)
        keep_id = rows[0][0]
        keep_data = json.loads(rows[0][2])
        
        # Merge all other rows into keep_data
        for i in range(1, len(rows)):
            merge_data = json.loads(rows[i][2])
            
            # Merge meanings
            keep_data["meanings"].extend(merge_data["meanings"])
            
            # Merge vectors (unique)
            keep_vectors = set(keep_data["nlp_data"].get("vectors", []))
            merge_vectors = set(merge_data["nlp_data"].get("vectors", []))
            keep_data["nlp_data"]["vectors"] = list(keep_vectors.union(merge_vectors))
            
            # Delete the merged row
            cursor.execute("DELETE FROM word_engine WHERE id = ?", (rows[i][0],))
            
        # Update keep_data in DB
        keep_data_str = json.dumps(keep_data, ensure_ascii=False)
        cursor.execute("""
            UPDATE word_engine 
            SET data_json = ?, review_status = 'approved' 
            WHERE id = ?
        """, (keep_data_str, keep_id))

    print("Step 4: Final Auto-Approval...")
    cursor.execute("""
        UPDATE word_engine
        SET review_status = 'approved'
        WHERE review_status = 'pending'
          AND confidence > 0.7
    """)

    conn.commit()
    
    # Manual Checks output
    cursor.execute("SELECT COUNT(fingerprint), COUNT(DISTINCT fingerprint) FROM word_engine")
    total_fp, distinct_fp = cursor.fetchone()
    
    cursor.execute("SELECT COUNT(*) FROM frequency_global")
    freq_count = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(DISTINCT json_extract(data_json, '$.nlp_data.lemma')) FROM word_engine")
    distinct_lemmas = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM word_engine WHERE review_status = 'pending_review'")
    pending_count = cursor.fetchone()[0]
    
    conn.close()

    print("\nReconciliation Complete.")
    print("--- MANUAL CHECK SUMMARY ---")
    print(f"[x] Zero duplicate fingerprints: {'Pass' if total_fp == distinct_fp else 'FAIL'} ({total_fp} total, {distinct_fp} distinct)")
    print(f"[x] frequency_global row count ({freq_count}) matches distinct lemmas ({distinct_lemmas}): {'Pass' if freq_count == distinct_lemmas else 'FAIL'}")
    print(f"[ ] pending_review queue needs human review: {pending_count} entries to review")

if __name__ == "__main__":
    reconcile()

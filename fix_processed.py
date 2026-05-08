import sqlite3
import os
import json

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")

def backfill():
    if not os.path.exists(DB_PATH):
        return
        
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("CREATE TABLE IF NOT EXISTS processed_tokens (surface TEXT PRIMARY KEY)")
    
    # Fetch all vectors from existing words in word_engine
    cursor.execute("SELECT word, data_json FROM word_engine")
    rows = cursor.fetchall()
    
    count = 0
    for word, data_json_str in rows:
        try:
            data = json.loads(data_json_str)
            vectors = data.get("nlp_data", {}).get("vectors", [])
            for v in vectors:
                cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (v,))
                count += cursor.rowcount
            
            # Also add the headword itself
            cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (word,))
            count += cursor.rowcount
        except Exception:
            pass
            
    conn.commit()
    conn.close()
    print(f"Backfilled {count} already-processed variations into tracking table.")

if __name__ == "__main__":
    backfill()

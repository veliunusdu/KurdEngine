import sqlite3
import os
import json

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")

def export():
    if not os.path.exists(DB_PATH):
        print(f"Database {DB_PATH} not found.")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Drop and recreate word_fts without the content='word_engine' clause
    # to fix the SQLite error (no such column: T.search_terms).
    # Since this FTS index will be exported, it's better to be standalone.
    cursor.execute("DROP TABLE IF EXISTS word_fts;")
    cursor.execute("CREATE VIRTUAL TABLE word_fts USING fts5(word, search_terms);")

    print("Step 1: FTS5 Bulk Population...")
    cursor.execute("""
        SELECT data_json
        FROM word_engine
        WHERE review_status = 'approved'
          AND is_valid_game_word = 1
    """)
    approved_entries = cursor.fetchall()

    for row in approved_entries:
        entry = json.loads(row[0])
        # search_terms = word + lemma + space-joined vectors
        vectors = entry.get("nlp_data", {}).get("vectors", [])
        lemma = entry.get("nlp_data", {}).get("lemma", "")
        # Filter None/empty from vectors and join
        terms_list = [lemma] + vectors
        search_terms = entry["word"] + " " + " ".join([t for t in terms_list if t])
        
        cursor.execute(
            "INSERT OR REPLACE INTO word_fts(word, search_terms) VALUES (?, ?)",
            (entry["word"], search_terms)
        )

    print("Step 2: Exporting master.json...")
    export_list = []
    for row in approved_entries:
        entry = json.loads(row[0])
        export_list.append(entry)
        
    with open("master.json", "w", encoding="utf-8") as f:
        json.dump(export_list, f, indent=2, ensure_ascii=False)
        
    print(f"Export Complete. Written {len(export_list)} entries to master.json")
    
    # FTS5 Test
    cursor.execute("SELECT word FROM word_fts WHERE search_terms MATCH 'dewlemend'")
    test_res = cursor.fetchall()
    print(f"FTS5 Test for 'dewlemend': {test_res}")

    conn.commit()
    conn.close()

if __name__ == "__main__":
    export()

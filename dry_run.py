import sqlite3
import os
import math

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")

RARITY_SCORES = {
    'a': 0.0, 'e': 0.0, 'i': 0.0, 'n': 0.0, 'r': 0.0,
    'ê': 0.2, 'î': 0.2, 'û': 0.2, 'w': 0.2,
    'q': 0.5, 'x': 0.5,
    'ḧ': 1.0, 'ẍ': 1.0
}

def calculate_rarity(word: str) -> float:
    return sum(RARITY_SCORES.get(c.lower(), 0.0) for c in word) / max(len(word), 1)

def calculate_difficulty(word: str, freq: int) -> float:
    R = calculate_rarity(word)
    # Increased frequency weight from 0.6 to 0.8 to ensure common words are easier
    D = (0.8 / math.log(freq + 2)) + (0.01 * len(word)) + (0.2 * R)
    return D

def get_freq_bucket(freq: int) -> str:
    if freq > 500:
        return "high"
    elif freq >= 50:
        return "medium"
    else:
        return "low"

def run_dry_run():
    if not os.path.exists(DB_PATH):
        print(f"Database {DB_PATH} not found.")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Get surface-form frequencies from raw_tokens
    # We use normalized_surface since we don't have lemmas yet
    cursor.execute("""
        SELECT normalized_surface, COUNT(*) as freq 
        FROM raw_tokens 
        GROUP BY normalized_surface 
        ORDER BY RANDOM() 
        LIMIT 100
    """)
    
    rows = cursor.fetchall()
    
    if not rows:
        print("No tokens found in raw_tokens.")
        return

    results = []
    for word, freq in rows:
        r = calculate_rarity(word)
        d = calculate_difficulty(word, freq)
        bucket = get_freq_bucket(freq)
        results.append({
            'word': word,
            'freq': freq,
            'bucket': bucket,
            'R': r,
            'D': d
        })
        
    # Sort by Difficulty (easiest to hardest)
    results.sort(key=lambda x: x['D'])
    
    print(f"{'Word':<20} | {'Freq':<5} | {'Bucket':<8} | {'Rarity':<8} | {'Difficulty':<10}")
    print("-" * 65)
    for res in results:
        print(f"{res['word']:<20} | {res['freq']:<5} | {res['bucket']:<8} | {res['R']:<8.4f} | {res['D']:<10.4f}")
        
    print("-" * 65)
    print("MANUAL CHECK REQUIRED:")
    print("1. Sorted output (easiest -> hardest) looks linguistically reasonable.")
    print("2. Adjust 0.2 coefficient or bucket thresholds if needed.")
    print("3. GATE - Confirm with user before proceeding to Phase 4 (AI Ingestion).")

if __name__ == "__main__":
    run_dry_run()

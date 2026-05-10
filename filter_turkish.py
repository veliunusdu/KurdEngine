import sqlite3
import json
import os
import argparse
from datetime import datetime

DB_PATH = "kurdish_dict.db"
MASTER_JSON_PATH = "master.json"

# Turkish indicators
TURKISH_CHARS = "ğüöı"
# Disabling suffix check to avoid false positives in Kurdish (e.g. êmîş, Kurmancî)
# However, we can add very specific Turkish-like ones that are Kurdified
KURDIFIED_TURKISH_SUFFIXES = ["lî", "lû", "cî", "çî"] # e.g. anlamlî, sîzlî, yolcî
# Note: cî/çî are also Kurdish suffixes, so we must be careful.
# 'anlamlî' is a good target.

def is_suspicious_double_consonant(word):
    import re
    # Double consonants that are very rare in Kurdish roots but common in English/Turkish
    # We exclude common loans like maddî, muddet, etc.
    word = word.lower()
    if word in ["maddî", "madde", "muddet", "cadde", "hiddet", "şiddet"]:
        return False
    
    if re.search(r'(dd|tt|pp|bb|gg)', word):
        return True
        
    # 'kk' is often valid in compound verbs like 'yekkirin'
    if 'kk' in word and 'kkir' not in word:
        return True
        
    return False

def find_turkish_words():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Get all words from word_engine
    cursor.execute("SELECT id, word, data_json FROM word_engine")
    rows = cursor.fetchall()
    
    turkish_entries = []
    
    for row_id, word, data_json in rows:
        word_lower = word.lower()
        # Skip words that contain Kurdish-only characters
        if any(c in "qwx" for c in word_lower):
            continue
            
        is_turkish = False
        reason = ""
        
        # Check for Turkish-only characters
        for char in TURKISH_CHARS:
            if char in word_lower:
                is_turkish = True
                reason = f"Contains Turkish-only character '{char}'"
                break
        
        # Check for suspicious double consonants (likely English/Turkish)
        if not is_turkish and is_suspicious_double_consonant(word_lower):
            is_turkish = True
            reason = "Suspicious double consonant (likely English/Turkish)"

        # Check for specific Kurdified Turkish roots (e.g. anlamlî)
        if not is_turkish:
            # 4. Turkish-like specific roots (the 'anlamlî' case)
            # Use roots that are highly unlikely to be parts of valid Kurdish words
            turkish_roots = [
                "anlam", "yolcu", "onem", "isçi", "ogrenc", "ayakkab", "arkadas", "bakmak",
                "karakol", "hastane", "postane", "belediye", "meydan", "kitaplık",
                "arkadaş", "öğrenci", "öğretmen", "başkan", "devlet", "kanun"
            ]
            for root in turkish_roots:
                if root in word_lower:
                    is_turkish = True
                    reason = f"Contains likely Turkish root '{root}'"
                    break

        # Check for common Turkish function words and infinitives
        if not is_turkish:
            turkish_func_words = [
                "evet", "hayir", "degil", "belki", "henuz", "aslında", "tabii",
                "herhalde", "mesela", "yani", "zaten", "çünkü", "veya", "yahut"
            ]
            if word_lower in turkish_func_words:
                is_turkish = True
                reason = "Common Turkish function word"
            
            # Turkish infinitives Kurdified (usually 6+ chars)
            if (word_lower.endswith("mek") or word_lower.endswith("mak")) and len(word_lower) >= 6:
                # Exclude valid Kurdish words ending in -ek (indefinite article)
                kurdish_ek_exceptions = ["komek", "demek", "xemak", "pîmek", "şîmek", "lomek"]
                if word_lower not in kurdish_ek_exceptions:
                    is_turkish = True
                    reason = "Turkish infinitive ending (-mek/-mak)"
        
        if is_turkish:
            turkish_entries.append({
                "id": row_id,
                "word": word,
                "reason": reason
            })
            
    conn.close()
    return turkish_entries

def cleanup(apply=False):
    turkish_entries = find_turkish_words()
    
    if not turkish_entries:
        print("No Turkish words found based on the filters.")
        return

    print(f"Found {len(turkish_entries)} likely Turkish words.")
    
    if not apply:
        print("\nDRY RUN - The following words would be deleted:")
        for entry in turkish_entries[:50]: # Show first 50
            print(f"  - {entry['word']} ({entry['reason']})")
        if len(turkish_entries) > 50:
            print(f"  ... and {len(turkish_entries) - 50} more.")
        print("\nRun with --apply to actually delete them.")
        return

    print("\nAPPLYING CLEANUP...")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    deleted_count = 0
    for entry in turkish_entries:
        # 1. Delete from word_engine
        cursor.execute("DELETE FROM word_engine WHERE id = ?", (entry["id"],))
        
        # 2. Add to processed_tokens to prevent re-ingestion
        # We need the surface form, but usually word is the lemma. 
        # In this pipeline, ai_ingest marks the surface as processed already.
        # But if we manually delete from word_engine, we should make sure the surface is in processed_tokens.
        # The 'word' here is the lemma. 
        cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (entry["word"],))
        
        deleted_count += 1
        
    conn.commit()
    print(f"Deleted {deleted_count} entries from database.")
    
    # 3. Re-export master.json
    try:
        cursor.execute("SELECT data_json FROM word_engine WHERE review_status = 'approved' AND is_valid_game_word = 1")
        all_approved = [json.loads(r[0]) for r in cursor.fetchall()]
        with open(MASTER_JSON_PATH, "w", encoding="utf-8") as f:
            json.dump(all_approved, f, indent=2, ensure_ascii=False)
        print(f"Updated {MASTER_JSON_PATH} with {len(all_approved)} entries.")
    except Exception as e:
        print(f"Failed to update master.json: {e}")
        
    conn.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Cleanup Turkish words from the database.")
    parser.add_argument("--apply", action="store_true", help="Actually perform the deletion.")
    args = parser.parse_args()
    
    cleanup(apply=args.apply)

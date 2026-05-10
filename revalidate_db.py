import sqlite3
import os
import json
import asyncio
import httpx
import hashlib
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
BATCH_SIZE = 50

# Reuse the strict prompt from ai_ingest.py
SYSTEM_PROMPT = """You are a Kurdish (Kurmanji) lexicographer.
Input: JSON with "word" (normalized surface form).
Output: a JSON object with these exact fields:
  - is_kurdish: boolean. Set to true ONLY if the word is a valid Kurdish (Kurmanji) word or a common loanword fully integrated into Kurdish.
  - reason: short string explaining why (especially if false)
  - equivalents: list of 1-3 valid Kurmanji synonyms or correct translations if the word is non-Kurdish (e.g., if 'kanser' is input, return ['pençêr', 'şêrpence']).

Strict Linguistic Filtering: "As a Kurdish (Kurmanji) lexicographer, you MUST be extremely strict. If a word is clearly a Turkish or English word that has been slightly modified (e.g., 'kîdded' for 'kidded', 'anlamlî' for 'anlamlı', 'karakol' for 'police station'), you MUST set 'is_kurdish' to false. Even if the word is commonly used as a slang or loanword, if it is not a core part of the Kurmanji vocabulary or has a well-known Kurdish equivalent (e.g., 'karakol' -> 'qereqol', 'belediye' -> 'şaredarî'), mark it as false. We want a pure Kurdish dictionary."
"""

async def call_deepseek(word, client, semaphore):
    if not DEEPSEEK_API_KEY:
        return {"is_kurdish": True, "reason": "No API Key (Mock)"}
    
    async with semaphore:
        for attempt in range(3):
            try:
                response = await client.post(
                    "https://api.deepseek.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                    json={
                        "model": "deepseek-chat",
                        "messages": [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": f"Word: {word}"}
                        ],
                        "response_format": {"type": "json_object"}
                    },
                    timeout=20.0
                )
                response.raise_for_status()
                res_json = response.json()
                choice = res_json.get("choices", [{}])[0].get("message", {}).get("content", "null")
                return json.loads(choice)
            except Exception as e:
                if attempt < 2:
                    await asyncio.sleep((attempt + 1) * 2)
                    continue
                return None

async def revalidate_all(skip_qwx=True):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS revalidated_tokens (word TEXT PRIMARY KEY, is_kurdish INTEGER, reason TEXT)")
    
    query = "SELECT id, word FROM word_engine WHERE word NOT IN (SELECT word FROM revalidated_tokens)"
    cursor.execute(query)
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        print("All words have been revalidated.")
        return

    total_to_process = len(rows)
    print(f"Starting revalidation of {total_to_process} words...")
    
    session_start_time = datetime.now()
    total_deleted = 0
    total_scanned = 0
    
    semaphore = asyncio.Semaphore(20)
    async with httpx.AsyncClient() as client:
        for i in range(0, len(rows), BATCH_SIZE):
            batch = rows[i:i+BATCH_SIZE]
            tasks = []
            
            for row_id, word in batch:
                if skip_qwx and any(c in "qwxQWX" for c in word):
                    # Auto-approve words with qwx
                    tasks.append((row_id, word, asyncio.sleep(0, result={"is_kurdish": True, "reason": "Contains qwx"})))
                else:
                    tasks.append((row_id, word, call_deepseek(word, client, semaphore)))

            results = await asyncio.gather(*(t[2] for t in tasks))
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            # Ensure AI_SUGGESTION source exists
            cursor.execute("INSERT OR IGNORE INTO sources (short_name, rank) VALUES ('AI_SUGGESTION', 3)")
            cursor.execute("SELECT id FROM sources WHERE short_name = 'AI_SUGGESTION'")
            suggestion_source_id = cursor.fetchone()[0]

            batch_deleted = 0
            batch_approved = 0
            batch_suggestions = 0
            
            for j, result in enumerate(results):
                row_id, word, _ = tasks[j]
                total_scanned += 1
                if not result:
                    continue
                
                is_kurdish = result.get("is_kurdish", True)
                reason = result.get("reason", "")
                equivalents = result.get("equivalents", [])
                
                cursor.execute("INSERT OR IGNORE INTO revalidated_tokens (word, is_kurdish, reason) VALUES (?, ?, ?)", 
                               (word, 1 if is_kurdish else 0, reason))
                
                if not is_kurdish:
                    print(f"  [REJECTED] '{word}': {reason}")
                    if equivalents:
                        print(f"    -> Suggestions: {', '.join(equivalents)}")
                        for eq in equivalents:
                            # Insert into raw_tokens so ai_ingest.py can pick it up
                            # We check if it's already in processed_tokens or raw_tokens to avoid duplicates
                            cursor.execute("SELECT 1 FROM processed_tokens WHERE surface = ?", (eq.lower(),))
                            if not cursor.fetchone():
                                cursor.execute("""
                                    INSERT INTO raw_tokens (source_id, page_num, raw_surface, normalized_surface, full_sentence)
                                    VALUES (?, 1, ?, ?, ?)
                                """, (suggestion_source_id, eq, eq.lower(), f"Linguistic suggestion for '{word}'"))
                                batch_suggestions += 1

                    cursor.execute("DELETE FROM word_engine WHERE id = ?", (row_id,))
                    batch_deleted += 1
                    total_deleted += 1
                else:
                    batch_approved += 1
            
            conn.commit()
            conn.close()
            
            elapsed = (datetime.now() - session_start_time).total_seconds()
            speed = int((total_scanned / elapsed) * 60) if elapsed > 0 else 0
            remaining = total_to_process - total_scanned
            eta_m = (remaining / (speed / 60)) / 60 if speed > 0 else 0
            
            print("-" * 60)
            print(f"BATCH {i//BATCH_SIZE + 1} SUMMARY")
            print(f"  Scanned:     {total_scanned}/{total_to_process} ({ (total_scanned/total_to_process)*100:.1f}%)")
            print(f"  Batch:       {batch_approved} Approved | {batch_deleted} Rejected | {batch_suggestions} New Suggestions")
            print(f"  Session:     Total Rejected: {total_deleted}")
            print(f"  Performance: {speed} WPM | ETA: {int(eta_m // 60)}h {int(eta_m % 60)}m")
            print("-" * 60)
            await asyncio.sleep(0.5)

    # Export final master.json
    print("\nRevalidation complete. Updating master.json...")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT data_json FROM word_engine WHERE review_status = 'approved' AND is_valid_game_word = 1")
    all_approved = [json.loads(r[0]) for r in cursor.fetchall()]
    with open("master.json", "w", encoding="utf-8") as f:
        json.dump(all_approved, f, indent=2, ensure_ascii=False)
    conn.close()
    print(f"Updated master.json with {len(all_approved)} entries.")

if __name__ == "__main__":
    asyncio.run(revalidate_all(skip_qwx=True))

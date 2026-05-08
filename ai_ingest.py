import sqlite3
import os
import json
import hashlib
import asyncio
import httpx
from datetime import datetime
from dotenv import load_dotenv

from schemas import WordEntry
from normalizer import build_stats
from dry_run import calculate_difficulty, get_freq_bucket

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
BATCH_SIZE = 50

SYSTEM_PROMPT = """You are a Kurdish (Kurmanji) lexicographer.
Input: JSON with "word" (normalized surface form) and "sentence" (its source sentence).
Output: a JSON object with these exact fields:
  - word: The primary dictionary lemma (e.g., 'şikandin' instead of 'bişkîne'). Use singular for nouns, infinitive for verbs.
  - is_kurdish: boolean. Set to false if the word is an OCR artifact (e.g., 'lbob', 'abob', 'jjj'), a nonsensical string, or a foreign word not used in Kurdish.
  - homograph_id: integer, 1 unless this is a known homograph
  - pos: one of [verb, noun, adj, adv, pron, prep, conj, interj, particle, aux]
  - game_data:
      forbidden: list of 5 Kurdish words related to the concept (NO ENGLISH)
      clues: list of 2 Kurdish sentences describing the word (NO ENGLISH)
  - nlp_data:
      lemma: The same canonical lemma as the 'word' field. Prefer common Kurmanji spelling (e.g., 'şikandin' over 'şkandin').
      vectors: list of other Kurdish inflections or spelling variations (NO ENGLISH)
      morph: { is_comp: bool, trans: one of [transitive, intransitive, ditransitive] or null }
  - meanings: array of objects, one per language ("tr" and "ku" required):
      { lang, def: [string], examples: [{ ku, tr }] }
  - confidence: float 0.0-1.0

Constraint: "The primary word field MUST always be the dictionary lemma (infinitive form for verbs, singular for nouns). If the input token is an inflected form (e.g., 'bişkîne'), identify its root (e.g., 'şikandin') and use that root as the word and lemma keys. Place the original inflected form inside the vectors list."

Exclusion Rule: "DO NOT process proper nouns. If the token is a name of a person (e.g., Trump, Barzani), a place (e.g., Hewlêr, Paris, USA), a brand, or a specific organization, you MUST return the JSON string 'null' instead of an object. We only want general dictionary vocabulary."

Linguistic Requirement: "The output MUST be in Kurdish (Kurmanji) for the word, lemma, clues, and Kurdish definition fields. No English translations should appear in the Kurdish fields. Use Latin script only."
"""

async def call_deepseek_mock(token, sentence):
    """Mock API call for testing without spending credits."""
    await asyncio.sleep(0.1) # simulate latency
    
    return {
        "word": token,
        "is_kurdish": True,
        "homograph_id": 1,
        "pos": "verb" if token.endswith("in") else "noun",
        "game_data": {
            "forbidden": ["test1", "test2", "test3", "test4", "test5"],
            "clues": [f"Clue 1 for {token}", f"Clue 2 for {token}"]
        },
        "nlp_data": {
            "lemma": token,
            "detected_form": token,
            "vectors": [token, f"b{token}"],
            "morph": {
                "is_comp": False,
                "trans": "transitive" if token.endswith("in") else None
            }
        },
        "meanings": [
            {"lang": "ku", "def": [f"Wateya {token}"], "examples": [{"ku": sentence, "tr": f"{token} in Turkish"}]},
            {"lang": "tr", "def": [f"{token} Türkçe anlamı"], "examples": [{"ku": sentence, "tr": f"{token} in Turkish"}]}
        ],
        "confidence": 0.85
    }

async def call_deepseek(token, sentence, client):
    """Real API call to DeepSeek."""
    if not DEEPSEEK_API_KEY:
        return await call_deepseek_mock(token, sentence)
        
    try:
        response = await client.post(
            "https://api.deepseek.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
            json={
                "model": "deepseek-chat",
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Token: {token}\nContext: {sentence}"}
                ],
                "response_format": {"type": "json_object"}
            },
            timeout=30.0
        )
        response.raise_for_status()
        res_json = response.json()
        
        # DeepSeek returns the object inside 'choices'
        choice = res_json.get("choices", [{}])[0].get("message", {}).get("content", "null")
        
        if choice.strip() == "null":
            return "SKIP_PROPER_NOUN"
            
        return json.loads(choice)
    except Exception as e:
        with open("errors.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now()}] API Error for {token}: {str(e)}\n")
        return None

async def process_all(mock_mode=False):
    # --- Progress Tracking ---
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS processed_tokens (surface TEXT PRIMARY KEY)")
    
    # Count total unique tokens that haven't been processed yet
    cursor.execute("""
        SELECT COUNT(DISTINCT normalized_surface) 
        FROM raw_tokens 
        WHERE normalized_surface NOT IN (SELECT surface FROM processed_tokens)
    """)
    total_to_process = cursor.fetchone()[0]
    conn.close()
    
    processed_so_far = 0
    if total_to_process == 0:
        print("No new tokens to process.")
        return

    print(f"Starting ingestion: {total_to_process} unique tokens found.")

    async with httpx.AsyncClient() as client:
        while True:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            # Fetch a batch of tokens that haven't been processed yet.
            cursor.execute(f"""
                SELECT normalized_surface, MAX(full_sentence), MAX(source_id), COUNT(*) as freq
                FROM raw_tokens
                WHERE normalized_surface NOT IN (SELECT surface FROM processed_tokens)
                GROUP BY normalized_surface
                LIMIT {BATCH_SIZE}
            """)
            rows = cursor.fetchall()
            conn.close()
            
            if not rows:
                print("Processing complete. No more tokens found.")
                break
            
            batch_id = datetime.now().strftime("%Y%m%d%H%M%S")
            start_time = datetime.now()
            
            # Progress calculation
            processed_so_far += len(rows)
            percentage = (processed_so_far / total_to_process) * 100
            
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Processing batch of {len(rows)} tokens... ({percentage:.1f}% complete)")
            
            errors = 0
            needs_review = False
            
            tasks = []
            for row in rows:
                token, sentence, source_id, freq = row
                # Double check temp_id just in case
                temp_id = hashlib.sha256((token + sentence).encode()).hexdigest()
                
                if mock_mode:
                    task = call_deepseek_mock(token, sentence)
                else:
                    task = call_deepseek(token, sentence, client)
                tasks.append((token, sentence, source_id, freq, temp_id, task))
            
            results = await asyncio.gather(*(t[5] for t in tasks))
            
            # Re-open connection for bulk insert
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            processed_count = 0
            for i, result in enumerate(results):
                token, sentence, source_id, freq, temp_id, _ = tasks[i]
                
                if result == "SKIP_PROPER_NOUN":
                    # Mark as processed so we don't try again, but don't save
                    cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                    continue

                if not result:
                    errors += 1
                    continue
                
                # If we got a valid dict, it's definitely processed
                cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                    
                try:
                    # Enforce Lemma-First mapping: AI returns 'word' and 'nlp_data.lemma' as the same canonical root
                    ai_lemma = result.get("nlp_data", {}).get("lemma", result.get("word"))
                    result["word"] = ai_lemma
                    
                    if "nlp_data" not in result:
                        result["nlp_data"] = {}
                    result["nlp_data"]["detected_form"] = token
                    
                    # Ensure the original token is in vectors if not already there
                    if "vectors" not in result["nlp_data"]:
                        result["nlp_data"]["vectors"] = []
                    if token not in result["nlp_data"]["vectors"]:
                        result["nlp_data"]["vectors"].append(token)
                    
                    # Validate with Pydantic
                    validated = WordEntry(**result)
                    entry = validated.model_dump(by_alias=True)
                    
                    # Post-AI metadata
                    entry["stats"] = build_stats(token) 
                    entry["game_data"]["difficulty"] = calculate_difficulty(token, freq)
                    entry["nlp_data"]["freq"] = get_freq_bucket(freq)
                    
                    confidence = entry.get("confidence", 0.0)
                    is_kurdish = entry.get("is_kurdish", True)
                    if not is_kurdish:
                        # Mark as processed in the tracker but do NOT save to dictionary
                        cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                        continue

                    # Determine review status based on confidence
                    if confidence > 0.7:
                        review_status = "approved"
                        is_valid_game = 1
                    elif confidence >= 0.5:
                        review_status = "pending_review"
                        is_valid_game = 0
                    else:
                        review_status = "rejected"
                        is_valid_game = 0

                    data_json_str = json.dumps(entry, ensure_ascii=False)

                    # Fingerprint is now based on Lemma + POS to avoid duplicate entries for the same root
                    fingerprint = hashlib.sha256(f"{entry['word']}|{entry['pos']}".encode()).hexdigest()

                    cursor.execute("""
                        INSERT OR IGNORE INTO word_engine 
                        (temp_id, fingerprint, word, pos, data_json, source_id, source_rank, confidence, review_status, is_valid_game_word)
                        VALUES (?, ?, ?, ?, ?, ?, 3, ?, ?, ?)
                    """, (temp_id, fingerprint, entry["word"], entry["pos"], data_json_str, source_id, confidence, review_status, is_valid_game))
                    
                    # Mark this surface form as processed
                    cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                    
                    if cursor.rowcount > 0:
                        processed_count += 1
                        
                except Exception as e:
                    errors += 1
                    with open("errors.log", "a", encoding="utf-8") as f:
                        f.write(f"[{datetime.now()}] Validation/DB Error for {token}: {str(e)}\n")
            
            latency_ms = (datetime.now() - start_time).total_seconds() * 1000
            cursor.execute("""
                INSERT INTO telemetry (batch_id, model_name, tokens_used, cost_usd, error_count, latency_ms, needs_human_review)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (batch_id, "mock" if mock_mode else "deepseek-chat", 0, 0.0, errors, latency_ms, needs_review))
            
            conn.commit()
            conn.close()
            
            print(f"Batch {batch_id} complete. Inserted {processed_count} entries. Errors: {errors}")
            
            # --- LIVE EXPORT ---
            # Update master.json automatically so the user can see progress
            try:
                conn = sqlite3.connect(DB_PATH)
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT data_json FROM word_engine 
                    WHERE review_status = 'approved' AND is_valid_game_word = 1
                """)
                all_approved = [json.loads(r[0]) for r in cursor.fetchall()]
                with open("master.json", "w", encoding="utf-8") as f:
                    json.dump(all_approved, f, indent=2, ensure_ascii=False)
                conn.close()
                print(f"Live Export: master.json updated with {len(all_approved)} approved words.")
            except Exception as e:
                print(f"Live Export failed: {e}")
            
            # Small cooldown to prevent loop spinning if errors are frequent
            await asyncio.sleep(1)

if __name__ == "__main__":
    # Set mock_mode=False to use your real API key
    asyncio.run(process_all(mock_mode=False))

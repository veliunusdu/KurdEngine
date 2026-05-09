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
  - pos: one of [verb, noun, adj, adv, pron, prep, conj, interj, particle, aux, num]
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

Linguistic Requirement: "The output MUST be in Kurdish (Kurmanji) for the word, lemma, clues, and Kurdish definition fields. No English translations should appear in the Kurdish fields. Use Latin script only. YOU MUST PROVIDE ALL FIELDS IN THE JSON. DO NOT LEAVE POS OR MORPH AS NULL. If unsure of POS, use 'noun'."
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

async def call_deepseek(token, sentence, client, semaphore):
    """Real API call to DeepSeek with retry logic."""
    if not DEEPSEEK_API_KEY:
        return await call_deepseek_mock(token, sentence)
    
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
                            {"role": "user", "content": f"Token: {token}\nContext: {sentence}"}
                        ],
                        "response_format": {"type": "json_object"}
                    },
                    timeout=30.0
                )
                response.raise_for_status()
                res_json = response.json()
                
                choice = res_json.get("choices", [{}])[0].get("message", {}).get("content", "null")
                if choice.strip() == "null":
                    return "SKIP_PROPER_NOUN"
                return json.loads(choice)
                
            except httpx.HTTPStatusError as e:
                if e.response.status_code in [429, 503] and attempt < 2:
                    wait_time = (attempt + 1) * 5
                    print(f"  [Retry {attempt+1}] API {e.response.status_code} for '{token}'. Waiting {wait_time}s...")
                    await asyncio.sleep(wait_time)
                    continue
                else:
                    with open("errors.log", "a", encoding="utf-8") as f:
                        f.write(f"[{datetime.now()}] API Error {e.response.status_code} for {token}: {str(e)}\n")
                    return None
            except Exception as e:
                if attempt < 2:
                    wait_time = (attempt + 1) * 2
                    await asyncio.sleep(wait_time)
                    continue
                error_msg = str(e) or type(e).__name__
                with open("errors.log", "a", encoding="utf-8") as f:
                    f.write(f"[{datetime.now()}] API Error for {token}: {error_msg}\n")
                return None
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
    total_remaining_at_start = cursor.fetchone()[0]
    
    # Get initial approved count from DB
    cursor.execute("SELECT COUNT(*) FROM word_engine WHERE review_status = 'approved'")
    total_approved = cursor.fetchone()[0]

    processed_in_session = 0
    total_errors = 0
    total_proper_nouns = 0
    total_cost_usd = 0.0
    batch_counter = 0

    if total_remaining_at_start == 0:
        print("No new tokens to process.")
        conn.close()
        return

    session_start_time = datetime.now()
    print(f"Starting ingestion session: {total_remaining_at_start} unique tokens remaining.")

    # Initialize models
    if DEEPSEEK_API_KEY:
        print("Using DeepSeek as provider.")
    else:
        print("No API keys found. Running in MOCK mode.")

    semaphore = asyncio.Semaphore(15) # Increased concurrency for health
    async with httpx.AsyncClient() as client:
        while True:
            # Fetch a batch of tokens
            cursor.execute(f"""
                SELECT normalized_surface, MAX(full_sentence), MAX(source_id), COUNT(*) as freq
                FROM raw_tokens
                WHERE normalized_surface NOT IN (SELECT surface FROM processed_tokens)
                GROUP BY normalized_surface
                LIMIT {BATCH_SIZE}
            """)
            rows = cursor.fetchall()
            
            if not rows:
                print("Processing complete. No more tokens found.")
                break
            
            batch_id = datetime.now().strftime("%Y%m%d%H%M%S")
            batch_start_time = datetime.now()
            batch_counter += 1
            
            # Junk Filtering (Pre-API)
            tasks = []
            junk_skipped = 0
            for row in rows:
                token, sentence, source_id, freq = row
                
                # Health Check: Obvious junk or too short
                is_junk = (
                    len(token) < 2 or 
                    token.lower() in ["www", "http", "https"] or
                    all(c in "0123456789. -_îî" for c in token)
                )
                
                if is_junk:
                    cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                    junk_skipped += 1
                    continue

                temp_id = hashlib.sha256((token + sentence).encode()).hexdigest()
                
                if mock_mode:
                    task = call_deepseek_mock(token, sentence)
                else:
                    task = call_deepseek(token, sentence, client, semaphore)
                tasks.append((token, sentence, source_id, freq, temp_id, task))
            
            if tasks:
                results = await asyncio.gather(*(t[5] for t in tasks))
            else:
                results = []
            
            processed_count = 0
            batch_confidences = []
            errors = 0
            proper_nouns_in_batch = 0
            last_word_added = "---"

            for i, result in enumerate(results):
                token, sentence, source_id, freq, temp_id, _ = tasks[i]
                
                if result == "SKIP_PROPER_NOUN":
                    proper_nouns_in_batch += 1
                    total_proper_nouns += 1
                    cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                    continue

                if not result:
                    errors += 1
                    total_errors += 1
                    continue
                
                cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                total_cost_usd += 0.0002
                    
                try:
                    nlp_data = result.get("nlp_data") or {}
                    ai_lemma = nlp_data.get("lemma") or result.get("word")
                    result["word"] = ai_lemma
                    
                    if "nlp_data" not in result or result["nlp_data"] is None:
                        result["nlp_data"] = {}
                    result["nlp_data"]["detected_form"] = token
                    
                    if "vectors" not in result["nlp_data"]:
                        result["nlp_data"]["vectors"] = []
                    if token not in result["nlp_data"]["vectors"]:
                        result["nlp_data"]["vectors"].append(token)
                    
                    validated = WordEntry(**result)
                    entry = validated.model_dump(by_alias=True)
                    
                    entry["stats"] = build_stats(token) 
                    entry["game_data"]["difficulty"] = calculate_difficulty(token, freq)
                    entry["nlp_data"]["freq"] = get_freq_bucket(freq)
                    
                    confidence = entry.get("confidence", 0.0)
                    batch_confidences.append(confidence)
                    
                    if not entry.get("is_kurdish", True):
                        continue

                    review_status = "approved" if confidence > 0.7 else "pending_review" if confidence >= 0.5 else "rejected"
                    is_valid_game = 1 if confidence > 0.7 else 0

                    data_json_str = json.dumps(entry, ensure_ascii=False)
                    fingerprint = hashlib.sha256(f"{entry['word']}|{entry['pos']}".encode()).hexdigest()

                    cursor.execute("""
                        INSERT OR IGNORE INTO word_engine 
                        (temp_id, fingerprint, word, pos, data_json, source_id, source_rank, confidence, review_status, is_valid_game_word)
                        VALUES (?, ?, ?, ?, ?, ?, 3, ?, ?, ?)
                    """, (temp_id, fingerprint, entry["word"], entry["pos"], data_json_str, source_id, confidence, review_status, is_valid_game))
                    
                    if cursor.rowcount > 0:
                        processed_count += 1
                        total_approved += 1
                        last_word_added = entry["word"]
                        
                except Exception as e:
                    errors += 1
                    total_errors += 1
                    with open("errors.log", "a", encoding="utf-8") as f:
                        f.write(f"[{datetime.now()}] Validation Error for {token}: {str(e)}\n")

            # Session Metrics
            processed_in_session += len(rows)
            elapsed_session = (datetime.now() - session_start_time).total_seconds()
            session_wpm = int((processed_in_session / elapsed_session) * 60) if elapsed_session > 0 else 0
            
            remaining = total_remaining_at_start - processed_in_session
            eta_m = (remaining / (session_wpm / 60)) / 60 if session_wpm > 0 else 0
            
            avg_conf = sum(batch_confidences)/len(batch_confidences) if batch_confidences else 0.0
            
            print("-" * 80)
            print(f"[{datetime.now().strftime('%H:%M:%S')}] BATCH {batch_counter} | SESSION DASHBOARD")
            print(f"  Progress:  {processed_in_session} processed | {remaining} left")
            print(f"  Speed:     {session_wpm} WPM (Session) | ETA: {int(eta_m // 60)}h {int(eta_m % 60)}m")
            print(f"  Quality:   Conf: {avg_conf:.2f} | Junk: {junk_skipped} | Names: {proper_nouns_in_batch} | Errors: {errors}")
            print(f"  Database:  New: {processed_count} | Total: {total_approved}")
            print(f"  Last:      '{last_word_added}'")
            print("-" * 80)

            # Telemetry
            latency_ms = (datetime.now() - batch_start_time).total_seconds() * 1000
            cursor.execute("""
                INSERT INTO telemetry (batch_id, model_name, tokens_used, cost_usd, error_count, latency_ms, needs_human_review)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (batch_id, "deepseek-chat", 0, len(tasks)*0.0002, errors, latency_ms, (avg_conf < 0.7)))
            
            conn.commit()

            # --- OPTIMIZED LIVE EXPORT ---
            # Export to JSON only every 20 batches (1000 words) to prevent I/O bottleneck
            if batch_counter % 20 == 0:
                try:
                    cursor.execute("""
                        SELECT data_json FROM word_engine 
                        WHERE review_status = 'approved' AND is_valid_game_word = 1
                    """)
                    all_approved = [json.loads(r[0]) for r in cursor.fetchall()]
                    with open("master.json", "w", encoding="utf-8") as f:
                        json.dump(all_approved, f, indent=2, ensure_ascii=False)
                    print(f"  [EXPORT] master.json updated with {len(all_approved)} entries.")
                except Exception as e:
                    print(f"  [EXPORT] Failed: {e}")
            
            await asyncio.sleep(0.5)

    conn.close()

if __name__ == "__main__":
    asyncio.run(process_all(mock_mode=False))

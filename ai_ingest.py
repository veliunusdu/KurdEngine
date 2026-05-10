import sqlite3
import os
import json
import hashlib
import asyncio
import httpx
import ctypes
import time
import re
from datetime import datetime
from dotenv import load_dotenv

# Windows Power Management Constants to prevent sleep
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

load_dotenv()

from schemas import WordEntry
from normalizer import build_stats
from dry_run import calculate_difficulty, get_freq_bucket

DB_PATH = os.getenv("DB_PATH", "kurdish_dict.db")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
BATCH_SIZE = 80

SYSTEM_PROMPT = """You are a Kurdish (Kurmanji) lexicographer.
Input: JSON with "word" (normalized surface form) and "sentence" (its source sentence).
Output: a JSON object with these exact fields:
  - word: The primary dictionary lemma (e.g., 'şikandin' instead of 'bişkîne'). Use singular for nouns, infinitive for verbs.
  - is_kurdish: boolean. Set to true ONLY if the word is a valid Kurdish (Kurmanji) word or a common loanword fully integrated into Kurdish. Set to false if it is a foreign word (Turkish, English, Arabic, etc.) that is not used in Kurdish, or if it is an OCR artifact (e.g., 'lbob', 'jjj').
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

Strict Linguistic Filtering: "As a Kurdish (Kurmanji) lexicographer, you MUST be extremely strict. If a word is clearly a Turkish or English word that has been slightly modified (e.g., 'kîdded' for 'kidded', 'anlamlî' for 'anlamlı', 'karakol' for 'police station'), you MUST set 'is_kurdish' to false. Even if the word is commonly used as a slang or loanword, if it is not a core part of the Kurmanji vocabulary or has a well-known Kurdish equivalent (e.g., 'karakol' -> 'qereqol', 'belediye' -> 'şaredarî'), mark it as false. We want a pure Kurdish dictionary."

Enrichment Mode: "If a 'Dictionary Entry' is provided in the input, use it as the DEFINITIVE source of truth for meanings and translations. Extract the translations directly from it and map them to the JSON structure."
YOU MUST PROVIDE ALL FIELDS IN THE JSON. DO NOT LEAVE POS OR MORPH AS NULL. If unsure of POS, use 'noun'."
"""


async def call_deepseek_mock(token, sentence):
    """Mock API call for testing."""
    await asyncio.sleep(0.1)
    return {
        "word": token, "is_kurdish": True, "homograph_id": 1, "pos": "noun",
        "game_data": {"forbidden": ["a", "b", "c", "d", "e"], "clues": ["clue 1", "clue 2"]},
        "nlp_data": {"lemma": token, "vectors": [token], "morph": {"is_comp": False, "trans": None}},
        "meanings": [{"lang": "ku", "def": ["test"], "examples": []}, {"lang": "tr", "def": ["test"], "examples": []}],
        "confidence": 0.9
    }

async def call_deepseek(token, sentence, client, semaphore, dictionary_entry=None):
    """Real API call to DeepSeek with retry logic and exponential backoff."""
    if not DEEPSEEK_API_KEY:
        return await call_deepseek_mock(token, sentence)
    
    async with semaphore:
        for attempt in range(3):
            try:
                user_content = f"Token: {token}\nContext: {sentence}"
                if dictionary_entry:
                    user_content += f"\nDictionary Entry: {dictionary_entry}"

                response = await client.post(
                    "https://api.deepseek.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                    json={
                        "model": "deepseek-chat",
                        "messages": [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": user_content}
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
                try:
                    return json.loads(choice)
                except json.JSONDecodeError:
                    # Try to find JSON block if AI wrapped it in markdown
                    match = re.search(r'\{.*\}', choice, re.DOTALL)
                    if match:
                        return json.loads(match.group())
                    raise
            except Exception as e:
                if attempt < 2:
                    wait_time = (attempt + 1) * 2
                    await asyncio.sleep(wait_time)
                    continue
                with open("errors.log", "a", encoding="utf-8") as f:
                    f.write(f"[{datetime.now()}] API Error for {token}: {str(e)}\n")
                return None

def is_likely_foreign(token: str) -> bool:
    """Detects words that look like 'Kurdified' English or Turkish words."""
    token = token.lower()
    
    # 1. Turkish-only characters
    if any(c in "ğüöı" for c in token):
        return True
        
    # 2. English-like endings (Kurdified)
    # Most Kurdish words don't end in 'ed' (except 'sed', 'qed')
    if len(token) > 4:
        if token.endswith("ed") and token not in ["miqed"]:
            return True
        if token.endswith("îng") or token.endswith("îon") or token.endswith("ness"):
            return True

    # 3. Double consonants check
    # In Kurdish, double consonants are rare in roots.
    # We allow 'kk' if it's part of a compound verb with 'kirin' (e.g. yekkirin)
    if re.search(r'(dd|tt|pp|bb|gg)', token):
        if token not in ["maddî", "madde", "muddet", "cadde", "hiddet", "şiddet"]:
            return True
    
    # Special check for 'kk'
    if 'kk' in token and 'kkir' not in token: # Exclude compound verbs like 'yekkirin'
        return True

    # 4. Turkish-like specific roots (the 'anlamlî' case)
    # Use roots that are highly unlikely to be parts of valid Kurdish words
    turkish_roots = [
        "anlam", "yolcu", "onem", "isçi", "ogrenc", "ayakkab", "arkadas", "bakmak",
        "karakol", "hastane", "postane", "belediye", "meydan", "kitaplık"
    ]
    for root in turkish_roots:
        if root in token:
            return True

    return False

async def process_all(mock_mode=False, suggestions_only=False):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS processed_tokens (surface TEXT PRIMARY KEY)")
    
    # Get the source ID for AI_SUGGESTION
    cursor.execute("SELECT id FROM sources WHERE short_name = 'AI_SUGGESTION'")
    suggestion_source_row = cursor.fetchone()
    suggestion_source_id = suggestion_source_row[0] if suggestion_source_row else -1

    count_query = """
        SELECT COUNT(DISTINCT normalized_surface) 
        FROM raw_tokens 
        WHERE normalized_surface NOT IN (SELECT surface FROM processed_tokens)
    """
    if suggestions_only:
        count_query += f" AND source_id = {suggestion_source_id}"
    
    cursor.execute(count_query)
    total_to_process = cursor.fetchone()[0]
    conn.close()
    
    session_start_time = datetime.now()
    processed_in_session = 0
    batch_counter = 0
    total_approved = 0
    total_errors = 0
    total_proper_nouns = 0
    
    if total_to_process == 0:
        print(f"No {'new suggested' if suggestions_only else 'new'} tokens to process.")
        return

    print(f"Starting ingestion session: {total_to_process} unique tokens remaining.")

    semaphore = asyncio.Semaphore(30) # High-speed concurrency
    async with httpx.AsyncClient() as client:
        while True:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            query = f"""
                SELECT normalized_surface, MAX(full_sentence), MAX(source_id), COUNT(*) as freq, MAX(dictionary_entry)
                FROM raw_tokens
                WHERE normalized_surface NOT IN (SELECT surface FROM processed_tokens)
            """
            if suggestions_only:
                query += f" AND source_id = {suggestion_source_id}"
            
            query += f"""
                GROUP BY normalized_surface
                LIMIT {BATCH_SIZE}
            """
            cursor.execute(query)
            rows = cursor.fetchall()
            
            if not rows:
                print("Processing complete. No more tokens found.")
                break
            
            batch_id = datetime.now().strftime("%Y%m%d%H%M%S")
            batch_start_time = datetime.now()
            batch_counter += 1
            
            tasks = []
            junk_skipped = 0
            for row in rows:
                token, sentence, source_id, freq, dict_entry = row
                
                # Enhanced junk/foreign detection
                is_junk = (
                    len(token) < 2 or 
                    token.lower() in ["www", "http", "https"] or 
                    all(c in "0123456789. -_îî" for c in token) or
                    is_likely_foreign(token)
                )
                
                if is_junk:
                    cursor.execute("INSERT OR IGNORE INTO processed_tokens (surface) VALUES (?)", (token,))
                    junk_skipped += 1
                    continue

                temp_id = hashlib.sha256((token + sentence).encode()).hexdigest()
                task = call_deepseek_mock(token, sentence) if mock_mode else call_deepseek(token, sentence, client, semaphore, dict_entry)
                tasks.append((token, sentence, source_id, freq, temp_id, task))
            
            conn.commit()
            conn.close()

            if tasks:
                results = await asyncio.gather(*(t[5] for t in tasks))
            else:
                results = []
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            processed_count = 0
            batch_words = []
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
                try:
                    ai_lemma = result.get("nlp_data", {}).get("lemma", result.get("word"))
                    result["word"] = ai_lemma
                    if "nlp_data" not in result: result["nlp_data"] = {}
                    result["nlp_data"]["detected_form"] = token
                    if "vectors" not in result["nlp_data"]: result["nlp_data"]["vectors"] = []
                    if token not in result["nlp_data"]["vectors"]: result["nlp_data"]["vectors"].append(token)
                    
                    validated = WordEntry(**result)
                    entry = validated.model_dump(by_alias=True)
                    entry["stats"] = build_stats(token) 
                    entry["game_data"]["difficulty"] = calculate_difficulty(token, freq)
                    entry["nlp_data"]["freq"] = get_freq_bucket(freq)
                    
                    confidence = entry.get("confidence", 0.0)
                    batch_confidences.append(confidence)
                    if not entry.get("is_kurdish", True): continue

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
                        batch_words.append(entry["word"])
                except Exception as e:
                    errors += 1
                    total_errors += 1
                    with open("errors.log", "a", encoding="utf-8") as f:
                        f.write(f"[{datetime.now()}] Validation Error for {token}: {str(e)}\n")
            
            processed_in_session += len(rows)
            elapsed_session = (datetime.now() - session_start_time).total_seconds()
            session_wpm = int((processed_in_session / elapsed_session) * 60) if elapsed_session > 0 else 0
            remaining = total_to_process - processed_in_session
            eta_m = (remaining / (session_wpm / 60)) / 60 if session_wpm > 0 else 0
            avg_conf = sum(batch_confidences)/len(batch_confidences) if batch_confidences else 0.0
            
            print("-" * 80)
            print(f"[{datetime.now().strftime('%H:%M:%S')}] BATCH {batch_counter} | SESSION DASHBOARD")
            print(f"  Progress:  {processed_in_session} processed | {remaining} left ({ (processed_in_session/total_to_process)*100:.1f}%)")
            print(f"  Speed:     {session_wpm} WPM (Session) | ETA: {int(eta_m // 60)}h {int(eta_m % 60)}m")
            print(f"  Quality:   Conf: {avg_conf:.2f} | Junk: {junk_skipped} | Names: {proper_nouns_in_batch} | Errors: {errors}")
            print(f"  Database:  New: {processed_count} | Session Total: {total_approved}")
            print(f"  Last Word: '{last_word_added}'")
            if batch_words:
                print(f"  Approved:  {', '.join(batch_words)}")
            print("-" * 80)

            if batch_counter % 20 == 0 or remaining == 0:
                try:
                    cursor.execute("SELECT data_json FROM word_engine WHERE review_status = 'approved' AND is_valid_game_word = 1")
                    all_approved = [json.loads(r[0]) for r in cursor.fetchall()]
                    with open("master.json", "w", encoding="utf-8") as f:
                        json.dump(all_approved, f, indent=2, ensure_ascii=False)
                    print(f"  [EXPORT] master.json updated with {len(all_approved)} total approved words.")
                except Exception as e: print(f"  [EXPORT] Failed: {e}")
            
            conn.commit()
            conn.close()
            await asyncio.sleep(0.5)

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Ingest Kurdish tokens using AI.")
    parser.add_argument("--mock", action="store_true", help="Run in mock mode.")
    parser.add_argument("--suggestions-only", action="store_true", help="Only process AI suggested replacements.")
    args = parser.parse_args()

    print(">>> Windows Wake Lock Active: Preventing PC from sleeping during ingestion.")
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
    try:
        asyncio.run(process_all(mock_mode=args.mock, suggestions_only=args.suggestions_only))
    finally:
        print(">>> Windows Wake Lock Released.")
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)

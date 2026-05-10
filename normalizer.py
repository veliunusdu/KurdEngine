import re

VOWELS = set("aeêiîouûAEÊIÎOUÛ")

def normalize_kurdish(text: str) -> str:
    if not text:
        return ""

    # 1. Arabic script detection
    # Check if majority of letters are Arabic
    arabic_chars = len(re.findall(r'[\u0621-\u064A]', text))
    latin_chars = len(re.findall(r'[A-Za-zêîûÉÎÛçşÇŞğĞ]', text))
    is_arabic = arabic_chars > latin_chars and arabic_chars > 0

    # 2. Circumflex & specific char repair
    replacements = {
        # 'ı': 'î', 'I': 'Î', # WARNING: This converts Turkish words to Kurdish-looking ones.
        'ę': 'ê', 'ẻ': 'ê', 'ė': 'ê',
        'į': 'î', 'ỉ': 'î', 'ị': 'î',
        'ų': 'û', 'ủ': 'û', 'ụ': 'û',
        'e1': 'ê', 'i1': 'î', 'u1': 'û',
        'E1': 'Ê', 'I1': 'Î', 'U1': 'Û'
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
        
    # Strip floating diacritics
    text = text.replace('^ ', '')
    text = text.replace('^', '') # just in case

    # 3. Punctuation separation
    # Separate punctuation from words so tokenization is easier
    # Only separate specific punctuation marks, excluding quotes to match test case
    text = re.sub(r'([.,:;!?()[\]{}])', r' \1 ', text)

    # 4. Whitespace normalization
    text = re.sub(r'\s+', ' ', text).strip()

    if is_arabic:
        return f"[ARABIC] {text}"

    return text

def split_syllables(word: str) -> list[str]:
    """
    Splits a Kurmanji word into syllables.
    Rules:
    - Each vowel (a e ê i î o u û) anchors a syllable.
    - A consonant cluster between two vowels splits after the first consonant.
    """
    word = word.lower()
    syllables = []
    current_syllable = ""
    
    # Simple state machine for Kurmanji syllables
    # Vowels: a, e, ê, i, î, o, u, û
    # Format: CV, CVC, CVCC, V, VC, VCC
    
    vowels = "aeêiîouû"
    
    i = 0
    while i < len(word):
        current_syllable += word[i]
        
        # If current char is a vowel, we look ahead to see where to cut
        if word[i] in vowels:
            # Count trailing consonants before the next vowel
            consonants = ""
            j = i + 1
            while j < len(word) and word[j] not in vowels:
                consonants += word[j]
                j += 1
            
            if j == len(word):
                # No more vowels, rest of the word belongs to this syllable
                current_syllable += consonants
                syllables.append(current_syllable)
                break
            else:
                # There is another vowel coming.
                # If 0 consonants between, split immediately: (V.V) e.g. saet -> sa-et
                if len(consonants) == 0:
                    syllables.append(current_syllable)
                    current_syllable = ""
                # If 1 consonant between, it belongs to the NEXT syllable: (V.CV)
                elif len(consonants) == 1:
                    syllables.append(current_syllable)
                    current_syllable = ""
                # If 2+ consonants between, first goes to CURRENT, rest to NEXT: (VC.CV)
                else:
                    current_syllable += consonants[0]
                    syllables.append(current_syllable)
                    current_syllable = ""
                    # The remaining consonants will be picked up in the next loop iterations
                    i += 1 # advance to the first consonant we just consumed
        i += 1
        
    return syllables

def build_stats(word: str) -> dict:
    """
    Builds the stats block for a word entry.
    """
    return {
        "syllables": split_syllables(word),
        "has_circumflex": any(c in "êîûÊÎÛ" for c in word)
    }

if __name__ == "__main__":
    # Test Normalizer
    test_input = "Ew her roj diçû dibistanê, û digot: 'Ez ẻ me.'"
    expected_output = "Ew her roj diçû dibistanê , û digot : 'Ez ê me . '"
    
    output = normalize_kurdish(test_input)
    print(f"Input:   {test_input}")
    print(f"Output:  {output}")
    print(f"Matches? {output == expected_output}")
    
    # Test Syllable Splitter
    word = "avêtin"
    expected_syllables = ["a", "vê", "tin"]
    syllables = split_syllables(word)
    print(f"\nSyllables for '{word}': {syllables}")
    print(f"Matches? {syllables == expected_syllables}")
    
    # Test build_stats
    print(f"\nStats for '{word}': {build_stats(word)}")

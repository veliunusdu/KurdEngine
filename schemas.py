from pydantic import BaseModel, Field
from typing import List, Optional

class MorphBlock(BaseModel):
    is_comp: bool = False
    trans: Optional[str] = Field(None, pattern="^(transitive|intransitive|ditransitive)$")

class MeaningBlock(BaseModel):
    lang: str                          # "tr" or "ku"
    definition: List[str] = Field(alias="def")
    examples: List[dict] = []          # [{ "ku": "...", "tr": "..." }]

class StatsBlock(BaseModel):
    syllables: List[str]
    has_circumflex: bool

class GameDataBlock(BaseModel):
    difficulty: float = 0.0
    forbidden: List[str]
    clues: List[str]

class NLPDataBlock(BaseModel):
    lemma: str
    detected_form: str
    vectors: List[str]
    morph: MorphBlock = Field(default_factory=lambda: MorphBlock())
    freq: Optional[str] = "low"

class WordEntry(BaseModel):
    word: str
    is_kurdish: bool
    homograph_id: int = 1
    pos: str = Field(pattern="^(verb|noun|adj|adv|pron|prep|conj|interj|particle|aux|num)$")
    game_data: GameDataBlock           # difficulty filled post-AI; AI fills forbidden + clues
    nlp_data: NLPDataBlock             # lemma, vectors, morph — AI fills all
    stats: Optional[StatsBlock] = None
    meanings: List[MeaningBlock]       # must include "tr" and "ku"
    confidence: float = Field(ge=0.0, le=1.0)
    model_version: Optional[str] = "deepseek-v3"

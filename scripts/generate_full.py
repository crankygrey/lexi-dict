import json
import math
import os
import re
import time
from pathlib import Path
from google import genai
from google.genai import types
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

SEED_FILE = DATA_DIR / "seed_words.jsonl"
OUTPUT_FILE = DATA_DIR / "dictionary_entries.jsonl"
BATCH_SIZE = 5
MAX_RETRIES = 8
REQUEST_TIMEOUT_MS = 45_000

MODELS = [
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]

ALLOWED_MYANMAR = re.compile(
    r"^[\u1000-\u109F\uAA60-\uAA7F\uA9E0-\uA9FF\u0020-\u007E\u2000-\u206F\s]+$"
)


class Example(BaseModel):
    en: str
    my: str


class Sense(BaseModel):
    definition: str
    myanmar_meaning: str
    examples: list[Example]
    synonyms: list[str]
    antonyms: list[str]


class DictEntry(BaseModel):
    headword: str
    pos: str
    ipa: str
    cefr: str
    inflections: list[str]
    memory_hook: str
    usage_note: str
    collocations: list[str]
    senses: list[Sense]


def has_bad_myanmar(entry: dict) -> list[str]:
    bad_chars = []
    for sense in entry.get("senses", []):
        texts = [sense.get("myanmar_meaning", "")] + [
            ex.get("my", "") for ex in sense.get("examples", [])
        ]
        for text in texts:
            if text and not ALLOWED_MYANMAR.match(text):
                bad_chars.extend(ch for ch in text if not ALLOWED_MYANMAR.match(ch))
    return bad_chars


SYSTEM_INSTRUCTION = """You are a lexicographer building a vocabulary-memorization dictionary for English learners (with Burmese translations).
You will receive seed data (headword, pos_list, raw_glosses, optional kaikki_my hints) for each word.
Rules:
- Keep the exact headword from input.
- pos: pick the primary part of speech (noun, verb, adjective, adverb, preposition, conjunction, pronoun, interjection, determiner, numeral).
- ipa: US IPA (use provided IPA if present, otherwise generate accurate US IPA).
- cefr: one of A1, A2, B1, B2, C1, C2.
- inflections: common inflected forms; empty list if none.
- memory_hook: short English mnemonic or root-word breakdown.
- usage_note: brief note on tone (formal/casual) or common grammar pattern.
- collocations: 2 to 4 natural word pairings.
- senses: 1 to 2 most common senses.
  - definition: clear, plain-English meaning.
  - myanmar_meaning: 1 to 3 concise, natural Burmese equivalent words/phrases separated by '၊ ' (great for reverse search).
  - examples: 2 natural modern example sentences with concise natural Burmese translations (my).
  - synonyms: up to 3, antonyms: up to 2.
- CRITICAL: All Burmese text (myanmar_meaning, my) must use PURE Myanmar Unicode script only. Never mix Arabic, Thai, Chinese, or other foreign scripts."""


def load_seeds(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_done_words(path: str) -> set[str]:
    done: set[str] = set()
    if not os.path.exists(path):
        return done
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                obj = json.loads(line)
                done.add(obj["headword"].strip().lower())
    return done


def merge_seed_metadata(entry: dict, seed: dict, key: str) -> dict:
    if seed.get("ipa"):
        entry["ipa"] = seed["ipa"]
    entry["rank"] = seed.get("rank")
    entry["audio_us"] = seed.get("audio_us")
    entry["audio_uk"] = seed.get("audio_uk")
    merged_inf = sorted(
        set(entry.get("inflections", [])) | set(seed.get("inflections", []))
    )
    entry["inflections"] = [x for x in merged_inf if x.strip().lower() != key]
    return entry


def main() -> None:
    api_key = os.environ.get("GEMINI_FETCH_WORD")
    if not api_key:
        raise ValueError("GEMINI_FETCH_WORD environment variable is not set.")

    max_words_raw = os.environ.get("MAX_WORDS_PER_RUN", "0").strip()
    max_words = int(max_words_raw) if max_words_raw else 0

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=REQUEST_TIMEOUT_MS,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    seeds = load_seeds(SEED_FILE)
    done_words = load_done_words(OUTPUT_FILE)
    remaining = [s for s in seeds if s["headword"].strip().lower() not in done_words]

    print(
        f"Total seeds: {len(seeds)} | Already done: {len(done_words)} | Remaining: {len(remaining)}",
        flush=True,
    )

    if not remaining:
        print("All seed words are already generated!", flush=True)
        return

    if max_words > 0:
        remaining = remaining[:max_words]
        print(
            f"MAX_WORDS_PER_RUN={max_words} -> Processing {len(remaining)} words this run.",
            flush=True,
        )

    total_batches = math.ceil(len(remaining) / BATCH_SIZE)
    active_model_idx = 0

    for i in range(0, len(remaining), BATCH_SIZE):
        batch = remaining[i : i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        seed_lookup = {s["headword"].strip().lower(): s for s in batch}
        word_names = [s["headword"] for s in batch]

        print(f"Batch {batch_num}/{total_batches}: {', '.join(word_names)}...", flush=True)

        prompt_items = [
            {
                "headword": s["headword"],
                "pos_list": s["pos_list"],
                "ipa": s["ipa"],
                "raw_glosses": s["raw_glosses"][:3],
                "kaikki_my": s["kaikki_my"][:3],
            }
            for s in batch
        ]

        for attempt in range(1, MAX_RETRIES + 1):
            model_idx = (active_model_idx + attempt - 1) % len(MODELS)
            model_name = MODELS[model_idx]
            print(
                f"  Attempt {attempt}/{MAX_RETRIES} ({model_name})...",
                flush=True,
            )
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=f"Generate dictionary entries for these words:\n{json.dumps(prompt_items, ensure_ascii=False)}",
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                        response_schema=list[DictEntry],
                        max_output_tokens=8192,
                        temperature=0.3,
                    ),
                )

                if response.parsed:
                    batch_data = [item.model_dump() for item in response.parsed]
                elif response.text:
                    batch_data = json.loads(response.text)
                else:
                    raise ValueError("Empty response from model")

                if not batch_data:
                    raise ValueError("Model returned empty entry list")

                corrupted = [
                    (e["headword"], has_bad_myanmar(e))
                    for e in batch_data
                    if has_bad_myanmar(e)
                ]
                if corrupted:
                    raise ValueError(f"Corrupted Myanmar script: {corrupted}")

                with open(OUTPUT_FILE, "a", encoding="utf-8") as out:
                    for entry in batch_data:
                        key = entry["headword"].strip().lower()
                        if not key or key in done_words:
                            continue
                        seed = seed_lookup.get(key, {})
                        merge_seed_metadata(entry, seed, key)
                        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
                        done_words.add(key)

                active_model_idx = model_idx
                print(
                    f"  Saved via {model_name} (Total done: {len(done_words)}/{len(seeds)})",
                    flush=True,
                )
                break
            except Exception as e:
                print(f"  Attempt {attempt} ({model_name}) failed: {e}", flush=True)
                if attempt == MAX_RETRIES:
                    raise
                # Switch immediately (1s) when falling back to another model; back off after full cycle
                wait_sec = 1 if attempt < len(MODELS) else 5 * (attempt - len(MODELS) + 1)
                print(f"  Retrying in {wait_sec}s...", flush=True)
                time.sleep(wait_sec)

        time.sleep(2)

    print(f"\nFinished! Total entries in {OUTPUT_FILE}: {len(done_words)}", flush=True)


if __name__ == "__main__":
    main()

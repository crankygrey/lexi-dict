import gzip
import json
import os
from pathlib import Path
from wordfreq import top_n_list

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

KAIKKI_FILE = DATA_DIR / "raw-wiktextract-data.jsonl.gz"
EXTRA_WORDS_FILE = DATA_DIR / "extra_words.txt"
OUTPUT_SEED = DATA_DIR / "seed_words.jsonl"
OUTPUT_FALLBACK = DATA_DIR / "fallback_words.jsonl"

CORE_COUNT = 20000
FALLBACK_COUNT = 60000
WORDFREQ_LIMIT = 150000

ALLOWED_POS = (
    "noun",
    "verb",
    "adj",
    "adv",
    "prep",
    "conj",
    "pron",
    "intj",
    "det",
    "article",
    "num",
)


def load_candidates() -> tuple[dict[str, int], set[str]]:
    raw_candidates = top_n_list("en", WORDFREQ_LIMIT)
    candidates = [
        w for w in raw_candidates if w.isalpha() and (len(w) > 1 or w in ("a", "i"))
    ]

    if os.path.exists(EXTRA_WORDS_FILE):
        with open(EXTRA_WORDS_FILE, "r", encoding="utf-8") as f:
            extra = [
                line.strip().lower()
                for line in f
                if line.strip() and not line.strip().startswith("#")
            ]
        candidates = list(dict.fromkeys(extra + candidates))

    rank_map = {w: idx + 1 for idx, w in enumerate(candidates)}
    return rank_map, set(candidates)


def is_form_of_only(senses: list) -> bool:
    if not senses:
        return True
    return all("form-of" in s.get("tags", []) or s.get("form_of") for s in senses)


def write_seed_jsonl(path: Path, items: list[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as out:
        for item in items:
            record = {
                "rank": item["rank"],
                "headword": item["headword"],
                "pos_list": item["pos_list"][:3],
                "ipa": item["ipa_us"] or item["ipa_any"] or item["ipa_uk"] or "",
                "audio_us": item["audio_us"],
                "audio_uk": item["audio_uk"],
                "inflections": sorted(item["inflections"])[:8],
                "raw_glosses": item["raw_glosses"],
                "kaikki_my": sorted(item["kaikki_my"])[:5],
            }
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
    return len(items)


def main() -> None:
    if not os.path.exists(KAIKKI_FILE):
        raise FileNotFoundError(
            f"{KAIKKI_FILE} not found. Place the Kaikki .jsonl.gz file in this directory."
        )

    rank_map, target_set = load_candidates()
    print(
        f"Scanning {KAIKKI_FILE} for {CORE_COUNT:,} core + {FALLBACK_COUNT:,} fallback English headwords..."
    )

    collected: dict[str, dict] = {}
    line_count = 0

    with gzip.open(KAIKKI_FILE, "rt", encoding="utf-8") as f:
        for line in f:
            line_count += 1
            if line_count % 500000 == 0:
                print(
                    f"  Scanned {line_count:,} lines... (matched {len(collected):,} words)"
                )

            if '"lang_code": "en"' not in line and '"lang_code":"en"' not in line:
                continue

            obj = json.loads(line)
            if obj.get("lang_code") != "en":
                continue

            word = obj.get("word", "").strip()
            w_lower = word.lower()
            if w_lower not in target_set:
                continue

            pos = obj.get("pos", "")
            if pos not in ALLOWED_POS:
                continue

            senses = obj.get("senses", [])
            if is_form_of_only(senses):
                continue

            entry = collected.setdefault(
                w_lower,
                {
                    "rank": rank_map[w_lower],
                    "headword": word if word.islower() else w_lower,
                    "pos_list": [],
                    "ipa_us": None,
                    "ipa_uk": None,
                    "ipa_any": None,
                    "audio_us": None,
                    "audio_uk": None,
                    "inflections": set(),
                    "raw_glosses": [],
                    "kaikki_my": set(),
                },
            )

            if pos not in entry["pos_list"]:
                entry["pos_list"].append(pos)

            for snd in obj.get("sounds", []):
                tags = [t.lower() for t in snd.get("tags", [])]
                ipa = snd.get("ipa")
                audio = snd.get("mp3_url") or snd.get("ogg_url")

                if ipa:
                    if any(t in tags for t in ("us", "general-american")) and not entry["ipa_us"]:
                        entry["ipa_us"] = ipa
                    elif any(t in tags for t in ("uk", "received-pronunciation")) and not entry["ipa_uk"]:
                        entry["ipa_uk"] = ipa
                    elif not entry["ipa_any"]:
                        entry["ipa_any"] = ipa

                if audio:
                    if any(t in tags for t in ("us", "general-american")) and not entry["audio_us"]:
                        entry["audio_us"] = audio
                    elif any(t in tags for t in ("uk", "received-pronunciation")) and not entry["audio_uk"]:
                        entry["audio_uk"] = audio
                    elif not entry["audio_us"]:
                        entry["audio_us"] = audio

            for form_obj in obj.get("forms", []):
                form_text = form_obj.get("form", "").strip().lower()
                form_tags = set(form_obj.get("tags", []))
                if (
                    form_text
                    and form_text != w_lower
                    and form_text.isalpha()
                    and not form_tags.intersection({"table-tags", "inflection-template", "class"})
                ):
                    entry["inflections"].add(form_text)

            for s in senses:
                if "form-of" in s.get("tags", []) or s.get("form_of"):
                    continue
                for g in s.get("glosses") or s.get("raw_glosses") or []:
                    if g not in entry["raw_glosses"] and len(entry["raw_glosses"]) < 4:
                        entry["raw_glosses"].append(g)

            for tr in obj.get("translations", []):
                if tr.get("code") == "my" or tr.get("lang_code") == "my":
                    my_word = tr.get("word", "").strip()
                    if my_word:
                        entry["kaikki_my"].add(my_word)

    sorted_entries = sorted(collected.values(), key=lambda x: x["rank"])
    core_entries = sorted_entries[:CORE_COUNT]
    fallback_entries = sorted_entries[CORE_COUNT : CORE_COUNT + FALLBACK_COUNT]

    core_written = write_seed_jsonl(OUTPUT_SEED, core_entries)
    fallback_written = write_seed_jsonl(OUTPUT_FALLBACK, fallback_entries)

    print(
        f"\nDone! Matched {len(sorted_entries):,} total clean headwords.\n"
        f"  Saved {core_written:,} core seed words -> {OUTPUT_SEED}\n"
        f"  Saved {fallback_written:,} fallback words -> {OUTPUT_FALLBACK}"
    )


if __name__ == "__main__":
    main()

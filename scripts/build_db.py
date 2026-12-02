import gzip
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DIST_DIR = BASE_DIR / "dist"

CORE_FILE = DATA_DIR / "dictionary_entries.jsonl"
FALLBACK_FILE = DATA_DIR / "fallback_words.jsonl"
DB_PATH = DIST_DIR / "dictionary.db"
GZ_PATH = DIST_DIR / "dictionary.db.gz"
DB_VERSION = "1.0.0"

SCHEMA_SQL = """
CREATE TABLE metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  headword TEXT NOT NULL,
  normalized TEXT NOT NULL,
  pos TEXT NOT NULL,
  ipa TEXT,
  cefr TEXT,
  freq_rank INTEGER,
  source TEXT NOT NULL DEFAULT 'core',
  memory_hook TEXT,
  usage_note TEXT,
  collocations TEXT,
  audio_us TEXT,
  audio_uk TEXT
);

CREATE TABLE senses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  sense_order INTEGER NOT NULL,
  definition TEXT NOT NULL,
  examples_en TEXT,
  synonyms TEXT,
  antonyms TEXT
);

CREATE TABLE translations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sense_id INTEGER NOT NULL REFERENCES senses(id),
  lang_code TEXT NOT NULL,
  meaning TEXT NOT NULL,
  examples_translated TEXT
);

CREATE TABLE inflections (
  form TEXT NOT NULL,
  entry_id INTEGER NOT NULL REFERENCES entries(id)
);

CREATE INDEX idx_entries_normalized ON entries(normalized);
CREATE INDEX idx_entries_rank ON entries(freq_rank);
CREATE INDEX idx_entries_source ON entries(source);
CREATE INDEX idx_senses_entry ON senses(entry_id);
CREATE INDEX idx_translations_sense_lang ON translations(sense_id, lang_code);
CREATE INDEX idx_inflections_form ON inflections(form);

-- English Autocomplete & Search
CREATE VIRTUAL TABLE entries_fts USING fts5(
  headword,
  content='entries',
  content_rowid='id',
  prefix='2 3'
);

-- Myanmar (and other languages) Reverse Search
CREATE VIRTUAL TABLE translations_fts USING fts5(
  meaning,
  content='translations',
  content_rowid='id',
  tokenize='trigram'
);
"""


def load_jsonl(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def insert_inflections(
    cur: sqlite3.Cursor, entry_id: int, headword_lower: str, inflections: list[str]
) -> None:
    for form in inflections:
        clean_form = form.strip().lower()
        if clean_form and clean_form != headword_lower:
            cur.execute(
                "INSERT INTO inflections (form, entry_id) VALUES (?, ?)",
                (clean_form, entry_id),
            )


def insert_core_entry(cur: sqlite3.Cursor, item: dict, seen: set[str]) -> bool:
    headword = item["headword"].strip()
    norm = headword.lower()
    if not headword or norm in seen:
        return False
    seen.add(norm)

    cur.execute(
        """INSERT INTO entries
           (headword, normalized, pos, ipa, cefr, freq_rank, source, memory_hook, usage_note, collocations, audio_us, audio_uk)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            headword,
            norm,
            item.get("pos", ""),
            item.get("ipa", ""),
            item.get("cefr", ""),
            item.get("rank"),
            item.get("source", "core"),
            item.get("memory_hook", ""),
            item.get("usage_note", ""),
            json.dumps(item.get("collocations", []), ensure_ascii=False),
            item.get("audio_us"),
            item.get("audio_uk"),
        ),
    )
    entry_id = cur.lastrowid

    for idx, sense in enumerate(item.get("senses", []), start=1):
        examples = sense.get("examples", [])
        examples_en = [ex.get("en", "") for ex in examples]
        examples_my = [ex.get("my", "") for ex in examples]

        cur.execute(
            """INSERT INTO senses
               (entry_id, sense_order, definition, examples_en, synonyms, antonyms)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                entry_id,
                idx,
                sense.get("definition", ""),
                json.dumps(examples_en, ensure_ascii=False),
                json.dumps(sense.get("synonyms", []), ensure_ascii=False),
                json.dumps(sense.get("antonyms", []), ensure_ascii=False),
            ),
        )
        sense_id = cur.lastrowid

        my_meaning = sense.get("myanmar_meaning", "").strip()
        if my_meaning:
            cur.execute(
                """INSERT INTO translations (sense_id, lang_code, meaning, examples_translated)
                   VALUES (?, 'my', ?, ?)""",
                (
                    sense_id,
                    my_meaning,
                    json.dumps(examples_my, ensure_ascii=False),
                ),
            )

    insert_inflections(cur, entry_id, norm, item.get("inflections", []))
    return True


def insert_fallback_entry(cur: sqlite3.Cursor, item: dict, seen: set[str]) -> bool:
    headword = item["headword"].strip()
    norm = headword.lower()
    if not headword or norm in seen:
        return False
    seen.add(norm)

    pos_list = item.get("pos_list", [])
    pos = ", ".join(pos_list) if pos_list else item.get("pos", "")

    cur.execute(
        """INSERT INTO entries
           (headword, normalized, pos, ipa, cefr, freq_rank, source, memory_hook, usage_note, collocations, audio_us, audio_uk)
           VALUES (?, ?, ?, ?, '', ?, 'kaikki_basic', '', '', '[]', ?, ?)""",
        (
            headword,
            norm,
            pos,
            item.get("ipa", ""),
            item.get("rank"),
            item.get("audio_us"),
            item.get("audio_uk"),
        ),
    )
    entry_id = cur.lastrowid

    kaikki_my = [m.strip() for m in item.get("kaikki_my", []) if m.strip()]
    for idx, gloss in enumerate(item.get("raw_glosses", []), start=1):
        cur.execute(
            """INSERT INTO senses
               (entry_id, sense_order, definition, examples_en, synonyms, antonyms)
               VALUES (?, ?, ?, '[]', '[]', '[]')""",
            (entry_id, idx, gloss),
        )
        sense_id = cur.lastrowid

        if idx == 1 and kaikki_my:
            cur.execute(
                """INSERT INTO translations (sense_id, lang_code, meaning, examples_translated)
                   VALUES (?, 'my', ?, '[]')""",
                (sense_id, "၊ ".join(kaikki_my)),
            )

    insert_inflections(cur, entry_id, norm, item.get("inflections", []))
    return True


def main() -> None:
    core_entries = load_jsonl(CORE_FILE)
    fallback_entries = load_jsonl(FALLBACK_FILE)

    if not core_entries and not fallback_entries:
        raise FileNotFoundError(
            f"Neither {CORE_FILE} nor {FALLBACK_FILE} found or both are empty."
        )

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript(SCHEMA_SQL)

    seen: set[str] = set()
    core_count = sum(1 for item in core_entries if insert_core_entry(cur, item, seen))
    fallback_count = sum(
        1 for item in fallback_entries if insert_fallback_entry(cur, item, seen)
    )
    total_words = len(seen)

    cur.executemany(
        "INSERT INTO metadata (key, value) VALUES (?, ?)",
        [
            ("version", DB_VERSION),
            ("word_count", str(total_words)),
            ("core_count", str(core_count)),
            ("fallback_count", str(fallback_count)),
            ("languages", "en,my"),
            ("built_at", datetime.now(timezone.utc).isoformat()),
        ],
    )

    cur.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild');")
    cur.execute("INSERT INTO translations_fts(translations_fts) VALUES('rebuild');")
    conn.commit()
    cur.execute("PRAGMA journal_mode = OFF;")
    cur.execute("VACUUM;")
    conn.close()

    with open(DB_PATH, "rb") as f_in, gzip.open(GZ_PATH, "wb", compresslevel=9) as f_out:
        shutil.copyfileobj(f_in, f_out)

    db_mb = os.path.getsize(DB_PATH) / (1024 * 1024)
    gz_mb = os.path.getsize(GZ_PATH) / (1024 * 1024)
    print(
        f"Built {DB_PATH} ({db_mb:.2f} MB) and {GZ_PATH} ({gz_mb:.2f} MB) "
        f"with {total_words:,} words ({core_count:,} core + {fallback_count:,} kaikki_basic)."
    )


if __name__ == "__main__":
    main()

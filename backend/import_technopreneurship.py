# backend/import_technopreneurship.py
"""
Adds answers for the subject "Technopreneurship" to questions.db.

SAFE:
  * Nothing is deleted or changed. Only NEW rows are added.
  * A backup copy of questions.db is made first.
  * Only the Technopreneurship subject is touched.
  * The server code (app.py, gemini_study_helper.py ...) is not touched.

Sources:
  1-3. amauoed.com  (page=1, page=2, page=3)
  4.   Studocu document (best effort: Studocu often blocks scripts.
       If it is blocked, save the page and use --file, see below)

Usage (run inside the backend folder):
    python import_technopreneurship.py --dry-run     (only shows what would be added)
    python import_technopreneurship.py               (adds the new rows)

    python import_technopreneurship.py --debug --dry-run
        (also prints the first records so you can check them)

    python import_technopreneurship.py --file saved_page.html --file studocu.txt
        (read pages you saved yourself, no internet needed)
"""
from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup, NavigableString, Tag


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "questions.db"

SUBJECT_NAME = "Technopreneurship"

AMAU_URLS = [
    f"https://amauoed.com/courses/ite/technopreneurship-6301-ite?page={n}"
    for n in (1, 2, 3)
]
STUDOCU_URL = (
    "https://www.studocu.com/ph/document/ama-university/"
    "bs-information-technology/feismo-thankyou/34121307"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/154.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 30

NOISE_PHRASES = [
    "what do you think of this blog",
    "powered by blogger",
]

# ============================================================
# MAIN
# ============================================================

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--file", action="append", default=[],
        help="a page you saved yourself (.html or .txt). Can be repeated.",
    )
    args = parser.parse_args()

    print("=" * 70)
    print("TECHNOPRENEURSHIP IMPORTER" +
          ("  (DRY RUN - nothing is written)" if args.dry_run else ""))
    print("=" * 70)

    if not DB_PATH.exists():
        sys.exit(f"questions.db not found at {DB_PATH}. "
                 "Run this script inside the backend folder.")

    records: list[dict] = []

    if args.file:
        for name in args.file:
            records += read_local_file(Path(name))
    else:
        for url in AMAU_URLS:
            records += read_url(url, "amau")

        records += read_url(STUDOCU_URL, "studocu")

    records = remove_duplicates(records)
    print(f"\nUsable records found: {len(records)}")

    if args.debug:
        for record in records[:15]:
            print("-" * 60)
            print("Q:", record["question"][:200])
            print("A:", record["answer"][:200])

    if not records:
        print("\nNothing to add. (See the notes above for the reason.)")
        return

    if not args.dry_run:
        backup_database()

    added, existing, blocked = save_records(records, args.dry_run)

    print()
    print("=" * 70)
    print(f"Already in database: {existing}")
    print(f"{'Would add' if args.dry_run else 'Added'}: {added}")

    if blocked:
        print(f"Refused by a database UNIQUE rule: {blocked} "
              "(same question already stored with another answer)")

    print("=" * 70)


# ============================================================
# READING THE SOURCES
# ============================================================

def read_url(url: str, kind: str) -> list[dict]:
    print(f"\nSource: {url}")

    try:
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    except requests.RequestException as error:
        print(f"  Could not open the page: {error}")
        return []

    if response.status_code != 200:
        print(f"  The site answered {response.status_code}.")

        if kind == "studocu":
            print("  Studocu blocks scripts. Open the page in your browser,")
            print("  save it (Ctrl+S) or copy all text into a .txt file, then run:")
            print("    python import_technopreneurship.py --file yourfile.txt")

        return []

    html = response.content.decode("utf-8", errors="replace")

    found = (
        parse_studocu(html, url) if kind == "studocu"
        else parse_amau(html, url)
    )

    print(f"  Records read: {len(found)}")
    return found


def read_local_file(path: Path) -> list[dict]:
    print(f"\nFile: {path}")

    if not path.exists():
        print("  File not found.")
        return []

    text = path.read_text(encoding="utf-8", errors="replace")

    found = parse_amau(text, path.name) + parse_studocu(text, path.name)
    found = remove_duplicates(found)

    print(f"  Records read: {len(found)}")
    return found


# ============================================================
# amauoed.com
#   Question = a line of text, usually with a blank ______
#   Options  = a bullet list under it
#   The correct option is in bold and is followed by "Correct"
# ============================================================

SKIP_TAGS = {"script", "style", "nav", "footer", "header", "noscript",
             "form", "button", "select", "svg", "h1", "h2", "h3", "h4",
             "h5", "h6"}
BLOCK_TAGS = {"p", "div", "section", "article", "main", "span", "td",
              "th", "tr", "table", "tbody", "blockquote", "dd", "dt"}

TRAILING_CORRECT = re.compile(
    r"\s*[\-–—(\[:]?\s*\bcorrect\b\s*[)\]]?[.!]?\s*$",
    re.IGNORECASE,
)
PAGE_NOISE = re.compile(
    r"^(showing\s+\d+|«|»|previous|next|page\s+\d+|\d+)$",
    re.IGNORECASE,
)


def tokens(node: Tag, out: list) -> None:
    """Flatten a page into ("text", str) and ("opt", str, is_correct)."""
    for child in node.children:
        if isinstance(child, NavigableString):
            text = clean(str(child))

            if text:
                out.append(("text", text))

            continue

        if not isinstance(child, Tag):
            continue

        name = child.name

        if name in SKIP_TAGS:
            continue

        if name == "li":
            text = clean(child.get_text(" ", strip=True))
            bold = bool(child.find(["strong", "b"]))
            classes = " ".join(child.get("class", [])).lower()
            marked = (
                bold
                or "correct" in classes
                or bool(TRAILING_CORRECT.search(text))
                or bool(child.find(class_=re.compile("correct", re.I)))
            )
            option = TRAILING_CORRECT.sub("", text).strip()

            if option:
                out.append(("opt", option, marked))

            continue

        if name == "br":
            out.append(("break", ""))
            continue

        tokens(child, out)


def parse_amau(html: str, source: str) -> list[dict]:
    if "<li" not in html.lower():
        return []

    soup = BeautifulSoup(html, "lxml")
    root = soup.select_one("main") or soup.body or soup

    flat: list = []
    tokens(root, flat)

    records: list[dict] = []
    question_parts: list[str] = []
    options: list[tuple[str, bool]] = []

    def finish() -> None:
        nonlocal question_parts, options

        if options:
            correct = [text for text, mark in options if mark]
            question = clean(" ".join(question_parts))

            if question and correct:
                records.append({
                    "question": question,
                    "answer": "; ".join(correct),
                    "source_url": source,
                })

        question_parts = []
        options = []

    for token in flat:
        kind = token[0]

        if kind == "opt":
            options.append((token[1], token[2]))
        elif kind == "text":
            text = token[1]

            if PAGE_NOISE.match(text):
                continue

            if options:
                finish()

            question_parts.append(text)

    finish()

    return [r for r in records if is_valid_record(r)]


# ============================================================
# Studocu (a Moodle quiz review copied as text)
#   Question 1 Correct Mark 1 out of 1 Flag question
#   <question text> Select one: a. ... b. ...
#   Feedback Your answer is correct. The correct answer is: X
# Only questions that SAY "The correct answer is" are used.
# ============================================================

QUESTION_SPLIT = re.compile(r"(?im)^\s*Question\s+\d+\b.*$")
ANSWER_LINE = re.compile(
    r"The\s+correct\s+answers?\s+(?:is|are)\s*:?\s*(.+)", re.IGNORECASE
)


def parse_studocu(raw: str, source: str) -> list[dict]:
    if "correct answer" not in raw.lower():
        return []

    if "<html" in raw[:2000].lower() or "<body" in raw[:2000].lower():
        text = BeautifulSoup(raw, "lxml").get_text("\n")
    else:
        text = raw

    text = text.replace(" ", " ")

    heads = list(QUESTION_SPLIT.finditer(text))
    records: list[dict] = []

    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        block = text[head.end():end]

        answer_match = ANSWER_LINE.search(block)

        if not answer_match:
            continue

        answer = clean(answer_match.group(1))
        body = block[:answer_match.start()]

        # Remove the Moodle labels around the question text.
        body = re.sub(r"(?i)\b(Correct|Incorrect)\b\s*", " ", body, count=1)
        body = re.sub(r"(?i)Mark\s+[\d.]+\s+out\s+of\s+[\d.]+", " ", body)
        body = re.sub(r"(?i)Flag question", " ", body)
        body = re.sub(r"(?i)^\s*Question text\b", " ", body.strip())
        body = re.split(
            r"(?i)\b(?:Select one|Select one or more|Answer:)\b", body
        )[0]
        body = re.sub(r"(?i)\bFeedback\b.*$", " ", body, flags=re.S)

        question = clean(body)

        if question and answer:
            records.append({
                "question": question,
                "answer": answer,
                "source_url": STUDOCU_URL,
            })

    return [r for r in records if is_valid_record(r)]


# ============================================================
# DATABASE (same rules as import_google_sources.py)
# ============================================================

def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def backup_database() -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = DB_PATH.with_name(f"questions.backup-{stamp}.db")
    shutil.copy2(DB_PATH, target)
    print(f"\nBackup saved: {target.name}")


def find_subject_id(conn: sqlite3.Connection, create: bool):
    row = conn.execute(
        "SELECT id, name FROM subjects WHERE lower(name) LIKE ?",
        (f"%{SUBJECT_NAME.lower()}%",),
    ).fetchone()

    if row:
        print(f"Subject found: {row['name']} (id {row['id']})")
        return row["id"]

    if not create:
        print(f"Subject '{SUBJECT_NAME}' does not exist yet. "
              "It would be created.")
        return None

    # An empty source_url keeps the older importers away from it.
    # The backend also finds a subject by its "slug", so fill it in.
    slug = re.sub(r"\s+", "-", normalize(SUBJECT_NAME))

    try:
        cursor = conn.execute(
            "INSERT INTO subjects(name, slug, source_url) VALUES (?, ?, ?)",
            (SUBJECT_NAME, slug, ""),
        )
    except sqlite3.OperationalError:
        cursor = conn.execute(
            "INSERT INTO subjects(name, source_url) VALUES (?, ?)",
            (SUBJECT_NAME, ""),
        )
    print(f"Subject created: {SUBJECT_NAME} (id {cursor.lastrowid})")
    return cursor.lastrowid


def save_records(records: list[dict], dry_run: bool):
    added = existing_count = blocked = 0

    with get_connection() as conn:
        subject_id = find_subject_id(conn, create=not dry_run)

        known = set()

        if subject_id is not None:
            known = {
                (normalize(r["question_text"]), normalize(r["answer_text"]))
                for r in conn.execute(
                    "SELECT question_text, answer_text FROM questions "
                    "WHERE subject_id = ?",
                    (subject_id,),
                )
            }

        for record in records:
            key = (normalize(record["question"]), normalize(record["answer"]))

            if key in known:
                existing_count += 1
                continue

            known.add(key)

            if dry_run:
                added += 1
                continue

            try:
                conn.execute(
                    """
                    INSERT INTO questions(
                        subject_id, question_text, normalized_question,
                        answer_text, source_url
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (subject_id, record["question"], key[0],
                     record["answer"], record["source_url"]),
                )
                added += 1
            except sqlite3.IntegrityError:
                blocked += 1

        if not dry_run:
            conn.commit()

    return added, existing_count, blocked


# ============================================================
# TEXT UTILITIES (same rules as the other importers)
# ============================================================

def is_valid_record(record: dict) -> bool:
    clue, answer = record["question"], record["answer"]

    if not clue or not answer:
        return False

    if len(clue) < 3 or len(clue) > 5000 or len(answer) > 2000:
        return False

    low = f"{clue} {answer}".lower()

    if any(phrase in low for phrase in NOISE_PHRASES):
        return False

    return normalize(clue) != normalize(answer)


def remove_duplicates(records: list[dict]) -> list[dict]:
    unique: dict = {}

    for record in records:
        key = (normalize(record["question"]), normalize(record["answer"]))

        if key[0] and key[1]:
            unique.setdefault(key, record)

    return list(unique.values())


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).replace(" ", " ")).strip()


def normalize(value: str) -> str:
    value = clean(value).lower()
    value = re.sub(r"^\s*(?:q(?:uestion)?\s*)?\d+\s*[\.\):\-]?\s*", "", value)
    value = re.sub(r"[^a-z0-9\s]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


if __name__ == "__main__":
    main()
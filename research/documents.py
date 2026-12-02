import hashlib
import os
import re
import subprocess
import sys
from pathlib import PurePath
from uuid import uuid4

from research.contracts import Passage
from research.store import Store, utc_now

MAX_UPLOAD = 3 * 1024 * 1024
MAX_CHARS = 160_000
CJK = r"\u3400-\u9fff"


def terms(text):
    groups = re.findall(rf"[a-zA-Z0-9]+|[{CJK}]+", text.lower())
    words = []
    for group in groups:
        if re.match(rf"[{CJK}]", group):
            words.extend(group)
            words.extend(a + b for a, b in zip(group, group[1:]))
        else:
            words.append(group)
    return words


def chunks(text, location):
    text = text.strip()
    for number, offset in enumerate(range(0, len(text), 900), 1):
        yield f"{location} · 片段 {number}", text[offset : offset + 1050]


def parse_pages(suffix, raw):
    if suffix == ".pdf":
        process = subprocess.run(
            [sys.executable, "-m", "research.pdf_extract"],
            input=raw,
            capture_output=True,
            timeout=15,
            check=True,
            env={key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ},
        )
        return [
            (f"第 {i} 页", text)
            for i, text in enumerate(process.stdout.decode("utf-8").split("\f"), 1)
        ]
    if suffix not in {".md", ".txt"}:
        raise ValueError("Supported files: TXT, Markdown, text-based PDF")
    text = raw.decode("utf-8-sig")
    if len(text) > MAX_CHARS or "\x00" in text:
        raise ValueError("Invalid text or document exceeds extraction limit")
    if suffix == ".txt":
        return [("正文", text)]
    sections = []
    location = "正文"
    lines = []
    for line in text.splitlines():
        if match := re.match(r"^#{1,6}\s+(.+)", line):
            sections.append((location, "\n".join(lines)))
            location = match[1][:120]
            lines = []
        else:
            lines.append(line)
    sections.append((location, "\n".join(lines)))
    return sections


def index(store: Store, filename, raw):
    name = PurePath(filename.replace("\\", "/")).name
    if not name or len(name) > 160 or any(ord(char) < 32 for char in name):
        raise ValueError("Invalid file name")
    try:
        sections = parse_pages(PurePath(name).suffix.lower(), raw)
    except (UnicodeError, subprocess.SubprocessError) as exc:
        raise ValueError("File could not be parsed within extraction limits") from exc
    passages = [
        (locator, body)
        for location, text in sections
        for locator, body in chunks(text, location)
        if body.strip()
    ]
    if not passages or len(passages) > 500:
        raise ValueError("Document must yield 1–500 text chunks")
    doc_id = str(uuid4())
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM documents").fetchone()[0] >= 100:
            raise OverflowError
        row = (doc_id, name, hashlib.sha256(raw).hexdigest(), utc_now(), len(passages))
        db.execute("INSERT INTO documents VALUES (?,?,?,?,?)", row)
        db.executemany(
            "INSERT INTO passages VALUES (?,?,?,?)",
            [(doc_id, locator, body, " ".join(terms(body))) for locator, body in passages],
        )
    return dict(zip(("id", "name", "sha256", "created_at", "chunks"), row))


def search(store: Store, doc_ids, query):
    tokens = list(dict.fromkeys(terms(query)))[:48]
    if not doc_ids or not tokens:
        return []
    expr = " OR ".join(f'"{token}"' for token in tokens)
    placeholders = ",".join("?" for _ in doc_ids)
    with store.db() as db:
        rows = db.execute(
            f"""SELECT locator,body,name,doc_id FROM passages JOIN documents
                ON documents.id=passages.doc_id WHERE passages MATCH ?
                AND doc_id IN ({placeholders}) ORDER BY rank, passages.rowid LIMIT 5""",
            (expr, *doc_ids),
        ).fetchall()
    return [
        Passage(
            source="document",
            title=row["name"],
            locator=f"{row['doc_id']} · {row['locator']}",
            text=row["body"],
            retrieved_at=utc_now(),
            snapshot_sha256=hashlib.sha256(row["body"].encode()).hexdigest(),
        )
        for row in rows
    ]

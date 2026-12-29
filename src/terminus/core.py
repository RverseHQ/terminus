import json
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, JsonValue, TypeAdapter

DATA = Path("data")
"""存储根目录"""

INDEX = Path("index.db")
"""索引文件, 可从存储重建"""

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS blocks USING fts5(
    id UNINDEXED, n UNINDEXED, bigrams, parts,
    tokenize = "unicode61 tokenchars '-_./'"
)
"""
"""一块一行, n 是块在正文中的下标, tokenchars 防止编号被 FTS5 再拆开"""

TOKEN = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:[-_./][a-z0-9]+)*")
"""一串连续汉字, 或一个英文词, 编号, 数字"""


class Block(BaseModel):
    """正文块"""

    text: str
    """Markdown"""
    at: dict[str, JsonValue]
    """在原件中的位置, 各格式的字段待定"""


BLOCKS = TypeAdapter(list[Block])
"""text.json 的格式"""


class Match(Block):
    """命中的块"""

    n: int
    """在正文中的下标"""


class Hit(BaseModel):
    """命中的文件"""

    id: str
    """文件 id"""
    name: str
    """文件名"""
    blocks: list[Match]
    """命中的块, 最相关的在前"""


def put(file: Path) -> str:
    """放入新文件, 写完 meta.json 才算存在"""

    id = uuid4().hex
    folder = DATA / id
    folder.mkdir(parents=True)

    shutil.copyfile(file, folder / "raw")
    meta = {"name": file.name, "created_at": datetime.now(UTC).isoformat()}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return id


def parse(raw: Path, name: str) -> list[Block]:
    """解析原件, raw 没有扩展名, 所以格式要从 name 看"""

    raise NotImplementedError


def bigrams(text: str) -> list[str]:
    """汉字按两个字滑动切分, 英文和编号整体保留"""

    tokens = []
    for run in TOKEN.findall(text.lower()):
        if run[0] >= "\u4e00" and len(run) > 1:
            tokens += [run[i : i + 2] for i in range(len(run) - 1)]
        else:
            tokens.append(run)
    return tokens


def parts(text: str) -> list[str]:
    """英文和编号拆开的部分, 混进 bigrams 会打断精确匹配, 所以另存"""

    tokens = []
    for run in TOKEN.findall(text.lower()):
        pieces = re.findall(r"[a-z]+|[0-9]+", run)
        if len(pieces) > 1:
            tokens += pieces
    return tokens


def index(id: str, blocks: list[Block]) -> None:
    """把正文写入索引, 再次写入即覆盖"""

    rows = [(id, n, " ".join(bigrams(b.text)), " ".join(parts(b.text))) for n, b in enumerate(blocks)]
    with closing(sqlite3.connect(INDEX)) as db, db:
        db.execute(SCHEMA)
        db.execute("DELETE FROM blocks WHERE id = ?", (id,))
        db.executemany("INSERT INTO blocks VALUES (?, ?, ?, ?)", rows)


def process(id: str) -> None:
    """解析并写入索引, 先写 text.json, 索引丢了才能重建"""

    folder = DATA / id
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    blocks = parse(folder / "raw", meta["name"])
    (folder / "text.json").write_bytes(BLOCKS.dump_json(blocks))
    index(id, blocks)


def match_expression(query: str) -> str:
    """转成 FTS5 查询, 引号内必须原样出现, 其余任一出现即可"""

    exact = [f'"{" ".join(tokens)}"' for phrase in re.findall(r'"([^"]+)"', query) if (tokens := bigrams(phrase))]
    rest = re.sub(r'"[^"]+"', " ", query)
    loose = [f'"{token}"' for token in bigrams(rest) + parts(rest)]
    if not exact and not loose:
        return ""

    return " AND ".join([*exact, f"({' OR '.join(exact + loose)})"])


def search(query: str, k: int) -> list[Hit]:
    """按最相关的块给文件排序, 返回前 k 个"""

    expression = match_expression(query)
    if not expression:
        return []

    with closing(sqlite3.connect(INDEX)) as db, db:
        db.execute(SCHEMA)
        rows = db.execute("SELECT id, n FROM blocks WHERE blocks MATCH ? ORDER BY rank", (expression,)).fetchall()

    matched: dict[str, list[int]] = {}
    for id, n in rows:
        matched.setdefault(id, []).append(n)

    hits = []
    for id, numbers in list(matched.items())[:k]:
        meta = json.loads((DATA / id / "meta.json").read_text(encoding="utf-8"))
        blocks = BLOCKS.validate_json((DATA / id / "text.json").read_bytes())
        matches = [Match(n=n, text=blocks[n].text, at=blocks[n].at) for n in numbers]
        hits.append(Hit(id=id, name=meta["name"], blocks=matches))
    return hits

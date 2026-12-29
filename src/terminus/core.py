import json
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, JsonValue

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

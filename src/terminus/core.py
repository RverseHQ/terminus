import json
import re
import shutil
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Literal, overload
from uuid import uuid4

from pydantic import BaseModel, JsonValue, TypeAdapter

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS blocks USING fts5(
    id UNINDEXED, n UNINDEXED, bigrams, parts,
    tokenize = "unicode61 tokenchars '-_./'"
);
CREATE TABLE IF NOT EXISTS fields (id, name, key, value);
CREATE INDEX IF NOT EXISTS fields_by_value ON fields (name, key, value);
CREATE INDEX IF NOT EXISTS fields_by_id ON fields (id, name);
"""
"""blocks 一块一行, n 是块在正文中的下标, tokenchars 防止编号被 FTS5 再拆开

fields 一个值一行, value 不声明类型, 数字和文本才能各自保持原样, core 自己的字段 name 为空
"""

type Where = dict[str, dict[str, JsonValue]]
"""筛选条件, 例如 {"Access.acl": {"any": ["财务部"]}}, 彼此同时满足"""

OPERATORS = {
    "any": "value IN (SELECT value FROM json_each(?))",
    "gte": "value >= ? AND typeof(value) {type}",
    "lte": "value <= ? AND typeof(value) {type}",
}
"""筛选方式, SQLite 认为文本总是大于数字, 所以范围只跟同类的值比"""

CORE_KEYS = {"id", "name", "created_at"}
"""可以筛选的 core 字段"""

PAGE_SIZE = 100
"""每页文件数"""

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


class File(BaseModel):
    """文件的元信息"""

    id: str
    """文件 id"""
    name: str
    """文件名"""
    created_at: datetime
    """放进 core 的时间, 不是签署或发布时间"""
    desc: dict[str, list[dict[str, JsonValue]]]
    """业务写的描述, 按名称存放"""


class Page(BaseModel):
    """一页文件"""

    files: list[File]
    """新放入的在前"""
    cursor: str | None
    """取下一页用, 最后一页为空"""


class Hit(File):
    """命中的文件"""

    blocks: list[Match]
    """命中的块, 最相关的在前"""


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


def match_expression(query: str) -> str:
    """转成 FTS5 查询, 引号内必须原样出现, 其余任一出现即可"""

    exact = [f'"{" ".join(tokens)}"' for phrase in re.findall(r'"([^"]+)"', query) if (tokens := bigrams(phrase))]
    rest = re.sub(r'"[^"]+"', " ", query)
    loose = [f'"{token}"' for token in bigrams(rest) + parts(rest)]
    if not exact and not loose:
        return ""

    return " AND ".join([*exact, f"({' OR '.join(exact + loose)})"])


def where_expression(where: Where) -> tuple[str, list[JsonValue]]:
    """转成 SQL 条件和参数, 写错的条件直接报错, 忽略它会放大范围"""

    clauses, params = ["TRUE"], []
    for field, condition in where.items():
        name, dot, key = field.partition(".")
        if field in CORE_KEYS:
            name, key = "", field
        elif not dot:
            raise ValueError(f"没有这个字段: {field}")
        if not condition or not condition.keys() <= OPERATORS.keys():
            raise ValueError(f"条件写错了: {field}: {condition}")

        tests = ["name = ?", "key = ?"]
        params += [name, key]
        for operator, operand in condition.items():
            type = "= 'text'" if isinstance(operand, str) else "<> 'text'"
            tests.append(OPERATORS[operator].format(type=type))
            params.append(json.dumps(operand) if operator == "any" else operand)
        clauses.append(f"id IN (SELECT id FROM fields WHERE {' AND '.join(tests)})")
    return " AND ".join(clauses), params


@contextmanager
def open_index(path: Path) -> Generator[sqlite3.Connection]:
    """打开索引, 正常退出时提交, 出错时回滚"""

    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        yield db


def index_meta(db: sqlite3.Connection, id: str, meta: dict[str, str]) -> None:
    """写入 core 自己的字段"""

    rows = [(id, "", key, value) for key, value in {"id": id, **meta}.items()]
    db.executemany("INSERT INTO fields VALUES (?, ?, ?, ?)", rows)


def index_text(db: sqlite3.Connection, id: str, blocks: list[Block]) -> None:
    """写入正文, 再次写入即覆盖"""

    rows = [(id, n, " ".join(bigrams(b.text)), " ".join(parts(b.text))) for n, b in enumerate(blocks)]
    db.execute("DELETE FROM blocks WHERE id = ?", (id,))
    db.executemany("INSERT INTO blocks VALUES (?, ?, ?, ?)", rows)


def index_desc(db: sqlite3.Connection, id: str, name: str, records: list[dict[str, JsonValue]]) -> None:
    """写入一种描述, 再次写入即覆盖"""

    rows = []
    for record in records:
        for key, value in record.items():
            values = value if isinstance(value, list) else [value]
            rows += [(id, name, key, v) for v in values if isinstance(v, str | int | float)]

    db.execute("DELETE FROM fields WHERE id = ? AND name = ?", (id, name))
    db.executemany("INSERT INTO fields VALUES (?, ?, ?, ?)", rows)


class Core:
    """一个文件库"""

    def __init__(self, storage: Path, index: Path) -> None:
        """打开文件库, 不存在时在首次写入时创建

        参数
        - storage: 存储目录, 唯一的持久数据
        - index: 索引文件, 可以用 rebuild 从存储重建
        """

        self._storage = storage
        self._index = index

    def put(self, file: Path) -> str:
        """放入新文件, 写完 meta.json 才算存在"""

        id = uuid4().hex
        folder = self._storage / id
        folder.mkdir(parents=True)

        shutil.copyfile(file, folder / "raw")
        meta = {"name": file.name, "created_at": datetime.now(UTC).isoformat(timespec="microseconds")}
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        with open_index(self._index) as db:
            index_meta(db, id, meta)
        return id

    @overload
    def get(self, id: str) -> File: ...
    @overload
    def get(self, id: str, part: Literal["raw"]) -> BinaryIO: ...
    @overload
    def get(self, id: str, part: Literal["text"], blocks: tuple[int, int] | None = None) -> list[Block]: ...
    def get(
        self, id: str, part: Literal["raw", "text"] | None = None, blocks: tuple[int, int] | None = None
    ) -> File | BinaryIO | list[Block]:
        """读取文件, 默认返回元信息

        参数
        - part: "raw" 返回原件的文件流, 用完要关闭, "text" 返回正文
        - blocks: 正文块的下标范围, 含头不含尾, 越界的部分忽略
        """

        folder = self._storage / id
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        if part == "raw":
            return (folder / "raw").open("rb")

        if part == "text":
            text = BLOCKS.validate_json((folder / "text.json").read_bytes())
            start, end = blocks or (0, len(text))
            return text[max(start, 0) : max(end, 0)]

        desc = {file.stem: json.loads(file.read_text(encoding="utf-8")) for file in folder.glob("desc/*.json")}
        return File(id=id, desc=desc, **meta)

    def delete(self, id: str) -> None:
        """删除原件, 正文和描述, 中断后可以再删一次"""

        with open_index(self._index) as db:
            db.execute("DELETE FROM blocks WHERE id = ?", (id,))
            db.execute("DELETE FROM fields WHERE id = ?", (id,))

        folder = self._storage / id
        (folder / "meta.json").unlink(missing_ok=True)
        if folder.exists():
            shutil.rmtree(folder)

    def describe(self, id: str, name: str, records: list[dict[str, JsonValue]]) -> None:
        """写入一种描述, 再次写入即覆盖, 嵌套对象只保存, 不能筛选"""

        if not name.isidentifier():
            raise ValueError(f"描述的名称只能用文字, 数字和下划线: {name}")

        folder = self._storage / id / "desc"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

        with open_index(self._index) as db:
            index_desc(db, id, name, records)

    def search(self, query: str, where: Where, k: int) -> list[Hit]:
        """在 where 范围内按最相关的块给文件排序, 返回前 k 个"""

        scope, params = where_expression(where)
        expression = match_expression(query)
        if not expression:
            return []

        with open_index(self._index) as db:
            sql = f"SELECT id, n FROM blocks WHERE blocks MATCH ? AND {scope} ORDER BY rank"
            rows = db.execute(sql, (expression, *params)).fetchall()

        matched: dict[str, list[int]] = {}
        for id, n in rows:
            matched.setdefault(id, []).append(n)

        hits = []
        for id, numbers in list(matched.items())[:k]:
            blocks = self.get(id, "text")
            matches = [Match(n=n, text=blocks[n].text, at=blocks[n].at) for n in numbers]
            hits.append(Hit(**self.get(id).model_dump(), blocks=matches))
        return hits

    def list(self, where: Where, cursor: str | None = None) -> Page:
        """分页列出文件, 包括还没解析的"""

        scope, params = where_expression(where)
        if cursor:
            scope += " AND (value, id) < (?, ?)"
            params += cursor.split("/")

        with open_index(self._index) as db:
            sql = f"""
                SELECT value, id FROM fields WHERE name = '' AND key = 'created_at' AND {scope}
                ORDER BY value DESC, id DESC LIMIT ?
            """
            rows = db.execute(sql, (*params, PAGE_SIZE + 1)).fetchall()

        page = rows[:PAGE_SIZE]
        return Page(files=[self.get(id) for _, id in page], cursor="/".join(page[-1]) if len(rows) > PAGE_SIZE else None)


def process(core: Core, id: str) -> None:
    """解析并写入索引, 先写 text.json, 索引丢了才能重建"""

    folder = core._storage / id
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    blocks = parse(folder / "raw", meta["name"])
    (folder / "text.json").write_bytes(BLOCKS.dump_json(blocks))
    with open_index(core._index) as db:
        index_text(db, id, blocks)


def rebuild(core: Core) -> None:
    """从存储重建索引, 中断时旧索引不变"""

    with open_index(core._index) as db:
        db.execute("DELETE FROM blocks")
        db.execute("DELETE FROM fields")
        for file in core._storage.glob("*/meta.json"):
            folder = file.parent
            index_meta(db, folder.name, json.loads(file.read_text(encoding="utf-8")))
            for desc in folder.glob("desc/*.json"):
                index_desc(db, folder.name, desc.stem, json.loads(desc.read_text(encoding="utf-8")))
            if (folder / "text.json").exists():
                index_text(db, folder.name, BLOCKS.validate_json((folder / "text.json").read_bytes()))

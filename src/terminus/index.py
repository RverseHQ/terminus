import json
import re
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

from pydantic import JsonValue

from terminus.models import Location, Match, Status, Text, Where

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (key INTEGER PRIMARY KEY, id, n, text, at);
CREATE INDEX IF NOT EXISTS blocks_by_id ON blocks (id, n);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(
    bigrams, parts,
    content = '', contentless_delete = 1,
    tokenize = "unicode61 tokenchars '-_./'"
);
CREATE TABLE IF NOT EXISTS fields (id, name, key, value);
CREATE INDEX IF NOT EXISTS fields_by_value ON fields (name, key, value);
CREATE INDEX IF NOT EXISTS fields_by_id ON fields (id, name);
"""
"""blocks 一块一行, n 是块在文本中的下标, 存一份原文, 搜索时就不用读整份 text.json

words 是 blocks 的全文索引, 每块带上文件名和所在标题, rowid 等于 key, 只存词不存内容, tokenchars 防止编号被 FTS5 再拆开

fields 一个值一行, value 不声明类型, 数字和文本才能各自保持原样, core 自己的字段 name 为空
"""

OPERATORS = {
    "any": "value IN (SELECT value FROM json_each(?))",
    "gte": "value >= ? AND typeof(value) {type}",
    "lte": "value <= ? AND typeof(value) {type}",
}
"""筛选方式, SQLite 认为文本总是大于数字, 所以范围只跟同类的值比"""

CORE_KEYS = {"id", "name", "created_at", "type", "status"}
"""可以筛选的 core 字段"""

TERM_WEIGHT = 5
"""bm25 的列权重, FTS5 的 k1 写死为 1.2, 调大权重等于调小 k1, 命中的词多比一个词重复多次更靠前"""

CANDIDATES = 1000
"""先只看最相关的这么多块, 逐块查所属文档很慢"""

PAGE_SIZE = 100
"""每页文档数"""

TOKEN = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:[-_./][a-z0-9]+)*")
"""一串连续汉字, 或一个英文词, 编号, 数字"""


def plain(markdown: str) -> str:
    """去掉 Markdown 记号, 被格内换行隔开的汉字接回来, 免得搜不到"""

    text = re.sub(r"!\[图片\]|\[\^[^\]]+\]|~~|\\", "", markdown)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s*<br>\s*(?=[\u4e00-\u9fff])", "", text)
    return text.replace("<br>", " ")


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
    """写入新文档的元信息, 状态从 pending 开始"""

    rows = [(id, "", key, value) for key, value in {"id": id, **meta, "status": Status.PENDING}.items()]
    db.executemany("INSERT INTO fields VALUES (?, ?, ?, ?)", rows)


def remove_blocks(db: sqlite3.Connection, id: str) -> None:
    """移除文档的块"""

    db.execute("DELETE FROM words WHERE rowid IN (SELECT key FROM blocks WHERE id = ?)", (id,))
    db.execute("DELETE FROM blocks WHERE id = ?", (id,))


def index_text(db: sqlite3.Connection, id: str, parsed: Text) -> None:
    """写入文本和它的状态, 再次写入即覆盖, 文档已被删除时什么也不写"""

    status = Status.FAILED if parsed.error else Status.READY
    updated = db.execute("UPDATE fields SET value = ? WHERE id = ? AND name = '' AND key = 'status'", (status, id))
    if not updated.rowcount:
        return

    db.execute("DELETE FROM fields WHERE id = ? AND name = '' AND key = 'type'", (id,))
    db.execute("INSERT INTO fields VALUES (?, '', 'type', ?)", (id, parsed.type))

    remove_blocks(db, id)
    (name,) = db.execute("SELECT value FROM fields WHERE id = ? AND name = '' AND key = 'name'", (id,)).fetchone()
    for n, block in enumerate(parsed.blocks):
        row = (id, n, block.text, block.at.model_dump_json())
        key = db.execute("INSERT INTO blocks (id, n, text, at) VALUES (?, ?, ?, ?)", row).lastrowid
        text = plain("\n".join([name, *block.at.headings, block.text]))
        words = (key, " ".join(bigrams(text)), " ".join(parts(text)))
        db.execute("INSERT INTO words (rowid, bigrams, parts) VALUES (?, ?, ?)", words)


def index_desc(db: sqlite3.Connection, id: str, name: str, records: list[dict[str, JsonValue]]) -> None:
    """写入一种描述, 再次写入即覆盖"""

    rows = []
    for record in records:
        for key, value in record.items():
            values = value if isinstance(value, list) else [value]
            rows += [(id, name, key, v) for v in values if isinstance(v, str | int | float)]

    db.execute("DELETE FROM fields WHERE id = ? AND name = ?", (id, name))
    db.executemany("INSERT INTO fields VALUES (?, ?, ?, ?)", rows)


def unindex(db: sqlite3.Connection, id: str) -> None:
    """移除文档的全部内容"""

    remove_blocks(db, id)
    db.execute("DELETE FROM fields WHERE id = ?", (id,))


def clear_index(db: sqlite3.Connection) -> None:
    """清空索引"""

    db.execute("DELETE FROM blocks")
    db.execute("DELETE FROM words")
    db.execute("DELETE FROM fields")


def find_state(db: sqlite3.Connection, id: str) -> tuple[Status, str | None]:
    """文本的状态和格式, 索引里没有就是还搜不到, 算作 pending"""

    rows = db.execute("SELECT key, value FROM fields WHERE id = ? AND name = ''", (id,))
    fields = dict(rows.fetchall())
    return Status(fields.get("status", Status.PENDING)), fields.get("type")


def find_pending(db: sqlite3.Connection) -> list[str]:
    """还没处理完的文档 id"""

    rows = db.execute("SELECT id FROM fields WHERE name = '' AND key = 'status' AND value = ?", (Status.PENDING,))
    return [id for (id,) in rows]


def find_blocks(db: sqlite3.Connection, query: str, where: Where, k: int, blocks: int) -> dict[str, list[Match]]:
    """按最相关的块给文档排序, 返回前 k 个文档的 id 和各自最相关的几块"""

    scope, params = where_expression(where)
    expression = match_expression(query)
    if not expression:
        return {}

    ranked = f"SELECT rowid, bm25(words, {TERM_WEIGHT}, {TERM_WEIGHT}) AS score FROM words WHERE words MATCH ?"
    matched: dict[str, list[int]] = {}
    for source in (f"{ranked} ORDER BY score, rowid LIMIT {CANDIDATES}", ranked):  # 凑不够 k 个文档才看全部
        matched.clear()
        sql = f"""
            SELECT id, key FROM ({source}) AS hits JOIN blocks ON key = hits.rowid
            WHERE {scope} ORDER BY score, id, n
        """
        for id, key in db.execute(sql, (expression, *params)):
            matched.setdefault(id, []).append(key)
        if len(matched) >= k:
            break
    return {id: [read_match(db, key) for key in keys[:blocks]] for id, keys in list(matched.items())[:k]}


def read_match(db: sqlite3.Connection, key: int) -> Match:
    """读出命中的块"""

    n, text, at = db.execute("SELECT n, text, at FROM blocks WHERE key = ?", (key,)).fetchone()
    return Match(n=n, text=text, at=Location.model_validate_json(at))


def find_documents(db: sqlite3.Connection, where: Where, cursor: str | None) -> tuple[list[str], str | None]:
    """按放入时间从新到旧, 返回一页文档的 id 和下一页的 cursor"""

    scope, params = where_expression(where)
    if cursor:
        scope += " AND (value, id) < (?, ?)"
        params += cursor.split("/")

    sql = f"""
        SELECT value, id FROM fields WHERE name = '' AND key = 'created_at' AND {scope}
        ORDER BY value DESC, id DESC LIMIT ?
    """
    rows = db.execute(sql, (*params, PAGE_SIZE + 1)).fetchall()
    page = rows[:PAGE_SIZE]
    return [id for _, id in page], "/".join(page[-1]) if len(rows) > PAGE_SIZE else None

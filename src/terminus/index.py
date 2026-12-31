import json
import re
import sqlite3
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager
from hashlib import md5
from itertools import islice
from pathlib import Path, PurePath

from pydantic import JsonValue

from terminus.errors import StaleIndex
from terminus.models import Block, Location, Match, Status, Text, Where
from terminus.words import any_of, bigrams, match_expression, parts, plain, visible

SCHEMA = """
CREATE TABLE texts (key INTEGER PRIMARY KEY, digest UNIQUE, text, headings);
CREATE TABLE blocks (id, n, key INTEGER, page, PRIMARY KEY (id, n)) WITHOUT ROWID;
CREATE INDEX blocks_by_key ON blocks (key, id);
CREATE VIRTUAL TABLE words USING fts5(
    bigrams, parts,
    content = '', contentless_delete = 1,
    tokenize = "unicode61 tokenchars '-_./'"
);
CREATE TABLE fields (id, name, key, value);
CREATE INDEX fields_by_value ON fields (name, key, value);
CREATE INDEX fields_by_id ON fields (id, name)
"""
"""texts 一种块一行, 文字和所在标题都相同就是同一种, 几千份合同里一样的条款只存一次

blocks 说明每份文档的第 n 块是哪一种, 搜索时就不用读整份 text.json

words 是 texts 的全文索引, rowid 等于 key, 只存词不存内容, tokenchars 防止编号被 FTS5 再拆开

fields 一个值一行, value 不声明类型, 数字和文本才能各自保持原样, core 自己的字段 name 为空
"""

VERSION = 2
"""表结构的版本, 改了 SCHEMA 或写入 words 的内容就加一"""

NAME = -1
"""文件名也是文档的一块, 只用来找到文档, 不返回"""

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

HITS = f"SELECT rowid AS key, bm25(words, {TERM_WEIGHT}, {TERM_WEIGHT}) AS score FROM words WHERE words MATCH ?"
"""命中了哪些种块, 各有多相关, 分数越小越相关"""

CANDIDATES = 1000
"""先只看最相关的这么多种块, 全部看一遍很慢"""

PAGE_SIZE = 100
"""每页文档数"""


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
def open_index(path: Path, clear: bool = False) -> Generator[sqlite3.Connection]:
    """打开索引, 正常退出时提交, 出错时回滚, clear 时先清空, 旧版本的索引只能这样打开"""

    with closing(sqlite3.connect(path)) as db, db:
        (version,) = db.execute("PRAGMA user_version").fetchone()
        if clear or version != VERSION:
            create_tables(db, clear)
        yield db


def create_tables(db: sqlite3.Connection, clear: bool) -> None:
    """建表, 和之后的写入在同一个事务里"""

    db.execute("BEGIN IMMEDIATE")
    (version,) = db.execute("PRAGMA user_version").fetchone()
    tables = db.execute("SELECT name FROM sqlite_master WHERE name IN ('texts', 'blocks', 'words', 'fields')").fetchall()
    if version == VERSION and not clear:
        return  # 刚被另一个进程建好
    if tables and not clear:
        raise StaleIndex("索引是别的版本的 terminus 建的, 用 rebuild(library) 从存储重建")

    for (table,) in tables:
        db.execute(f"DROP TABLE {table}")
    for statement in SCHEMA.split(";"):
        db.execute(statement)
    db.execute(f"PRAGMA user_version = {VERSION}")


def index_meta(db: sqlite3.Connection, id: str, meta: dict[str, str]) -> None:
    """写入新文档的元信息, 状态从 pending 开始"""

    rows = [(id, "", key, value) for key, value in {"id": id, **meta, "status": Status.PENDING}.items()]
    db.executemany("INSERT INTO fields VALUES (?, ?, ?, ?)", rows)


def write_blocks(db: sqlite3.Connection, id: str, blocks: dict[int, Block]) -> None:
    """写入文档的块, 再次写入即覆盖"""

    replaced = {key for (key,) in db.execute("DELETE FROM blocks WHERE id = ? RETURNING key", (id,))}
    for n, block in blocks.items():
        key = write_text(db, block.text, block.at.headings)
        db.execute("INSERT INTO blocks VALUES (?, ?, ?, ?)", (id, n, key, block.at.page))

    for key in replaced:
        if not db.execute("SELECT 1 FROM blocks WHERE key = ?", (key,)).fetchone():
            db.execute("DELETE FROM texts WHERE key = ?", (key,))
            db.execute("DELETE FROM words WHERE rowid = ?", (key,))


def write_text(db: sqlite3.Connection, text: str, headings: list[str]) -> int:
    """写入一种块, 已经有了就不重复写, 返回它的 key"""

    joined = json.dumps(headings, ensure_ascii=False)
    digest = md5(f"{joined}{text}".encode()).digest()
    known = db.execute("SELECT key FROM texts WHERE digest = ?", (digest,)).fetchone()
    if known:
        return known[0]

    sql = "INSERT INTO texts (digest, text, headings) VALUES (?, ?, ?) RETURNING key"
    (key,) = db.execute(sql, (digest, text, joined)).fetchone()
    line = plain("\n".join([*headings, text]))
    words = (key, " ".join(bigrams(line)), " ".join(parts(line)))
    db.execute("INSERT INTO words (rowid, bigrams, parts) VALUES (?, ?, ?)", words)
    return key


def index_text(db: sqlite3.Connection, id: str, parsed: Text) -> None:
    """写入文本和它的状态, 再次写入即覆盖, 文档已被删除时什么也不写"""

    status = Status.FAILED if parsed.error else Status.READY
    updated = db.execute("UPDATE fields SET value = ? WHERE id = ? AND name = '' AND key = 'status'", (status, id))
    if not updated.rowcount:
        return

    db.execute("DELETE FROM fields WHERE id = ? AND name = '' AND key = 'type'", (id,))
    db.execute("INSERT INTO fields VALUES (?, '', 'type', ?)", (id, parsed.type))

    blocks = dict(enumerate(parsed.blocks))
    if not parsed.error:
        (name,) = db.execute("SELECT value FROM fields WHERE id = ? AND name = '' AND key = 'name'", (id,)).fetchone()
        blocks[NAME] = Block(text=name, at=Location(page=None, headings=[PurePath(name).stem]))
    write_blocks(db, id, blocks)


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

    write_blocks(db, id, {})
    db.execute("DELETE FROM fields WHERE id = ?", (id,))


def merge_words(db: sqlite3.Connection) -> None:
    """合并全文索引里零散的段, 搜索能快一到两成"""

    db.execute("INSERT INTO words (words) VALUES ('optimize')")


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

    expression = match_expression(query)
    if not expression:
        return {}

    scope, params = where_expression(where)
    scope = f"SELECT id FROM fields WHERE {scope}"
    allowed = {id for (id,) in db.execute(scope, params)}
    k = min(k, len(allowed))
    if not k:
        return {}

    ids = rank_documents(db, db.execute(f"{HITS} ORDER BY score LIMIT {CANDIDATES}", (expression,)), allowed, k)
    if len(ids) < k:  # 最相关的块集中在几个文档里, 或者大多在范围外
        inside = f"+rowid IN (SELECT key FROM blocks WHERE id IN ({scope}))"  # 加号让 FTS5 只扫一遍, 而不是逐个 rowid 查
        ids = rank_documents(db, db.execute(f"{HITS} AND {inside} ORDER BY score", (expression, *params)), allowed, k)
    return read_matches(db, query, ids, blocks)


def rank_documents(db: sqlite3.Connection, hits: Iterable[tuple[int, float]], allowed: set[str], k: int) -> list[str]:
    """文档的分数就是最相关一块的分数, hits 从好到差, 同分按 id, 结果就和入库顺序无关"""

    found: dict[str, float] = {}
    for key, score in hits:
        if len(found) >= k and score > max(found.values()):
            break
        owners = (id for (id,) in db.execute("SELECT DISTINCT id FROM blocks WHERE key = ? ORDER BY id", (key,)))
        for id in islice((id for id in owners if id in allowed), k):
            found.setdefault(id, score)
    return sorted(found, key=lambda id: (found[id], id))[:k]


def read_matches(db: sqlite3.Connection, query: str, ids: list[str], limit: int) -> dict[str, list[Match]]:
    """读出每个文档里最相关的几块"""

    chosen = "SELECT key FROM blocks WHERE id IN (SELECT value FROM json_each(?))"
    sql = f"""
        WITH hits AS MATERIALIZED ({HITS} AND +rowid IN ({chosen}))
        SELECT id, n, text, page, headings FROM hits CROSS JOIN blocks USING (key) CROSS JOIN texts USING (key)
        WHERE id IN (SELECT value FROM json_each(?)) AND n <> {NAME} ORDER BY score, n
    """
    matches: dict[str, list[Match]] = {id: [] for id in ids}
    for id, n, text, page, headings in db.execute(sql, (any_of(query), json.dumps(ids), json.dumps(ids))):
        if len(matches[id]) < limit:
            matches[id].append(Match(n=n, text=text, at=Location(page=page, headings=json.loads(headings))))
    return matches


def scan_blocks(db: sqlite3.Connection, pattern: re.Pattern[str], where: Where) -> dict[str, list[Match]]:
    """逐块比对原文, 不经过全文索引, 分词会丢掉标点, 文档从新到旧, 块按原文顺序"""

    scope, params = where_expression(where)
    scope = f"SELECT id FROM fields WHERE {scope}"
    inside = f"SELECT key, text FROM texts WHERE key IN (SELECT key FROM blocks WHERE id IN ({scope}))"
    keys = [key for key, text in db.execute(inside, params) if pattern.search(visible(text))]

    sql = f"""
        SELECT id, n, text, page, headings FROM blocks JOIN texts USING (key)
        JOIN (SELECT id, value AS created_at FROM fields WHERE name = '' AND key = 'created_at') USING (id)
        WHERE key IN (SELECT value FROM json_each(?)) AND id IN ({scope}) AND n <> {NAME}
        ORDER BY created_at DESC, id DESC, n
    """
    matches: dict[str, list[Match]] = {}
    for id, n, text, page, headings in db.execute(sql, (json.dumps(keys), *params)):
        matches.setdefault(id, []).append(Match(n=n, text=text, at=Location(page=page, headings=json.loads(headings))))
    return matches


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

import builtins
import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import JsonValue

from terminus.document import Document, check_exists, read_text
from terminus.errors import NotFound
from terminus.index import (
    find_blocks,
    find_documents,
    find_pending,
    find_state,
    index_desc,
    index_meta,
    index_text,
    merge_words,
    open_index,
    scan_blocks,
    unindex,
)
from terminus.models import Match, Status, Where
from terminus.parse import parse
from terminus.words import pattern_of


@dataclass
class Hit:
    """一次命中: 哪个文档, 命中了哪几块"""

    document: Document
    """命中的文档"""
    blocks: list[Match]
    """命中的块, search 最相关的在前, grep 按原文顺序"""


@dataclass
class Page:
    """一页文档"""

    documents: list[Document]
    """新放入的在前"""
    cursor: str | None
    """取下一页用, 最后一页为空"""


class Library:
    """文档库"""

    def __init__(self, storage: Path, index: Path) -> None:
        """打开库, 不存在时在首次写入时创建

        参数
        - storage: 存储目录, 唯一的持久数据
        - index: 索引文件, 可以用 rebuild 从存储重建
        """

        self._storage = storage
        self._index = index

    def _folder(self, id: str) -> Path:
        """文档的目录"""

        folder = self._storage / id
        check_exists(folder)
        return folder

    def put(self, file: Path) -> str:
        """放入文件, 得到新文档, 写完 meta.json 才算存在"""

        with open_index(self._index) as db:  # 旧索引在这里就报错, 不会留下半份文件
            id = uuid4().hex
            folder = self._storage / id
            folder.mkdir(parents=True)

            shutil.copyfile(file, folder / "file")
            meta = {"name": file.name, "created_at": datetime.now(UTC).isoformat(timespec="microseconds")}
            (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            index_meta(db, id, meta)
        return id

    def get(self, id: str) -> Document:
        """读取文档, 附带文本的状态和全部描述"""

        folder = self._folder(id)
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        desc = {file.stem: json.loads(file.read_text(encoding="utf-8")) for file in folder.glob("desc/*.json")}
        with open_index(self._index) as db:
            status, type = find_state(db, id)
        return Document(
            id=id,
            name=meta["name"],
            created_at=datetime.fromisoformat(meta["created_at"]),
            status=status,
            type=type,
            error=read_text(folder).error if status == Status.FAILED else None,
            desc=desc,
            folder=folder,
        )

    def delete(self, id: str) -> None:
        """删除文档和它的三个部分, 中断后可以再删一次"""

        with open_index(self._index) as db:
            unindex(db, id)

        folder = self._storage / id
        (folder / "meta.json").unlink(missing_ok=True)
        if folder.exists():
            shutil.rmtree(folder)

    def describe(self, id: str, name: str, records: builtins.list[dict[str, JsonValue]]) -> None:
        """写入一种描述, 再次写入即覆盖, 嵌套对象只保存, 不能筛选"""

        if not name.isidentifier():
            raise ValueError(f"描述的名称只能用文字, 数字和下划线: {name}")

        folder = self._folder(id) / "desc"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

        with open_index(self._index) as db:
            index_desc(db, id, name, records)

    def search(self, query: str, where: Where, k: int, blocks: int = 10) -> builtins.list[Hit]:
        """在 where 范围内按最相关的块给文档排序

        参数
        - query: 引号里的词必须连着出现, 不比较标点, 其余出现任意一部分即可
        - where: 筛选条件, 不限范围写 {}
        - k: 最多返回几个文档
        - blocks: 每个文档最多带几块, 最相关的在前
        """

        with open_index(self._index) as db:
            matched = find_blocks(db, query, where, k, blocks)

        return [Hit(document=self.get(id), blocks=blocks) for id, blocks in matched.items()]

    def grep(self, pattern: str, where: Where, regex: bool = False) -> builtins.list[Hit]:
        """找出 where 范围内每一个写着 pattern 的块, 新放入的文档在前

        只查得到 ready 的文档里读得出的文字, 不查文件名, 也不查划掉的字

        参数
        - pattern: 默认按原样找, 区分大小写, 写正则要加 regex=True
        - where: 筛选条件, 不限范围写 {}
        - regex: 按正则找, 写得不好的正则会卡住整个进程, 且无法超时中断
        """

        compiled = pattern_of(pattern, regex)
        with open_index(self._index) as db:
            matched = scan_blocks(db, compiled, where)

        return [Hit(document=self.get(id), blocks=blocks) for id, blocks in matched.items()]

    def list(self, where: Where, cursor: str | None = None) -> Page:
        """分页列出文档, 包括还没解析的"""

        with open_index(self._index) as db:
            ids, cursor = find_documents(db, where, cursor)
        return Page(documents=[self.get(id) for id in ids], cursor=cursor)


def process(library: Library, id: str) -> None:
    """解析并写入索引, 失败的文档要重试时也用它"""

    folder = library._folder(id)
    text = parse(folder / "file")
    draft = folder / "text.json.tmp"
    draft.write_text(text.model_dump_json(), encoding="utf-8")
    draft.replace(folder / "text.json")
    with open_index(library._index) as db:
        index_text(db, id, text)


def process_pending(library: Library) -> None:
    """处理所有 pending 的文档, 读不了的标为 failed, 中断后再次运行会接着处理"""

    with open_index(library._index) as db:
        ids = find_pending(db)

    for id in ids:
        folder = library._storage / id
        try:
            if (folder / "text.json").exists():
                with open_index(library._index) as db:
                    index_text(db, id, read_text(folder))
            else:
                process(library, id)
        except NotFound, FileNotFoundError:
            if (folder / "meta.json").exists():
                raise  # 不是因为文档中途被删


def rebuild(library: Library) -> None:
    """从存储重建索引, 中断时旧索引不变"""

    with open_index(library._index, clear=True) as db:
        for file in library._storage.glob("*/meta.json"):
            folder = file.parent
            index_meta(db, folder.name, json.loads(file.read_text(encoding="utf-8")))
            for desc in folder.glob("desc/*.json"):
                index_desc(db, folder.name, desc.stem, json.loads(desc.read_text(encoding="utf-8")))
            if (folder / "text.json").exists():
                index_text(db, folder.name, read_text(folder))
        merge_words(db)

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from pydantic import JsonValue

from terminus.index import (
    clear_index,
    find_blocks,
    find_documents,
    index_desc,
    index_meta,
    index_text,
    open_index,
    unindex,
)
from terminus.models import BLOCKS, Block, Document, Hit, Match, Page, Where
from terminus.parse import parse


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
        """文档的目录, 没有 meta.json 视为不存在, 删除中断时会残留这样的目录"""

        folder = self._storage / id
        if not (folder / "meta.json").exists():
            raise FileNotFoundError(f"文档不存在: {id}")
        return folder

    def put(self, file: Path) -> str:
        """放入文件, 得到新文档, 写完 meta.json 才算存在"""

        id = uuid4().hex
        folder = self._storage / id
        folder.mkdir(parents=True)

        shutil.copyfile(file, folder / "file")
        meta = {"name": file.name, "created_at": datetime.now(UTC).isoformat(timespec="microseconds")}
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        with open_index(self._index) as db:
            index_meta(db, id, meta)
        return id

    def get(self, id: str) -> Document:
        """读取文档, 附带全部描述"""

        folder = self._folder(id)
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        desc = {file.stem: json.loads(file.read_text(encoding="utf-8")) for file in folder.glob("desc/*.json")}
        return Document(id=id, desc=desc, **meta)

    def file(self, id: str) -> BinaryIO:
        """打开文件流, 用完要关闭"""

        return (self._folder(id) / "file").open("rb")

    def text(self, id: str, blocks: tuple[int, int] | None = None) -> list[Block]:
        """读取文本, 默认全部

        参数
        - blocks: 块的下标范围, 含头不含尾, 越界的部分忽略
        """

        text = BLOCKS.validate_json((self._folder(id) / "text.json").read_bytes())
        start, end = blocks or (0, len(text))
        return text[max(start, 0) : max(end, 0)]

    def delete(self, id: str) -> None:
        """删除文档和它的三个部分, 中断后可以再删一次"""

        with open_index(self._index) as db:
            unindex(db, id)

        folder = self._storage / id
        (folder / "meta.json").unlink(missing_ok=True)
        if folder.exists():
            shutil.rmtree(folder)

    def describe(self, id: str, name: str, records: list[dict[str, JsonValue]]) -> None:
        """写入一种描述, 再次写入即覆盖, 嵌套对象只保存, 不能筛选"""

        if not name.isidentifier():
            raise ValueError(f"描述的名称只能用文字, 数字和下划线: {name}")

        folder = self._folder(id) / "desc"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

        with open_index(self._index) as db:
            index_desc(db, id, name, records)

    def search(self, query: str, where: Where, k: int) -> list[Hit]:
        """在 where 范围内按最相关的块给文档排序, 返回前 k 个"""

        with open_index(self._index) as db:
            matched = find_blocks(db, query, where, k)

        hits = []
        for id, numbers in matched.items():
            blocks = self.text(id)
            matches = [Match(n=n, text=blocks[n].text, at=blocks[n].at) for n in numbers]
            hits.append(Hit(**self.get(id).model_dump(), blocks=matches))
        return hits

    def list(self, where: Where, cursor: str | None = None) -> Page:
        """分页列出文档, 包括还没解析的"""

        with open_index(self._index) as db:
            ids, cursor = find_documents(db, where, cursor)
        return Page(documents=[self.get(id) for id in ids], cursor=cursor)


def process(library: Library, id: str) -> None:
    """解析并写入索引, 先写 text.json, 索引丢了才能重建"""

    folder = library._storage / id
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    blocks = parse(folder / "file", meta["name"])
    (folder / "text.json").write_bytes(BLOCKS.dump_json(blocks))
    with open_index(library._index) as db:
        index_text(db, id, blocks)


def rebuild(library: Library) -> None:
    """从存储重建索引, 中断时旧索引不变"""

    with open_index(library._index) as db:
        clear_index(db)
        for file in library._storage.glob("*/meta.json"):
            folder = file.parent
            index_meta(db, folder.name, json.loads(file.read_text(encoding="utf-8")))
            for desc in folder.glob("desc/*.json"):
                index_desc(db, folder.name, desc.stem, json.loads(desc.read_text(encoding="utf-8")))
            if (folder / "text.json").exists():
                index_text(db, folder.name, BLOCKS.validate_json((folder / "text.json").read_bytes()))

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from pydantic import JsonValue

from terminus.errors import NoText, NotFound
from terminus.models import Block, Status, Text


def check_exists(folder: Path) -> None:
    """没有 meta.json 视为不存在, 删除中断时会残留这样的目录"""

    if not (folder / "meta.json").exists():
        raise NotFound(f"文档不存在: {folder.name}")


def read_text(folder: Path) -> Text:
    """读取文档目录里的文本"""

    return Text.model_validate_json((folder / "text.json").read_bytes())


@dataclass
class Document:
    """文档, 字段是取出那一刻的快照, 要改通过库"""

    id: str
    """文档 id"""
    name: str
    """放入时的文件名"""
    created_at: datetime
    """放进 core 的时间, 不是签署或发布时间"""
    status: Status
    """文本的状态"""
    type: str | None
    """文本实际按什么格式解析"""
    error: str | None
    """解析失败的原因"""
    desc: dict[str, list[dict[str, JsonValue]]]
    """业务写的描述, 按名称存放"""
    folder: Path
    """在存储中的目录"""

    def file(self) -> BinaryIO:
        """打开文件流, 用完要关闭"""

        check_exists(self.folder)
        return (self.folder / "file").open("rb")

    def text(self, blocks: tuple[int, int] | None = None) -> list[Block]:
        """读取文本, 默认全部, 没解析完或解析失败时抛 NoText

        参数
        - blocks: 块的下标范围, 含头不含尾, 越界的部分忽略
        """

        check_exists(self.folder)
        if not (self.folder / "text.json").exists():
            raise NoText(f"还没解析完: {self.name}")

        text = read_text(self.folder)
        if text.error:
            raise NoText(f"解析失败: {self.name}: {text.error}")

        start, end = blocks or (0, len(text.blocks))
        return text.blocks[max(start, 0) : max(end, 0)]

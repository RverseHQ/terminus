from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, JsonValue

type Where = dict[str, dict[str, JsonValue]]
"""筛选条件, 例如 {"Access.acl": {"any": ["财务部"]}}, 彼此同时满足"""


class Block(BaseModel):
    """文本块"""

    text: str
    """Markdown"""
    at: dict[str, JsonValue]
    """在文件中的位置, 各格式的字段待定"""


class Text(BaseModel):
    """文本, 也是 text.json 的格式"""

    type: str | None
    """实际按什么格式解析, 认不出时为空"""
    error: str | None = None
    """解析失败的原因"""
    blocks: list[Block]
    """按在文件中的顺序"""


class Status(StrEnum):
    """文本的状态"""

    PENDING = "pending"
    """还没处理完"""
    READY = "ready"
    """已在索引里, 可以检索"""
    FAILED = "failed"
    """解析失败, 不会自动重试"""


class Match(Block):
    """命中的块"""

    n: int
    """在文本中的下标"""


class Document(BaseModel):
    """文档, 附带全部描述"""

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


class Page(BaseModel):
    """一页文档"""

    documents: list[Document]
    """新放入的在前"""
    cursor: str | None
    """取下一页用, 最后一页为空"""


class Hit(Document):
    """命中的文档"""

    blocks: list[Match]
    """命中的块, 最相关的在前"""

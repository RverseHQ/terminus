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


class Match(Block):
    """命中的块"""

    n: int
    """在文本中的下标"""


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

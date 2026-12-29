from pathlib import Path

from terminus.models import Block


def parse(file: Path, name: str) -> list[Block]:
    """从文件读出文本, 存储中的 file 没有扩展名, 所以格式要从 name 看"""

    raise NotImplementedError

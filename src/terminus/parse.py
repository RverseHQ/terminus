from pathlib import Path

from terminus.models import Text


def parse(file: Path, name: str) -> Text:
    """从文件读出文本, 存储中的 file 没有扩展名, 所以格式要从 name 看, 读不出来时把原因写在 error 里"""

    raise NotImplementedError

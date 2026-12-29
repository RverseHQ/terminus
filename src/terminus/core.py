import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, JsonValue

DATA = Path("data")
"""存储根目录"""

TOKEN = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:[-_./][a-z0-9]+)*")
"""一串连续汉字, 或一个英文词, 编号, 数字"""


class Block(BaseModel):
    """正文块"""

    text: str
    """Markdown"""
    at: dict[str, JsonValue]
    """在原件中的位置, 各格式的字段待定"""


def put(file: Path) -> str:
    """放入新文件, 写完 meta.json 才算存在"""

    id = uuid4().hex
    folder = DATA / id
    folder.mkdir(parents=True)

    shutil.copyfile(file, folder / "raw")
    meta = {"name": file.name, "created_at": datetime.now(UTC).isoformat()}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return id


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

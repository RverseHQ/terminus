import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, JsonValue

DATA = Path("data")
"""存储根目录"""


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

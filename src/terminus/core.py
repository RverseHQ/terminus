import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

DATA = Path("data")
"""存储根目录"""


def put(file: Path) -> str:
    """放入新文件, 写完 meta.json 才算存在"""

    id = uuid4().hex
    folder = DATA / id
    folder.mkdir(parents=True)

    shutil.copyfile(file, folder / "raw")
    meta = {"name": file.name, "created_at": datetime.now(UTC).isoformat()}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return id

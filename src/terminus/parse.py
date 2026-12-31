import re
from pathlib import Path

import radiant

from terminus.models import Block, Location, Text

PAGE = re.compile(r"<!-- 第 (\d+) 页 -->")
"""PDF 每页开头的标记"""

HEADING = re.compile(r"(#+) (.*)")
"""标题, Excel 的表名也是"""

DIVIDER = re.compile(r"\|( --- \|)+")
"""表头下面的分隔行"""


def parse(file: Path) -> Text:
    """从文件读出文本, 按内容认格式, 读不出来时把原因写在 error 里"""

    data = file.read_bytes()
    try:
        markdown = radiant.read(data)
    except radiant.ReadError as error:
        return Text(type=None, error=str(error), blocks=[])
    except Exception as error:  # noqa: BLE001 不能让一个文件挡住后面的
        return Text(type=None, error=f"解析器出错: {error!r}", blocks=[])

    return Text(type=detect_type(data), blocks=split_blocks(markdown))


def detect_type(data: bytes) -> str:
    """已经读得出来的文件是哪种格式"""

    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        return "doc"
    return "xlsx" if b"xl/worksheets/" in data else "docx"


def split_blocks(markdown: str) -> list[Block]:
    """一段, 一个标题或表格的一行是一块, 表头带着分隔行"""

    blocks: list[Block] = []
    page: int | None = None
    headings: list[tuple[int, str]] = []
    for line in filter(None, markdown.split("\n")):
        if mark := PAGE.fullmatch(line):
            page = int(mark[1])
        elif DIVIDER.fullmatch(line) and blocks:
            blocks[-1].text += "\n" + line
        else:
            if heading := HEADING.fullmatch(line):
                level = len(heading[1])
                headings = [*(above for above in headings if above[0] < level), (level, heading[2])]
            blocks.append(Block(text=line, at=Location(page=page, headings=[title for _, title in headings])))
    return blocks

import re

TOKEN = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:[-_./][a-z0-9]+)*")
"""一串连续汉字, 或一个英文词, 编号, 数字"""

MARKUP = re.compile(r"[#~\\<\[]")
"""Markdown 记号都带着其中一个字, 多数块没有, 不必清理"""


def plain(markdown: str) -> str:
    """去掉 Markdown 记号, 被格内换行隔开的汉字接回来, 免得搜不到"""

    text = re.sub(r"!\[图片\]|\[\^[^\]]+\]|~~|\\", "", markdown)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s*<br>\s*(?=[\u4e00-\u9fff])", "", text)
    return text.replace("<br>", " ")


def visible(markdown: str) -> str:
    """人看到的现行文字, 不含划掉的和 Markdown 记号"""

    if not MARKUP.search(markdown):
        return markdown
    return plain(re.sub(r"^#+ |~~.*?~~", "", markdown))


def pattern_of(query: str, regex: bool) -> re.Pattern[str]:
    """转成在 visible 上匹配的正则, 按原样找时可以直接用块里的 Markdown"""

    source = query if regex else re.escape(visible(query))
    if not source:
        raise ValueError(f"没有要找的文字: {query!r}")
    try:
        return re.compile(source)
    except re.error as error:
        raise ValueError(f"正则写错了: {query}: {error}") from error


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


def any_of(query: str) -> str:
    """转成 FTS5 查询, 任一出现即可"""

    loose = re.sub(r'"[^"]+"', " ", query)
    return " OR ".join(exact_phrases(query) + [f'"{token}"' for token in bigrams(loose) + parts(loose)])


def match_expression(query: str) -> str:
    """转成 FTS5 查询, 引号内必须原样出现, 其余任一出现即可"""

    return " AND ".join([*exact_phrases(query), f"({any_of(query)})"]) if any_of(query) else ""


def exact_phrases(query: str) -> list[str]:
    """引号里的内容"""

    return [f'"{" ".join(tokens)}"' for phrase in re.findall(r'"([^"]+)"', query) if (tokens := bigrams(phrase))]

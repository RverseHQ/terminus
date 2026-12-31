<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
  <img src="assets/logo-light.svg" width="160" alt="">
</picture>

# terminus

*圆没有尽头。*[^terminus]

</div>

放入文件，就能按内容找到它们。支持 docx、doc、xlsx 和 PDF，由 [radiant](https://github.com/RverseHQ/radiant) 读出文字，用 BM25 检索。

它不知道什么是合同、部门或权限：业务给文档附上自己的描述，再用描述收窄搜索范围。

```python
from pathlib import Path

from terminus import Library, process_pending

library = Library(storage=Path("data/storage"), index=Path("data/index.db"))

id = library.put(Path("采购合同.docx"))
library.describe(id, "Access", [{"acl": ["财务部"]}])
process_pending(library)

for hit in library.search("违约责任 逾期付款", where={"Access.acl": {"any": ["财务部"]}}, k=5):
    for block in hit.blocks:
        print(hit.document.name, block.at.page, block.at.headings, block.text)
```

需要 Python 3.14：

```sh
uv add git+https://github.com/RverseHQ/terminus
```

## 解析在后台进行

`put` 存好文件就返回。另开一个进程反复调用 `process_pending`，它处理完所有等待的文档就返回，中断后再运行会接着做。

| `document.status` | 含义 | `document.text()` |
|---|---|---|
| `pending` | 还没处理完，搜不到 | 抛 `NoText` |
| `ready` | 可以检索 | 返回全部块 |
| `failed` | 读不了，原因在 `document.error`，不自动重试 | 抛 `NoText` |

要重试失败的文档，调用 `process(library, id)`。索引坏了或丢了，用 `rebuild(library)` 从存储重建。升级后遇到 `StaleIndex`，说明索引的结构变了，也用它重建，不用重新解析。

## 搜索

- 引号里的词必须连着出现：`'"违约责任" 付款'`。标点不参与比较，要一字不差就用 `grep`
- `where` 必须传，不限范围写 `{}`。条件有 `any`、`gte`、`lte`，同时满足才算
- 文件名和所在标题也参与搜索，所以文件要起能说明内容的名字
- 每个命中是一个文档，默认带最相关的 10 块，用 `blocks` 改。只有文件名命中时没有块
- 在一个文档里接着找，用 `where={"id": {"any": [id]}}`
- 想看命中处的上下文，用 `document.text(blocks=(block.n - 5, block.n + 5))`

## 查找

`search` 给出最相关的几个文档，`grep` 给出写着这段文字的每一块，不排名，也不限数量：

```python
library.grep("0.05%", where={})
library.grep(r"\d+(\.\d+)?%", where={}, regex=True)
```

- 默认按原样找，区分大小写，写正则要加 `regex=True`
- 不查文件名，也不查划掉的字
- 没找到不等于没有：没解析完的、解析失败的文档和扫描页都查不到
- 写得不好的正则会卡住整个进程，而且无法超时中断。正则来自用户或 LLM 时，放到单独的进程里跑
- 每次都逐块扫描，八千多份文档约 2 秒，用 `where` 缩小范围会快很多

概念见 [CONTEXT.md](CONTEXT.md)，设计和取舍见 [design.html](design.html)。

[^terminus]: “A circle has no end.” 阿西莫夫《第二基地》，寻找第二基地的线索。端点星（Terminus）是第一基地所在，悬在银河边缘。书里凭一句话，寻遍银河；terminus 凭几个词，寻遍文件。

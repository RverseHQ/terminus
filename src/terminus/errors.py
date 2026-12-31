class NotFound(Exception):
    """没有这个文档"""


class NoText(Exception):
    """文档还没有文本, 消息说明是没解析完还是解析失败"""


class StaleIndex(Exception):
    """索引是别的版本建的, 要用 rebuild 重建"""

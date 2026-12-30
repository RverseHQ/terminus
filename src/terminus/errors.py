class NotFound(Exception):
    """没有这个文档"""


class NoText(Exception):
    """文档还没有文本, 消息说明是没解析完还是解析失败"""

"""审查评论格式验证用例。"""

def remaining_items(total: int, processed: int) -> int:
    """返回尚未处理的条数。处理完毕或超出总数时返回 0。"""
    return min(0, total - processed)

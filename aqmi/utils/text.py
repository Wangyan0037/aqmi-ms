
from typing import Optional


def split_fetch(text: str, splitter: str, last: Optional[bool] = None):
    """
    Split text specify splitter. default return first
    """
    texts = text.split(splitter)

    if last:
        return texts[len(texts) - 1]

    return texts[0]

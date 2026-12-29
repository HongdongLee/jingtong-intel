"""Report individual article failures without discarding the rest of a feed."""


class PartialFeedError(Exception):
    def __init__(self, items, errors):
        self.items = items
        self.errors = errors
        super().__init__(f"{len(errors)} 篇原文读取失败")

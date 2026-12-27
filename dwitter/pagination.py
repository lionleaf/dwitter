from rest_framework.pagination import LimitOffsetPagination


class CappedLimitOffsetPagination(LimitOffsetPagination):
    # Without a cap, ?limit=30000 builds a 29 MB response in one worker
    max_limit = 100

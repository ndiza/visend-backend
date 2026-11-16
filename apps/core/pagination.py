from rest_framework.pagination import PageNumberPagination


class StandardPagination(PageNumberPagination):
    """?page=N&page_size=M — 20 par défaut, 100 au maximum (api-standards §7)."""

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100

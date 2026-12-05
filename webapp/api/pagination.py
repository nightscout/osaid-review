from django.conf import settings
from rest_framework.pagination import PageNumberPagination


class Pages(PageNumberPagination):
    """`?page=N`, as the pages have it, PULLS_PAGE_SIZE to a page unless `?page_size=` asks for
    fewer or more (at most 200)."""

    page_size_query_param = "page_size"
    max_page_size = 200

    def get_page_size(self, request):
        self.page_size = settings.PULLS_PAGE_SIZE
        return super().get_page_size(request)

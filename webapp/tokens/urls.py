from django.urls import path

from . import views

urlpatterns = [
    path("", views.tokens, name="api_tokens"),
    path("<int:token_id>/revoke/", views.revoke, name="api_token_revoke"),
    path("apps/<str:grant>/disconnect/", views.disconnect, name="mcp_disconnect"),
]

from django.urls import path

from . import auth, endpoint, where

urlpatterns = [
    path(where.MCP_PATH.lstrip("/"), endpoint.endpoint, name="mcp"),
    path(where.RESOURCE_METADATA.lstrip("/"), auth.resource_metadata),
    path(where.RESOURCE_METADATA.lstrip("/") + where.MCP_PATH, auth.resource_metadata),
    path(where.SERVER_METADATA.lstrip("/"), auth.server_metadata),
    path(where.AUTHORIZE.lstrip("/"), auth.authorize, name="mcp_authorize"),
    path(where.TOKEN.lstrip("/"), auth.token),
    path(where.REGISTER.lstrip("/"), auth.register),
    path(where.REVOKE.lstrip("/"), auth.revoke),
]

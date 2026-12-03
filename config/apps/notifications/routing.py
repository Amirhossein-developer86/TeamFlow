from django.urls import path

from .consumers import NotificationConsumer

# Included by `config/asgi.py` (the WebSocket twin of `config/urls.py`).
websocket_urlpatterns = [
    path("ws/v1/notifications/", NotificationConsumer.as_asgi()),
]

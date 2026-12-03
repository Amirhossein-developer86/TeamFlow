from rest_framework.routers import SimpleRouter

from . import views

app_name = "notifications"

# notifications/, notifications/<id>/, notifications/unread-count/, notifications/read-all/
router = SimpleRouter()
router.register("", views.NotificationViewSet, basename="notification")

urlpatterns = router.urls

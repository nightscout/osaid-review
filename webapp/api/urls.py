from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("pulls", views.PullViewSet, basename="api-pull")
router.register("runs", views.RunViewSet, basename="api-run")
router.register("autofills", views.AutofillViewSet, basename="api-autofill")
router.register("projects", views.ProjectViewSet, basename="api-project")
router.register("me", views.MeViewSet, basename="api-me")

urlpatterns = router.urls

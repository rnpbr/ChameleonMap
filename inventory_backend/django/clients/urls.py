from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path
from rest_framework import routers

from administration.admin import tenant_admin_site
from administration.map_data.views import MapDataAPIView
from administration.views import (
    Kml_shapeViewSet,
    Links_groupViewSet,
    LinkViewSet,
    ListLanguageOptions,
    LocationViewSet,
    Map_configurationViewSet,
    MenuGroupViewSet,
    MenuViewSet,
    Tag_relationshipViewSet,
    TagViewSet,
)
from utils.password_reset_urls import password_reset_patterns

router = routers.DefaultRouter()
router.register("menugroup", MenuGroupViewSet)

router.register("menu", MenuViewSet)

router.register("tag", TagViewSet)
router.register("location", LocationViewSet)
router.register("link", LinkViewSet)
router.register("linksgroup", Links_groupViewSet)
router.register("kmlshape", Kml_shapeViewSet)
router.register("tagrelationship", Tag_relationshipViewSet)
router.register("settings", Map_configurationViewSet)

urlpatterns = [
    path("tools/", include("tools.urls")),
    path("admin/", tenant_admin_site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("api-auth/", include("rest_framework.urls")),
    path("map-data/", MapDataAPIView.as_view()),
    path("", include(router.urls)),
    path("import/", include("importer.urls")),
    path("atlas/", include("atlas_builder.urls")),
    path("language-options/", ListLanguageOptions.as_view()),
    *password_reset_patterns,
]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

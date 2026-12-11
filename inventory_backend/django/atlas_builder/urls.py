from django.urls import path

from atlas_builder.views import getAtlasFromOpenRANGateway

urlpatterns = [
    path("openran/", getAtlasFromOpenRANGateway),
]

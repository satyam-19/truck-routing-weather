from django.urls import path

from . import views

urlpatterns = [
    path("analyze", views.analyze),
    path("heatmap", views.heatmap),
]

from django.urls import re_path
from . import views

urlpatterns = [
    re_path(r'^id/(?P<dweet_id>[0-9]+)$', views.fullscreen_dweet,
            name='fullscreen_dweet'),
    re_path(r'^blank$', views.blank_dweet, name='blank_dweet'),
]

handler404 = views.handler404

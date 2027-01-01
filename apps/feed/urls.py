from __future__ import annotations

from django.urls import path

from . import views

app_name = "feed"

urlpatterns = [
    path("", views.feed_list, name="list"),
    path("week/", views.feed_week, name="week"),
    path("count/", views.feed_count, name="count"),
    path("read-later/", views.read_later, name="read_later"),
    path("liked/", views.liked, name="liked"),
    path("external/", views.external_saved, name="external"),
    path("add/", views.add_paper, name="add_paper"),
    path("search/", views.search, name="search"),
    path("<str:pmid>/save/", views.toggle_save, name="toggle_save"),
    path("<str:pmid>/like/", views.toggle_like, name="toggle_like"),
    path("<str:pmid>/dismiss/", views.dismiss, name="dismiss"),
]

from django.urls import path

from .views import news_detail, news_list, news_live

urlpatterns = [
    path("", news_list, name="news_list"),
    # Before the slug route: "live" is a word, and would otherwise be
    # read as a story's slug.
    path("live/", news_live, name="news_live"),
    path("<slug:slug>/", news_detail, name="news_detail"),
]
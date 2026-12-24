from django.urls import re_path
from . import views
from .views import HotDweetFeed, NewDweetFeed, RandomDweetFeed
from .views import TopWeekDweetFeed, TopMonthDweetFeed, TopYearDweetFeed, TopAllDweetFeed
from .views import NewHashtagFeed, TopHashtagFeed

urlpatterns = [
    re_path(r'^test/', HotDweetFeed.as_view()),

    re_path(r'^$', HotDweetFeed.as_view(), name='root'),
    re_path(r'^hot$', HotDweetFeed.as_view(), name='hot_feed'),

    # Default top to top of the month
    re_path(r'^top$', TopMonthDweetFeed.as_view(), name='top_feed'),
    re_path(r'^top/week$', TopWeekDweetFeed.as_view(), name='top_feed_week'),
    re_path(r'^top/month$', TopMonthDweetFeed.as_view(), name='top_feed_month'),
    re_path(r'^top/year$', TopYearDweetFeed.as_view(), name='top_feed_year'),
    re_path(r'^top/all$', TopAllDweetFeed.as_view(), name='top_feed_all'),

    re_path(r'^new$', NewDweetFeed.as_view(), name='new_feed'),
    re_path(r'^random$', RandomDweetFeed.as_view(), name='random_feed'),

    re_path(r'^h/(?P<hashtag_name>[\w._]+)$', NewHashtagFeed.as_view(), name='hashtag_feed'),
    re_path(r'^h/(?P<hashtag_name>[\w._]+)/top$',
            TopHashtagFeed.as_view(), name='top_hashtag_feed'),

    re_path(r'^d/(?P<dweet_id>\d+)$',
            views.dweet_show, name='dweet_show'),
    re_path(r'^d/(?P<dweet_id>\d+)/reply$',
            views.dweet_reply, name='dweet_reply'),
    re_path(r'^d/(?P<dweet_id>\d+)/delete$',
            views.dweet_delete, name='dweet_delete'),
    re_path(r'^d/(?P<dweet_id>\d+)/like$', views.like, name='like'),
    re_path(r'^d/(?P<dweet_id>\d+)/report$', views.report_dweet, name='report_dweet'),
    re_path(r'^c/(?P<comment_id>\d+)/report$', views.report_comment, name='report_comment'),

    re_path(r'^e/(?P<dweet_id>\d+)$',
            views.dweet_embed, name='dweet_embed'),


    re_path(r'^dweet$', views.dweet, name='dweet'),
]

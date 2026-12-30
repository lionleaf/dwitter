from django.urls import include, re_path
from django.contrib import admin
from registration.backends.simple.views import RegistrationView
from django.contrib.auth import views as auth_views
from . import views
from . import views_v2
from rest_framework.routers import DefaultRouter
from django.conf import settings


router = DefaultRouter()
router.register(r'comments', views.CommentViewSet)
router.register(r'dweets', views.DweetViewSet)
router.register(r'users', views.UserViewSet)

router_v2 = DefaultRouter()
router_v2.register(r'dweets', views_v2.DweetViewSet)
router_v2.register(r'comments', views_v2.CommentViewSet)
router_v2.register(r'users', views_v2.UserViewSet)

urlpatterns = [
    re_path(r'^admin/', admin.site.urls),

    re_path(r'^accounts/register/$',
            RegistrationView.as_view(success_url='/'),
            name='register'),
    re_path(r'^password/change/$',
            auth_views.PasswordChangeView.as_view(),
            name='password_change'),
    re_path(r'^password/change/done/$',
            auth_views.PasswordChangeDoneView.as_view(),
            name='password_change_done'),
    re_path(r'^password/reset/$',
            auth_views.PasswordResetView.as_view(),
            name='password_reset'),
    re_path(r'^password/reset/done/$',
            auth_views.PasswordResetDoneView.as_view(),
            name='password_reset_done'),
    re_path(r'^password/reset/complete/$',
            auth_views.PasswordResetCompleteView.as_view(),
            name='password_reset_complete'),
    re_path(r'^password/reset/confirm/(?P<uidb64>[0-9A-Za-z]+)-(?P<token>.+)/$',
            auth_views.PasswordResetConfirmView.as_view(),
            name='password_reset_confirm'),
    re_path(r'^accounts/', include('registration.backends.simple.urls')),
    re_path(r'^about$',
            views.about,
            name='about'),


    re_path(r'^accounts/password/reset/confirm', auth_views.PasswordChangeView.as_view()),
    re_path(r'^u/', include('dwitter.user.urls')),
    re_path(r'^', include('dwitter.feed.urls')),
    re_path(r'^api/', include(router.urls)),
    re_path(r'^apiv2beta/api-token-auth/', views_v2.LoginAPI.as_view()),
    re_path(r'^apiv2beta/session-token/$', views_v2.SessionTokenAPI.as_view()),
    re_path(r'^apiv2beta/themes/$', views_v2.ThemesAPI.as_view()),
    re_path(r'^apiv2beta/hashtags/$', views_v2.HashtagsAPI.as_view()),
    re_path(r'^apiv2beta/notifications/'
            r'(?:(?P<action>unread_count|mark_read|clear|follow|unfollow)/)?$',
            views_v2.NotificationsAPI.as_view()),
    re_path(r'^apiv2beta/notifications/(?P<pk>\d+)/$', views_v2.NotificationsAPI.as_view()),
    re_path(r'^apiv2beta/notifications/settings/$', views_v2.NotificationSettingsAPI.as_view()),
    re_path(r'^apiv2beta/notifications/push/(?P<action>subscribe|unsubscribe)/$',
            views_v2.PushSubscriptionsAPI.as_view()),
    re_path(r'^apiv2beta/notifications/unsubscribe/$', views_v2.DigestUnsubscribeAPI.as_view()),
    re_path(r'^apiv2beta/notifications/unsubscribe_newsletter/$',
            views_v2.NewsletterUnsubscribeAPI.as_view()),
    re_path(r'^apiv2beta/notifications/confirm_email/$', views_v2.ConfirmEmailAPI.as_view()),
    re_path(r'^apiv2beta/users/(?P<url_username>[\w.@+-]+)/stats/',
            views_v2.StatsAPI.as_view(), name='stats'),
    re_path(r'^apiv2beta/', include(router_v2.urls)),
]

if settings.DEBUG and not settings.TESTING:
    import debug_toolbar
    urlpatterns = [
        re_path(r'^__debug__/', include(debug_toolbar.urls)),
    ] + urlpatterns

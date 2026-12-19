from django.utils.translation import gettext_lazy as _
from django.contrib import admin
from django.urls import path
from django.contrib.auth.views import LogoutView

from . import transfers, views
from .access import ChangePassword, SignIn, account, administration_login
from .batch import urlpatterns as batch_urls

admin.site.site_header = _("Administration MediaSmith")
admin.site.site_title = "MediaSmith"
admin.site.index_title = _("Gestion de la station")

urlpatterns = [
    path("", views.index),
    path("connexion/", SignIn.as_view(), name="login"),
    path("deconnexion/", LogoutView.as_view(), name="logout"),
    path("compte/", account, name="account"),
    path("compte/mot-de-passe/", ChangePassword.as_view(), name="password_change"),
    path("administration/login/", administration_login),
    path("administration/", admin.site.urls),
    path("api/transfers/", transfers.begin),
    path("api/transfers/<uuid:identity>/", transfers.chunk),
    path("api/transfers/<uuid:identity>/cancel/", transfers.cancel),
    path("api/source/upload/", views.inspect_upload),
    path("api/source/url/", views.inspect_remote),
    path("api/source/youtube/", views.inspect_youtube),
    path("api/jobs/", views.list_jobs),
    path("api/jobs/<uuid:identity>/", views.job_status),
    path("api/jobs/<uuid:identity>/cancel/", views.cancel_job),
    path("api/jobs/<uuid:identity>/plan/", views.export_plan_view),
    path("api/jobs/<uuid:identity>/launch/", views.launch),
    path("api/jobs/<uuid:identity>/cover/", views.upload_cover),
    path("api/jobs/<uuid:identity>/playback/", views.playback),
    path("api/jobs/<uuid:identity>/playback/prepare/", views.queue_playback),
    path("api/jobs/<uuid:identity>/caption/", views.caption_preview),
    path("api/jobs/<uuid:identity>/attachments/<int:index>/", views.attachment),
    path("api/jobs/<uuid:identity>/preview/", views.preview),
    path("api/jobs/<uuid:identity>/preview/create/", views.queue_preview),
    path("api/jobs/<uuid:identity>/sample/<str:version>/", views.sample),
    path("api/jobs/<uuid:identity>/download/", views.download),
] + batch_urls

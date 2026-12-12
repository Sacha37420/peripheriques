from django.urls import path
from rest_framework.routers import SimpleRouter

from . import bridge, cutoff, hook, recordings
from .views import (AdminDeviceListView, AdminDeviceView, DeviceListView, DeviceLoopView,
                    GrantViewSet, MaterielView, MeView)

router = SimpleRouter(trailing_slash=True)
router.register('grants', GrantViewSet, basename='grant')

urlpatterns = [
    path('me/', MeView.as_view()),
    path('devices/', DeviceListView.as_view()),
    path('devices/<str:slug>/loop/', DeviceLoopView.as_view()),
    path('media-auth/', hook.media_auth),
    path('admin/materiel/', MaterielView.as_view()),
    path('admin/devices/', AdminDeviceListView.as_view()),
    path('admin/devices/<str:slug>/', AdminDeviceView.as_view()),
    path('admin/cutoff/', cutoff.CutoffView.as_view()),
    path('bridge/model-cameras/', bridge.model_cameras),
    path('bridge/model-speakers/<str:speaker_id>/loop/', bridge.model_speaker_loop),
    path('recordings/', recordings.RecordingListView.as_view()),
    path('recordings/ticket/', recordings.RecordingTicketView.as_view()),
    path('recordings/stream/', recordings.recording_stream),
    *router.urls,
]

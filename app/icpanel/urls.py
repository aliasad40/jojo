from django.conf import settings
from django.urls import include, path

urlpatterns = [
    path("", include("nms.urls")),  # dashboard at /
    path("", include("core.urls")),
    path("customers/", include("customers.urls")),
    path("radius/", include("radius.urls")),
    path("billing/", include("billing.urls")),
    path("compliance/", include("compliance.urls")),
    path("helpdesk/", include("helpdesk.urls")),
]

if settings.DEBUG:
    from django.conf.urls.static import static

    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

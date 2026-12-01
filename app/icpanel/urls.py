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

    # Development only, and like nginx only the branding folder: CNIC pictures (media/kyc/) stay private.
    urlpatterns += static(settings.MEDIA_URL + "branding/", document_root=f"{settings.MEDIA_ROOT}/branding")

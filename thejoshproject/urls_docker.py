from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.urls import path
from django.views.static import serve

from siteintel.models import USTPermit

from .urls import urlpatterns as application_urls


@login_required(login_url="accounts:login")
def development_permit_image(request, image):
    relative_path = f"ust_permits/{image}"
    media_root = Path(settings.MEDIA_ROOT).resolve()
    target = (media_root / relative_path).resolve()
    if not target.is_relative_to(media_root / "ust_permits") or not target.is_file():
        raise Http404
    if not USTPermit.objects.filter(permit_image=relative_path).exists():
        raise Http404

    return serve(request, target.relative_to(media_root).as_posix(), media_root)


urlpatterns = [
    *application_urls,
    path("media/ust_permits/<path:image>", development_permit_image),
]

"""Static file serving shared by the bundled UI and plugin UIs."""

from fastapi.staticfiles import StaticFiles


class RevalidatingStaticFiles(StaticFiles):
    """UI assets have unversioned URLs (/static/app.js), so without this browsers
    heuristically cache them and keep running old code after an update. no-cache
    still allows caching, but revalidates by ETag on every load (a cheap 304)."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response

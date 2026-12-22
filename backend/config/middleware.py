"""Request-body policy, applied before anything (CSRF checks included) can read a request body.

Django's CSRF check reads `request.POST` for every POST. For multipart and form-encoded bodies that parses the
whole body (spooling uploaded files to disk) before authentication or authorization run, even for anonymous
requests to views protected by csrf_protect. No endpoint here needs those formats:

- multipart/form-data is refused everywhere (IFC uploads are sent as the raw request body);
- application/x-www-form-urlencoded is refused under /api/ (the API speaks JSON; the admin keeps its forms,
  bounded by DATA_UPLOAD_MAX_MEMORY_SIZE);
- other /api/ request bodies are limited to API_MAX_BODY_BYTES by their declared Content-Length, except the
  upload endpoints, which check their own limits after authorization (projects.api.VersionListView,
  documents.api.DocumentListView and RevisionUploadView).

This is application-level protection: it decides from headers, without reading the body. A reverse proxy in
front must still bound body sizes and slow clients (see backend/README.md).
"""

import re

from django.http import JsonResponse

API_MAX_BODY_BYTES = 1024 * 1024
# Raw-body uploads that check their own limit after authorization: IFC versions, document PDFs and their revisions.
UPLOAD_PATH = re.compile(r"^/api/(models/[^/]+/versions|projects/[^/]+/documents|documents/[^/]+/revisions)/$")
BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def declared_length(request) -> int:
    try:
        return int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return 0


class RequestBodyPolicy:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in BODY_METHODS:
            content_type = request.META.get("CONTENT_TYPE", "").split(";")[0].strip().lower()
            api = request.path.startswith("/api/")
            if content_type == "multipart/form-data" or (api and content_type == "application/x-www-form-urlencoded"):
                return JsonResponse(
                    {
                        "code": "unsupported_media_type",
                        "detail": "Form and multipart requests are not accepted. Send JSON, or upload a file as the "
                        "raw request body (Content-Type: application/octet-stream, or application/pdf).",
                    },
                    status=415,
                )
            if api and not UPLOAD_PATH.match(request.path) and declared_length(request) > API_MAX_BODY_BYTES:
                return JsonResponse({"code": "too_large", "detail": "The request body is too large."}, status=413)
        return self.get_response(request)

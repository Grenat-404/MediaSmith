"""The only request handler offered to yt-dlp in production."""

import http.client
from types import SimpleNamespace
from urllib import request as urllib

from django.conf import settings
from yt_dlp import YoutubeDL
from yt_dlp.networking._urllib import HTTPHandler, RedirectHandler, UrllibRH
from yt_dlp.networking.common import Response
from yt_dlp.networking.exceptions import HTTPError, RequestError, TransportError

from . import remote
from .errors import MediaError


class PinnedHTTPS(HTTPHandler):
    def https_open(self, request):
        try:
            _, host, port = remote.youtube_target(request.full_url)
            addresses = remote.public_addresses(host, port)
        except (MediaError, OSError) as exc:
            raise RequestError(str(exc)) from exc

        def connection(_host, **kwargs):
            return remote.pin_connection(http.client.HTTPSConnection(host, port, **kwargs), port, addresses)

        return self.do_open(connection, request, context=self._context)

    def https_request(self, request):
        request.remove_header("Accept-encoding")
        request.add_unredirected_header("Accept-Encoding", "identity")
        return super().http_request(request)

    def https_response(self, request, response):
        if response.status in remote.REDIRECTS:
            # urllib otherwise drains the redirect body without a size argument.
            response.read = lambda *args: b""
            return response
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            response.close()
            raise RequestError("YouTube a renvoyé une réponse compressée inattendue.")
        return response

    def http_open(self, request):
        raise RequestError("Les connexions YouTube doivent utiliser HTTPS.")


class BoundedResponse(Response):
    def __init__(self, response, transfer=None):
        super().__init__(response, response.url, response.headers, response.status, response.reason, response.extensions)
        self.remaining = settings.MAX_INPUT_BYTES
        self.transfer = transfer

    def read(self, amt=None):
        # Extraction reads whole metadata responses. Media downloaders read blocks.
        limit = min(self.remaining, 16 * 1024**2) if amt is None or amt < 0 else self.remaining
        if self.transfer is not None:
            limit = min(limit, self.transfer.remaining)
        data = self.fp.read(limit + 1 if amt is None or amt < 0 else min(amt, limit + 1))
        if len(data) > limit:
            self.close()
            raise TransportError("La réponse YouTube dépasse la limite de taille autorisée.")
        self.remaining -= len(data)
        if self.transfer is not None:
            self.transfer.remaining -= len(data)
        return data


class PinnedUrllibRH(UrllibRH):
    _SUPPORTED_URL_SCHEMES = ("https",)
    transfer = None

    def _create_instance(self, proxies, cookiejar, legacy_ssl_support=None):
        opener = urllib.OpenerDirector()
        for handler in (PinnedHTTPS(context=self._make_sslcontext(legacy_ssl_support=False)), urllib.HTTPCookieProcessor(cookiejar),
                        urllib.HTTPDefaultErrorHandler(), urllib.HTTPErrorProcessor(), RedirectHandler(), urllib.UnknownHandler()):
            opener.add_handler(handler)
        return opener

    def _send(self, request):
        if self.transfer is not None:
            if self.transfer.requests <= 0:
                raise TransportError("Cette vidéo dépasse le nombre de requêtes autorisé.")
            self.transfer.requests -= 1
        try:
            return BoundedResponse(super()._send(request), self.transfer)
        except HTTPError as error:
            error.response = BoundedResponse(error.response, self.transfer)
            raise


class ProtectedYoutubeDL(YoutubeDL):
    def build_request_director(self, handlers, preferences=None):
        return super().build_request_director([PinnedUrllibRH])

    def limit_transfer(self, limit):
        handler = self._request_director.handlers[PinnedUrllibRH.RH_KEY]
        if handler.transfer is None:
            handler.transfer = SimpleNamespace(remaining=limit, requests=settings.MAX_YOUTUBE_REQUESTS)
        else:
            handler.transfer.remaining = limit

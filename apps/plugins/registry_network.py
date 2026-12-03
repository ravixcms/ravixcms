"""Restrict the registry socket to an address from the validated DNS answer."""

import http.client
import ipaddress
import socket
import urllib.request

from django.conf import settings


_TRANSITION_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16")
)


def _destinations(host, port):
    networks = tuple(
        ipaddress.ip_network(value)
        for value in getattr(settings, "RAVIX_REGISTRY_PRIVATE_NETWORKS", ())
    )
    for family, kind, protocol, _, address in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    ):
        ip = ipaddress.ip_address(address[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip.is_unspecified or ip.is_multicast or ip.is_link_local or any(ip in net for net in _TRANSITION_NETWORKS):
            continue
        if (ip.is_global and not ip.is_reserved) or any(ip in network for network in networks):
            yield family, kind, protocol, address


def _connect(endpoint, timeout, source_address):
    error = OSError("No permitted registry destination")
    for family, kind, protocol, address in _destinations(*endpoint):
        sock = None
        try:
            sock = socket.socket(family, kind, protocol)
            sock.settimeout(timeout)
            if source_address is not None:
                sock.bind(source_address)
            sock.connect(address)
            return sock
        except OSError as exc:
            if sock is not None:
                sock.close()
            error = exc
    raise error


class _RegistryHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect


class _RegistryHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, proxy=None, **kwargs):
        if proxy:
            host, port = self._get_hostport(args[0], None)
            super().__init__(proxy.hostname, port=proxy.port or 80, **kwargs)
            self.set_tunnel(host, port)
        else:
            super().__init__(*args, **kwargs)
            self._create_connection = _connect

    def _tunnel(self):
        # CONNECT uses a numeric destination. HTTPSConnection still uses the
        # original hostname for certificate validation and SNI after CONNECT.
        original = self._tunnel_host
        try:
            _, _, _, address = next(_destinations(original, self._tunnel_port))
        except StopIteration:
            raise OSError("No permitted registry destination") from None
        self._tunnel_host = address[0]
        try:
            super()._tunnel()
        finally:
            self._tunnel_host = original


class RegistryHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(_RegistryHTTPConnection, request)


class RegistryHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, proxy):
        super().__init__()
        self.proxy = proxy

    def https_open(self, request):
        return self.do_open(_RegistryHTTPSConnection, request, proxy=self.proxy, context=self._context)

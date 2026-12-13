import io
import socket
import ssl
import urllib.parse
from unittest import mock

from django.test import SimpleTestCase, override_settings

from apps.plugins import registry_network, sources


def answer(ip, port=443):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr


@override_settings(RAVIX_REGISTRY_PRIVATE_NETWORKS=[], RAVIX_REGISTRY_CONNECT_PROXY="")
class RegistryNetworkTests(SimpleTestCase):
    def test_internal_addresses_are_blocked_before_socket_creation(self):
        answers = [answer(ip) for ip in (
            "10.0.0.1", "127.0.0.1", "169.254.1.1", "::1", "fd00::1",
            "::ffff:192.168.1.1", "ff02::1", "64:ff9b::a00:1",
        )]
        with mock.patch.object(socket, "getaddrinfo", return_value=answers), mock.patch.object(socket, "socket") as sock:
            with self.assertRaises(sources.RegistryUnavailable):
                sources.http_get("https://registry.example/info/", 100)
            sock.assert_not_called()

    @override_settings(RAVIX_REGISTRY_PRIVATE_NETWORKS=["10.2.0.0/24", "fd00:2::/64"])
    def test_private_allowlist_and_numeric_connect_use_same_dns_answer(self):
        candidates = [answer(ip) for ip in (
            "10.3.0.1", "10.2.0.1", "fd00:2::1", "8.8.8.8", "2606:4700::1111",
        )]
        for result in candidates[1:]:
            with self.subTest(address=result[-1]), mock.patch.object(
                socket, "getaddrinfo", side_effect=[[candidates[0], result], [candidates[0]]]
            ) as resolve, mock.patch.object(socket, "socket") as sock:
                registry_network._connect(("registry.example", 443), 3, None)
                resolve.assert_called_once()
                sock.return_value.connect.assert_called_once_with(result[-1])

    def test_connect_proxy_uses_numeric_ipv6_and_tls_uses_original_name(self):
        proxy = urllib.parse.urlsplit("http://proxy.example:3128")
        connection = registry_network._RegistryHTTPSConnection("registry.example:444", proxy=proxy)
        wire = mock.Mock()
        wire.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\n\r\n")
        with mock.patch.object(socket, "create_connection", return_value=wire) as dial, mock.patch.object(
            socket, "getaddrinfo", return_value=[answer("2606:4700::1111", 444)]
        ) as resolve, mock.patch.object(connection._context, "wrap_socket") as tls:
            connection._create_connection = socket.create_connection
            connection.connect()
        self.assertEqual(dial.call_args.args[0], ("proxy.example", 3128))
        resolve.assert_called_once_with("registry.example", 444, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        self.assertTrue(wire.sendall.call_args.args[0].startswith(b"CONNECT [2606:4700::1111]:444 "))
        tls.assert_called_once_with(wire, server_hostname="registry.example")
        self.assertTrue(connection._context.check_hostname)
        self.assertEqual(connection._context.verify_mode, ssl.CERT_REQUIRED)

    def test_ambient_proxy_is_ignored(self):
        with mock.patch.dict("os.environ", {"https_proxy": "http://proxy.example:3128"}), mock.patch.object(
            socket, "getaddrinfo", return_value=[answer("127.0.0.1")]
        ) as resolve:
            with self.assertRaises(sources.RegistryUnavailable):
                sources.http_get("https://registry.example/info/", 100)
        self.assertEqual(resolve.call_args.args[0], "registry.example")

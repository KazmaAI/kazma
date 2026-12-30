"""Only loopback sockets. A second lookup of a checked name must never reach the wire."""
from __future__ import annotations

import asyncio
import socket
import threading
from unittest.mock import Mock

import httpcore
import httpx
import pytest

from kazma_core.mcp import oauth
from kazma_core.security import ssrf
from kazma_core.web_acquire import search_http
from tests import _pinned_stand_in as net
from tests.test_mcp_http_servers import WAYS, MCPClient, MCPConnectionError, _entry, manager, servers  # noqa: F401
from tests.test_mcp_oauth_pinned import local_server  # noqa: F401
from tests.test_search_http_worker import child_http  # noqa: F401

LOOP = "127.0.0.1"
METADATA = "169.254.169.254"


@pytest.fixture
def dns(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    thread = threading.get_ident()
    answers = Mock(return_value=[LOOP])

    def resolve(host):
        assert threading.get_ident() != thread
        return answers(host)

    monkeypatch.setattr(ssrf, "_resolve_host_ips", resolve)
    original = socket.getaddrinfo

    def numeric(host, *args, **kwargs):
        if host not in (LOOP, "::1", b"127.0.0.1", b"::1"):
            raise socket.gaierror("only checked addresses")
        return original(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", numeric)
    return answers


async def test_oauth_connects_once_per_request(dns, local_server):
    base = local_server["base"].replace(LOOP, "office.example")
    local_server["base"] = base
    dns.side_effect = [[LOOP], [LOOP], [net.PUBLIC_IP]]
    assert (await oauth.discover_auth_requirements(base + "/mcp"))["issuer"] == base
    assert dns.call_count == len(local_server["hits"]) == 2


@pytest.mark.parametrize("first,then,dialled", [
    ([LOOP], [net.PUBLIC_IP], []), ([net.PUBLIC_IP], [LOOP], []),  # another kind of address: nothing is sent
    ([LOOP], [LOOP, "::1"], [LOOP, "::1"]), ([LOOP, "::1"], [], [LOOP, "::1"]), ([net.PUBLIC_IP, "fd00::5"], [], []),
    ([net.PUBLIC_IP, net.OTHER_PUBLIC_IP], [], [net.PUBLIC_IP, net.OTHER_PUBLIC_IP]),
])
async def test_oauth_dials_only_what_it_checked(monkeypatch, dns, first, then, dialled):
    url = "https://خادم.example/mcp"
    wire = net.install(monkeypatch, dns={"خادم.example": first}, routes={})
    place = await oauth._server_place(url)
    wire.dns["خادم.example"] = then
    refuse = Mock(side_effect=httpcore.ConnectError("refused"))
    monkeypatch.setattr(net._Backend, "connect_tcp", refuse)
    with pytest.raises(oauth.MCPOAuthError):
        await oauth._oauth_request("POST", url, place, "token endpoint", initial=not then)
    assert [call.args[0] for call in refuse.call_args_list] == dialled


@pytest.mark.parametrize("transport", WAYS)
async def test_each_new_mcp_socket_gets_one_answer(servers, manager, dns, monkeypatch, transport):
    server = servers()
    server.stream = transport == "streamable_http"
    entry = _entry("notes", server, transport)
    entry["url"] = entry["url"].replace(LOOP, "office.example")
    monkeypatch.setattr(server._http.RequestHandlerClass, "protocol_version", "HTTP/1.1")
    dns.side_effect = [[LOOP], [METADATA], [LOOP]]
    assert await manager.connect_from_config([entry]) == 1, manager.connection_errors
    dns.assert_called_once_with("office.example")

    def events(request):
        request.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: ready\n\n")
        server.closing.wait(5)

    monkeypatch.setattr(server._http.RequestHandlerClass, "do_GET", events, raising=False)
    client = manager._servers["notes"].http
    async with client.stream("GET", entry["url"]) as stream:
        assert await anext(stream.aiter_lines()) == "data: ready"
    monkeypatch.delattr(server._http.RequestHandlerClass, "do_GET")
    with pytest.raises(httpx.ConnectError):
        await client.get(entry["url"])
    assert (await client.get(entry["url"])).status_code == 501
    assert dns.call_count == 3
    dns.side_effect = lambda host: threading.Event().wait(1) or [LOOP]
    with pytest.raises(httpx.ConnectTimeout):  # the lookup counts too
        await client.get(entry["url"], timeout=0.2)


@pytest.mark.parametrize("name,ips", [
    ("localhost", [LOOP, "::1"]), ("searxng", ["172.18.0.4", "fd00::1"]),
    ("public.example", [net.PUBLIC_IP, net.OTHER_PUBLIC_IP]), ("[::1]", ["::1"]), ("0.0.0.0", [LOOP]),
    ("nas.local", ["192.168.1.5", "2606:4700:4700::1111"]),
])
async def test_mcp_tries_checked_addresses_and_keeps_tls_name(manager, monkeypatch, dns, name, ips):
    wire = net.install(monkeypatch, dns={name: [METADATA, "fe80::1%4", *ips]}, routes={})
    handshakes = []

    async def tls(self, ssl_context, server_hostname=None, timeout=None):
        handshakes.append(server_hostname)
        return self

    connect = net._Backend.connect_tcp

    async def dial(self, host, port, **kwargs):
        if len(ips) > 1 and host == ips[0]:
            wire.connects.append((host, port))
            if name == "public.example":
                await asyncio.sleep(60)  # no answer: the next address doesn't wait for it
            raise httpcore.ConnectError("unreachable")
        return await connect(self, host, port, **kwargs)

    monkeypatch.setattr(net._Stream, "start_tls", tls)
    monkeypatch.setattr(net._Backend, "connect_tcp", dial)
    async with asyncio.timeout(10):
        await manager.connect_from_config([dict(name="notes", transport="sse", url=f"https://{name}:8443")], quiet=True)
    assert wire.connects == [(ip, 8443) for ip in ips]
    assert handshakes == [name.strip("[]")]
    assert wire.requests[0]["headers"]["host"] == name + ":8443"


@pytest.mark.parametrize("scheme,bypass", [("http", False), ("https", False), ("http", True)])
async def test_mcp_environment_route(manager, servers, monkeypatch, dns, scheme, bypass):
    proxy, target = servers(), servers()

    def tunnel(request):
        proxy.asked.append(request.path)
        request.send_error(502)

    monkeypatch.setattr(proxy._http.RequestHandlerClass, "do_CONNECT", tunnel, raising=False)
    monkeypatch.setenv("NO_PROXY", "office.example" if bypass else "")
    monkeypatch.setenv(scheme.upper() + "_PROXY", proxy.base)
    entry = _entry("notes", target, "sse")
    entry["url"] = entry["url"].replace("http://" + LOOP, scheme + "://office.example")
    count = await manager.connect_from_config([entry], quiet=True)
    if scheme == "https":
        assert count == 0 and proxy.asked == [httpx.URL(entry["url"]).netloc.decode()] and not target.asked
    else:
        assert count == 1 and (target if bypass else proxy).asked
    assert bool(dns.call_count) == bypass


async def test_failed_dns_never_quotes_credentials(dns, manager):
    dns.return_value = []
    url = "https://user:demo-password@office.example/mcp?key=demo-key"
    entries = dict(notes=url, bare="localhost:8080/mcp")
    await manager.connect_from_config([dict(name=name, transport="sse", url=at) for name, at in entries.items()])
    error = manager.connection_errors["notes"]
    assert "Handshake failed" in error and "demo-" not in error
    assert "unsupported protocol" in manager.connection_errors["bare"]  # what the address lacks is said
    with pytest.raises(MCPConnectionError, match="looked up"):  # the MCP page's Test connects the same way
        await MCPClient().connect(dict(name="notes", transport="sse", url=url))
    with pytest.raises(oauth.MCPOAuthError, match="reach|address") as caught:
        await oauth.discover_auth_requirements(url.replace("user:demo-password@", ""))
    assert "demo-" not in str(caught.value)


def test_search_child_uses_only_the_parent_answer(servers, child_http, monkeypatch):
    server = servers()
    hosts = []

    def answer(request):
        hosts.append(request.headers["Host"])
        request.send_response(307 if len(hosts) == 1 else 200)
        request.send_header("Location", "/again")
        request.end_headers()
        request.wfile.write(b'{"results":[]}')

    monkeypatch.setattr(server._http.RequestHandlerClass, "do_GET", answer, raising=False)
    child_http[-1].write_text(
        'import socket\nreal=socket.getaddrinfo\ndef numeric(host,*a,**kw):\n'
        ' if host not in ("127.0.0.1","::1"): raise socket.gaierror("unchecked")\n'
        ' return real(host,*a,**kw)\nsocket.getaddrinfo=numeric\n', encoding="utf-8")
    resolve = Mock(side_effect=[[LOOP], [METADATA], [], search_http.AcquisitionError(search_http.FetchErrorCode.TIMEOUT, "late")])
    monkeypatch.setattr(ssrf, "_resolve_host_ips", resolve)
    base = server.base.replace(LOOP, "searxng")
    for status in ("ok", "error", "error", "timeout"):
        result = search_http.run_http_search("searxng", "fixture", 1, base=base, local=True)
        assert result["status"] == status
    assert hosts == [httpx.URL(base).netloc.decode()] * 2
    assert resolve.call_count == 4 and len(child_http[2]) == 1


def test_search_rechecks_each_network_and_keeps_tls_name(child_http, monkeypatch):
    answers = [["10.0.0.5"], [net.PUBLIC_IP, net.OTHER_PUBLIC_IP], ["10.0.0.6"]]
    resolve = Mock(side_effect=answers)
    monkeypatch.setattr(ssrf, "_resolve_host_ips", resolve)
    for ips in answers:
        child_http[0](f"""
  assert request.headers['host'] == 'office.example:8443'
  assert request.extensions['sni_hostname'] == 'office.example'
  if request.url.host == '{net.PUBLIC_IP}': raise httpx.ConnectError('try next')
  assert request.url.host == '{ips[-1]}'
  return httpx.Response(200, json={{"results":[]}})""")
        result = search_http.run_http_search("searxng", "fixture", 1, base="https://office.example:8443")
        assert result["status"] == "ok"
    assert resolve.call_count == 3

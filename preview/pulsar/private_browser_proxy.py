"""Restricted CONNECT proxy and loopback bridge for a networkless browser."""
import ipaddress
import selectors
import socket
import socketserver
import struct
import sys
import threading
import time

ALLOWED_HOSTS = frozenset({
    'www.spokeo.com', 'spokeo.com', 'assets.production.spokeo.com',
    'www.google.com', 'google.com', 'www.gstatic.com', 'gstatic.com',
    'www.recaptcha.net', 'recaptcha.net', 'cmp.osano.com',
})
MAX_HEADER = 8192
MAX_BYTES = 16 * 1024 * 1024
MAX_CONNECTIONS = 24
TUNNEL_SECONDS = 600


def relay(left, right):
    deadline = time.monotonic() + TUNNEL_SECONDS
    transferred = 0
    with selectors.DefaultSelector() as selector:
        selector.register(left, selectors.EVENT_READ, right)
        selector.register(right, selectors.EVENT_READ, left)
        left.settimeout(5)
        right.settimeout(5)
        while time.monotonic() < deadline:
            for key, _ in selector.select(max(0, min(5, deadline - time.monotonic()))):
                data = key.fileobj.recv(65536)
                if not data:
                    return
                transferred += len(data)
                if transferred > MAX_BYTES:
                    return
                key.data.sendall(data)


def public_addresses(host):
    addresses = []
    for family, kind, protocol, _, address in socket.getaddrinfo(
            host, 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(address[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if ip.is_global and not ip.is_multicast:
            addresses.append((family, kind, protocol, address))
    return addresses


def connect_public(host):
    for family, kind, protocol, address in public_addresses(host):
        upstream = socket.socket(family, kind, protocol)
        upstream.settimeout(5)
        try:
            upstream.connect(address)
            return upstream
        except OSError:
            upstream.close()
    raise OSError('No allowed public endpoint.')


def handle_connect(client):
    client.settimeout(5)
    header = bytearray()
    while b'\r\n\r\n' not in header and len(header) <= MAX_HEADER:
        chunk = client.recv(min(4096, MAX_HEADER + 1 - len(header)))
        if not chunk:
            return
        header.extend(chunk)
    if b'\r\n\r\n' not in header:
        return
    head, initial = bytes(header).split(b'\r\n\r\n', 1)
    try:
        method, authority, version = head.split(b'\r\n', 1)[0].decode('ascii').split(' ')
        host, port = authority.rsplit(':', 1)
    except (ValueError, UnicodeError):
        return
    if (method != 'CONNECT' or version not in ('HTTP/1.0', 'HTTP/1.1')
            or host not in ALLOWED_HOSTS or port != '443'):
        return
    with connect_public(host) as upstream:
        client.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        if initial:
            upstream.sendall(initial)
        relay(client, upstream)


class LimitedThreadingMixIn(socketserver.ThreadingMixIn):
    daemon_threads = True
    block_on_close = False

    def __init__(self, *args, **kwargs):
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.clients = set()
        self.clients_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self.clients_lock:
            self.clients.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self.clients_lock:
                self.clients.discard(request)
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.clients_lock:
                self.clients.discard(request)
            self.slots.release()

    def handle_error(self, request, client_address):
        print('Private browser proxy encountered an unexpected error; details omitted.',
              file=sys.stderr, flush=True)

    def stop_clients(self):
        with self.clients_lock:
            for client in tuple(self.clients):
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class TunnelMux:
    """Multiplex bounded, independently validated tunnels over one inherited socket."""
    def __init__(self, link, handler=None):
        self.link = link
        self.link.settimeout(TUNNEL_SECONDS)
        self.handler = handler
        self.channels = {}
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.next_id = 1
        self.closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)

    def __enter__(self):
        self.reader.start()
        return self

    def __exit__(self, *_):
        self.close()
        self.reader.join(timeout=5)

    def _send(self, kind, channel, data=b''):
        with self.write_lock:
            self.link.sendall(struct.pack('!BII', kind, channel, len(data)) + data)

    def _drop(self, channel):
        with self.lock:
            sock = self.channels.pop(channel, None)
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    def _channel(self, channel):
        with self.lock:
            if self.closed or channel in self.channels or len(self.channels) >= MAX_CONNECTIONS:
                return None
            mux, app = socket.socketpair()
            mux.settimeout(TUNNEL_SECONDS)
            self.channels[channel] = mux
        threading.Thread(target=self._pump, args=(channel, mux), daemon=True).start()
        return app

    def open(self):
        with self.lock:
            channel = self.next_id
            self.next_id += 1
        if channel > 0xffffffff:
            raise OSError('Proxy channel limit reached.')
        app = self._channel(channel)
        if app is None:
            raise OSError('Proxy is unavailable or busy.')
        try:
            self._send(1, channel)
        except OSError:
            self._drop(channel)
            app.close()
            raise
        return app

    def _pump(self, channel, sock):
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                self._send(2, channel, data)
        except OSError:
            pass
        finally:
            try:
                self._send(3, channel)
            except OSError:
                pass
            self._drop(channel)

    def _read_exact(self, size):
        result = bytearray()
        while len(result) < size:
            data = self.link.recv(size - len(result))
            if not data:
                raise OSError('Proxy link closed.')
            result.extend(data)
        return bytes(result)

    def _read(self):
        try:
            while True:
                kind, channel, size = struct.unpack('!BII', self._read_exact(9))
                if not channel or size > 65536 or kind not in (1, 2, 3) or (kind != 2 and size):
                    raise ValueError('Invalid proxy frame.')
                data = self._read_exact(size)
                if kind == 1:
                    if self.handler is None:
                        raise ValueError('Unexpected proxy channel.')
                    app = self._channel(channel)
                    if app is None:
                        self._send(3, channel)
                    else:
                        threading.Thread(target=self._handle, args=(app,), daemon=True).start()
                elif kind == 2:
                    with self.lock:
                        sock = self.channels.get(channel)
                    if sock:
                        try:
                            sock.sendall(data)
                        except OSError:
                            self._drop(channel)
                else:
                    self._drop(channel)
        except (OSError, ValueError):
            pass
        finally:
            self.close()

    def _handle(self, app):
        with app:
            try:
                self.handler(app)
            except (OSError, ValueError):
                pass

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            channels = list(self.channels)
        try:
            self.link.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.link.close()
        for channel in channels:
            self._drop(channel)


class BridgeHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with self.server.mux.open() as upstream:
                relay(self.request, upstream)
        except OSError:
            pass


class LoopbackBridge(LimitedThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = False

    def __init__(self, address, mux):
        self.mux = mux
        super().__init__(address, BridgeHandler)


class RunningServer:
    def __init__(self, server):
        self.server = server
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.stop_clients()
        self.server.server_close()
        self.thread.join()

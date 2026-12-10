"""Normal native handlers with one isolated, fictional card publication."""
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from html.parser import HTMLParser
import hashlib
import http.cookiejar
import json
import fcntl
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from unittest import SkipTest
from unittest.mock import patch

from django.db import connections
from django.test import SimpleTestCase

from cabinet.portable_boundary import BoundaryFailure, open_boundary
from cabinet.portable_runtime import make_server
from shelf.card_actions import CardAction
from shelf.models import FeedbackEvent, PortableCabinetManifest, PortableJourneyCommand, SynthesisRun
from shelf.portable_authority import AuthorityFault
from . import test_portable_authority as authority_fixture
from .card_slot_walkthrough_fixture import publish_walkthrough
from .test_portable_feedback_views import NativeFeedbackCase


BRIDGE_PORT = 52317
BRIDGE_METHOD = 'shelf.tests.test_card_slot_walkthrough_fixture.CardSlotWalkthroughFixtureTests.test_foreground_normal_app_bridge'
BRIDGE_BINDING = 'RUN CARD61-U3 SYNTHETIC FOREGROUND'
BRIDGE_LIFETIME_SECONDS = 20
BRIDGE_CLEANUP_MARGIN_SECONDS = 0.05
FIXTURE_BASE_REVISION = '98928b3ed4fe84f46c7b16026718bd9133987510'
STAGE1_REVIEW_V3_HELPER_SHA256 = '7e565fa0b832bfbcdbb7ca064a97dea7a60e05b4527fd21f8d2d82ba98764fa3'


class BridgeFailure(RuntimeError):
    pass


class _ActiveRequestExpired(BaseException):
    pass


@contextmanager
def _absolute_deadline(deadline):
    """Interrupt synchronous startup/handling at the fixture's existing expiry."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BridgeFailure('FIXTURE_LIFETIME_EXPIRED')
    old_delay, old_interval = signal.getitimer(signal.ITIMER_REAL)
    if old_delay or old_interval:
        raise BridgeFailure('PROCESS_TIMER_ALREADY_ACTIVE')
    old_handler = signal.getsignal(signal.SIGALRM)
    expired = [False]

    def expire(_signum, _frame):
        expired[0] = True
        raise _ActiveRequestExpired()

    signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        try:
            yield
        except _ActiveRequestExpired:
            pass
    finally:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
        finally:
            signal.signal(signal.SIGALRM, old_handler)
    if expired[0] or time.monotonic() >= deadline:
        raise BridgeFailure('FIXTURE_LIFETIME_EXPIRED')


class LoopbackEgressGuard:
    """Deny network/process effects except the one pre-bound loopback listener."""
    def __init__(self, port, *, socket_type=None, resolver=None, adopt_existing_blocks=False):
        self.port = port
        self.denials = 0
        self.stack = ExitStack()
        self.socket_type = socket_type or socket.socket
        self.resolver = resolver or socket.getaddrinfo
        self.adopt_existing_blocks = adopt_existing_blocks
        self.active = False
        self._socket_constructor = socket.socket if adopt_existing_blocks else None
        self._dns_resolver = socket.getaddrinfo if adopt_existing_blocks else None
        self._old_constructor_effect = getattr(self._socket_constructor, 'side_effect', None)
        self._old_dns_effect = getattr(self._dns_resolver, 'side_effect', None)

    def _deny(self, *args, **kwargs):
        self.denials += 1
        raise BridgeFailure('EGRESS_DENIED')

    def _local(self, address):
        return (type(address) is tuple and len(address) >= 2 and
                address[0] == '127.0.0.1' and address[1] == self.port)

    def _stream(self, sock):
        return (getattr(sock, 'family', None) == socket.AF_INET and
                getattr(sock, 'type', 0) & 0xF == socket.SOCK_STREAM)

    def _local_stream_peer(self, sock):
        if not self._stream(sock):
            return False
        try:
            peer, local = sock.getpeername(), sock.getsockname()
        except OSError:
            return False
        return ((self._local(peer)) or
                (type(local) is tuple and len(local) >= 2 and local[0] == '127.0.0.1'
                 and local[1] == self.port and type(peer) is tuple and peer[0] == '127.0.0.1'))

    def __enter__(self):
        connect = self.socket_type.connect
        connect_ex = self.socket_type.connect_ex
        send = self.socket_type.send
        sendall = self.socket_type.sendall
        sendmsg = getattr(self.socket_type, 'sendmsg', None)
        getaddrinfo = self.resolver

        def guarded_connect(sock, address):
            if not self._stream(sock) or not self._local(address):
                return self._deny(address)
            return connect(sock, address)

        def guarded_connect_ex(sock, address):
            if not self._stream(sock) or not self._local(address):
                return self._deny(address)
            return connect_ex(sock, address)

        def guarded_send(sock, data, *args):
            if not self._local_stream_peer(sock):
                return self._deny()
            return send(sock, data, *args)

        def guarded_sendall(sock, data, *args):
            if not self._local_stream_peer(sock):
                return self._deny()
            return sendall(sock, data, *args)

        def guarded_sendmsg(sock, *args, **kwargs):
            if sendmsg is None or not self._local_stream_peer(sock):
                return self._deny()
            return sendmsg(sock, *args, **kwargs)

        def guarded_getaddrinfo(host, port=0, *args, **kwargs):
            if host != '127.0.0.1' or port != self.port:
                return self._deny(host, port)
            return getaddrinfo(host, port, *args, **kwargs)

        self.stack.enter_context(patch.object(self.socket_type, 'connect', guarded_connect))
        self.stack.enter_context(patch.object(self.socket_type, 'connect_ex', guarded_connect_ex))
        self.stack.enter_context(patch.object(self.socket_type, 'send', guarded_send))
        self.stack.enter_context(patch.object(self.socket_type, 'sendall', guarded_sendall))
        self.stack.enter_context(patch.object(self.socket_type, 'sendto', side_effect=self._deny))
        if sendmsg is not None:
            self.stack.enter_context(patch.object(self.socket_type, 'sendmsg', guarded_sendmsg))
        self.stack.enter_context(patch.object(self.socket_type, 'bind', side_effect=self._deny))
        if not self.adopt_existing_blocks:
            self.stack.enter_context(patch('socket.getaddrinfo', guarded_getaddrinfo))
        self.stack.enter_context(patch('socket.gethostbyname', side_effect=self._deny))
        self.stack.enter_context(patch('subprocess.Popen', side_effect=self._deny))
        self.stack.enter_context(patch('os.system', side_effect=self._deny))
        for name in ('fork', 'forkpty', 'posix_spawn', 'execv', 'execve', 'execl',
                     'execle', 'execlp', 'execvp', 'execvpe'):
            if hasattr(os, name):
                self.stack.enter_context(patch('os.' + name, side_effect=self._deny))
        if self.adopt_existing_blocks:
            # Keep the original test bans installed; only their implementations
            # change, after socket methods, DNS and process guards are active.
            self._socket_constructor.side_effect = lambda *a, **kw: self.socket_type(*a, **kw)
            self._dns_resolver.side_effect = guarded_getaddrinfo
        self.active = True
        return self

    def __exit__(self, *exc):
        try:
            if self.adopt_existing_blocks:
                self._socket_constructor.side_effect = self._old_constructor_effect
                self._dns_resolver.side_effect = self._old_dns_effect
            return self.stack.__exit__(*exc)
        finally:
            self.active = False


class ForegroundCardBridge:
    """Serve on the foreground test thread so the fixture keeps one DB wrapper."""
    def __init__(self, boundary, database, application, *, server_factory=make_server):
        self.boundary, self.database, self.application = boundary, database, application
        self.server_factory = server_factory
        self.server = None
        self.server_database = None
        self.stopped = False
        self.stop_failures = []

    @staticmethod
    def create_application(factory, deadline):
        with _absolute_deadline(deadline - BRIDGE_CLEANUP_MARGIN_SECONDS):
            return factory()

    def start(self, deadline):
        # The request loop stays on the test caller: SQLite, recovery and
        # authority contexts remain the exact fixture objects across handlers.
        with _absolute_deadline(deadline - BRIDGE_CLEANUP_MARGIN_SECONDS):
            self.server = self.server_factory(self.boundary, self.application)
        self.server_database = connections['default']
        return self

    def serve_one(self, deadline):
        try:
            with _absolute_deadline(deadline - BRIDGE_CLEANUP_MARGIN_SECONDS):
                self.server.handle_request()
        except BaseException:
            self.stop()
            raise

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        if self.server is not None:
            try:
                self.server.server_close()
            except BaseException:
                self.stop_failures.append('SERVER_SOCKET_CLOSE_FAILED')
            stream = getattr(self.server, 'error_stream', None)
            if stream is not None:
                try:
                    stream.close()
                except BaseException:
                    self.stop_failures.append('SERVER_ERROR_STREAM_CLOSE_FAILED')
        if self.stop_failures:
            raise BridgeFailure(','.join(self.stop_failures))

    def wait_for_stop(self, input_stream, output_stream, *, deadline, select_fn=select.select):
        """Foreground contract: STOP, Ctrl-C, root expiry, or server failure unwinds."""
        try:
            output_stream.write('Type STOP and press Enter to close this synthetic preview. Ctrl-C also closes it.\n')
            output_stream.flush()
            while True:
                cleanup_deadline = deadline - BRIDGE_CLEANUP_MARGIN_SECONDS
                remaining = cleanup_deadline - time.monotonic()
                if not self.boundary.active or remaining <= 0:
                    raise BridgeFailure('FIXTURE_LIFETIME_EXPIRED')
                readable, _writable, _exceptional = select_fn(
                    [input_stream, self.server.socket], [], [], min(0.2, remaining))
                if time.monotonic() >= cleanup_deadline:
                    raise BridgeFailure('FIXTURE_LIFETIME_EXPIRED')
                if self.server.socket in readable:
                    self.serve_one(deadline)
                if input_stream not in readable:
                    continue
                command = input_stream.readline()
                if command == '':
                    raise BridgeFailure('FOREGROUND_INPUT_ENDED')
                if command.strip() == 'STOP':
                    return 'STOPPED'
                output_stream.write('Enter STOP to close the preview.\n')
                output_stream.flush()
        finally:
            self.stop()


class _CSRFToken(HTMLParser):
    def __init__(self):
        super().__init__()
        self.value = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'input' and values.get('name') == 'csrfmiddlewaretoken':
            self.value = values.get('value')


class CardBridgeBoundaryTests(SimpleTestCase):
    def test_port_collision_refuses_and_releases_only_failed_boundary_resources(self):
        with tempfile.TemporaryDirectory(prefix='cc-card61-collision-') as root:
            occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            occupied.bind(('127.0.0.1', BRIDGE_PORT))
            occupied.listen(1)
            try:
                with self.assertRaises(BoundaryFailure):
                    open_boundary(root, port=BRIDGE_PORT)
                # The refused attempt leaves the occupied listener untouched and
                # releases its root lock; no alternate port is selected.
                self.assertGreaterEqual(occupied.fileno(), 0)
                boundary = open_boundary(root, port=0)
                boundary.close()
            finally:
                occupied.close()

    def test_loopback_guard_denies_remote_dns_and_process_effects(self):
        guard = LoopbackEgressGuard(BRIDGE_PORT)
        with guard:
            with self.assertRaises(BridgeFailure):
                with socket.socket() as external:
                    external.connect(('192.0.2.1', 443))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as datagram:
                with self.assertRaises(BridgeFailure):
                    datagram.connect(('127.0.0.1', BRIDGE_PORT))
                with self.assertRaises(BridgeFailure):
                    datagram.sendto(b'forbidden', ('127.0.0.1', BRIDGE_PORT))
                if hasattr(datagram, 'sendmsg'):
                    with self.assertRaises(BridgeFailure):
                        datagram.sendmsg([b'forbidden'], [], 0, ('127.0.0.1', BRIDGE_PORT))
            with self.assertRaises(BridgeFailure):
                socket.getaddrinfo('example.invalid', 443)
            with self.assertRaises(BridgeFailure):
                subprocess.Popen(['true'])
        self.assertEqual(guard.denials, 6 if hasattr(socket.socket, 'sendmsg') else 5)

    def test_partial_server_start_closes_transferred_socket_and_keeps_fixture_lock(self):
        from wsgiref.simple_server import WSGIServer
        class PartialServer(WSGIServer):
            last = None
            def server_activate(self): raise RuntimeError('synthetic activation failure')
            def server_close(self):
                self.closed_by_test = True
                return super().server_close()
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.closed_by_test = False
                type(self).last = self

        with tempfile.TemporaryDirectory(prefix='cc-card61-partial-') as root:
            boundary = open_boundary(root)
            try:
                with patch('wsgiref.simple_server.WSGIServer', PartialServer):
                    with self.assertRaises(RuntimeError):
                        make_server(boundary, lambda _env, _start: None)
                self.assertTrue(PartialServer.last.closed_by_test)
                self.assertTrue(PartialServer.last.error_stream.closed)
                self.assertTrue(boundary.active)  # Failed factory does not release the fixture lock.
                self.assertEqual(boundary._socket.fileno(), -1)  # Factory owned the transferred socket.
            finally:
                boundary.close()

    def test_interruption_stops_owned_server_but_leaves_boundary_for_fixture(self):
        class Server:
            def __init__(self):
                self.closed = False
                self.error_stream = tempfile.TemporaryFile()
                self.socket = socket.socket()
            def server_close(self): self.closed = True

        with tempfile.TemporaryDirectory(prefix='cc-card61-interrupt-') as root:
            boundary = open_boundary(root)
            server = Server()
            output_stream = tempfile.TemporaryFile(mode='w+')
            bridge = ForegroundCardBridge(boundary, connections['default'], lambda _env, _start: None,
                server_factory=lambda *_args: server)
            try:
                bridge.start(time.monotonic() + 5)
                def interrupt(*_args): raise KeyboardInterrupt()
                with self.assertRaises(KeyboardInterrupt):
                    bridge.wait_for_stop(None, output_stream,
                        deadline=time.monotonic() + 5, select_fn=interrupt)
                self.assertTrue(server.closed)
                self.assertTrue(server.error_stream.closed)
                self.assertGreaterEqual(boundary._socket.fileno(), 0)
                self.assertTrue(boundary.active)
                self.assertEqual(bridge.stop_failures, [])
            finally:
                output_stream.close()
                server.socket.close()
                boundary.close()


def _browser_http(opener, origin, path, *, method='GET', fields=None):
    body = None if fields is None else urlencode(fields).encode()
    request = Request(origin + path, data=body, method=method,
        headers={'Origin': origin, 'Referer': origin + '/setup'})
    try:
        with opener.open(request, timeout=8) as response:
            return response.status, response.geturl(), response.read().decode('utf-8', 'strict')
    except HTTPError as response:
        return response.code, response.geturl(), response.read().decode('utf-8', 'strict')


def _browser_http_via_bridge(bridge, opener, origin, path, *, deadline, method='GET', fields=None):
    result = {}
    def request():
        try:
            result['value'] = _browser_http(opener, origin, path, method=method, fields=fields)
        except BaseException as exc:
            result['error'] = exc
    # The client waits off-thread; the application handler stays on the fixture thread.
    client = threading.Thread(target=request, name='card61-u3-loopback-client', daemon=False)
    client.start()
    try:
        while client.is_alive():
            bridge.serve_one(deadline)
            client.join(timeout=0)
    except BaseException:
        client.join(timeout=8)
        raise
    if 'error' in result:
        raise result['error']
    return result['value']


def _candidate_source_pins():
    repository = Path(__file__).resolve().parents[3]
    paths = (Path(__file__).resolve(), Path(__file__).with_name('card_slot_walkthrough_fixture.py'))
    return {path.relative_to(repository).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths}

class CardSlotWalkthroughFixtureTests(NativeFeedbackCase):
    def setUp(self):
        self._verify_active_expiry_cleanup = self._testMethodName in {
            'test_foreground_expiry_interrupts_active_handler_and_cleans_resources',
            'test_foreground_expiry_interrupts_stalled_wsgi_application_construction',
            'test_idle_wait_stops_at_cleanup_margin_and_closes_server',
        }
        if self._verify_active_expiry_cleanup:
            # This runs after the inherited root/database cleanup callbacks.
            self.addCleanup(self._assert_active_expiry_cleanup)
        # Capture the actual socket primitives before ConnectionCase installs
        # its source-network denial patches; the guard adopts those patches.
        self._bridge_socket_type = socket.socket
        self._bridge_resolver = socket.getaddrinfo
        if self._testMethodName == 'test_foreground_normal_app_bridge':
            if (sys.argv.count(BRIDGE_METHOD) != 1 or not sys.stdin.isatty()
                    or not sys.stdout.isatty()):
                raise SkipTest('Select this exact method in a foreground terminal and bind the synthetic run.')
            sys.stdout.write('Type ' + BRIDGE_BINDING + ' to arm this disposable foreground entry: ')
            sys.stdout.flush()
            if sys.stdin.readline().strip() != BRIDGE_BINDING:
                raise SkipTest('Synthetic foreground binding was not supplied.')
            self._prepare_foreground_invocation()
        super().setUp()
        if self._verify_active_expiry_cleanup:
            self._expiry_database = connections['default']
        if self._testMethodName != 'test_foreground_normal_app_bridge':
            self.consent(self.profile_ref)
        self.probe_calls_at_setup = self.fake.calls

    def _assert_active_expiry_cleanup(self):
        if hasattr(self, '_expiry_database'):
            self.assertIsNone(self._expiry_database.connection)
            self.assertFalse(self.boundary.active)
            self.assertLess(self.boundary._socket.fileno(), 0)

    def _prepare_foreground_invocation(self):
        self._resource_directory = tempfile.TemporaryDirectory(prefix='cc-card61-u3-')
        self.addCleanup(self._resource_directory.cleanup)
        self._resource_log = os.path.join(self._resource_directory.name, 'resources.jsonl')
        Path(self._resource_log).touch(mode=0o600, exist_ok=False)
        env_patch = patch.dict(os.environ, {'PR001_RESOURCE_LOG': self._resource_log})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        boundary_patch = patch.object(authority_fixture, 'open_boundary',
            side_effect=lambda root: open_boundary(root, port=0))
        boundary_patch.start()
        self.addCleanup(boundary_patch.stop)

    def fields_for(self, publication, key, action):
        return asdict(CardAction(self.profile_ref, publication['publication_ref'],
            publication['publication_revision'], publication['targets'][key], 0, 0,
            str(uuid.uuid4()), action))

    def test_foreground_normal_app_bridge(self):
        records = [json.loads(line) for line in Path(self._resource_log).read_text().splitlines()]
        bound = next(row for row in records if row.get('category') == 'bound_socket'
                     and row.get('phase') == 'acquired')
        deadline = bound['start'] + BRIDGE_LIFETIME_SECONDS
        if deadline <= time.monotonic():
            self.fail('The existing measured fixture lifetime expired before readiness.')

        bridge_port = urlsplit(self.boundary.origin).port
        guard = LoopbackEgressGuard(bridge_port, socket_type=self._bridge_socket_type,
            resolver=self._bridge_resolver, adopt_existing_blocks=True)
        bridge = None
        try:
            with guard:
                self.assertTrue(guard.active)
                from django.core.wsgi import get_wsgi_application
                application = ForegroundCardBridge.create_application(get_wsgi_application, deadline)
                bridge = ForegroundCardBridge(self.boundary, connections['default'], application)
                bridge.start(deadline)
                cookies = http.cookiejar.CookieJar()
                opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(cookies))
                status, _url, setup_page = _browser_http_via_bridge(bridge, opener,
                    self.boundary.origin, '/setup', deadline=deadline)
                self.assertEqual(status, 200)
                parser = _CSRFToken()
                parser.feed(setup_page)
                self.assertTrue(parser.value)
                status, _url, _login_page = _browser_http_via_bridge(bridge, opener, self.boundary.origin,
                    '/setup/form/login', deadline=deadline, method='POST',
                    fields={'csrfmiddlewaretoken': parser.value,
                            'passphrase': authority_fixture.PASSWORD})
                self.assertEqual(status, 200)
                session_cookie = next(cookie.value for cookie in cookies
                    if cookie.name == self.boundary.session_cookie)
                from django.contrib.sessions.backends.db import SessionStore
                browser_session = SessionStore(session_key=session_cookie).load()['portable_session']
                # Establish the fixture's fake credential, grant and proof in
                # the same session that the real HTML login just created.
                self.ref = browser_session
                self.put()
                self.consent(self.profile_ref)
                self.confirm_probe()
                self.probe_calls_at_setup = self.fake.calls
                publication = publish_walkthrough(self)
                cabinet_path = '/cabinet?profile_ref=' + self.profile_ref
                try:
                    status, cabinet_url, cabinet_page = _browser_http_via_bridge(bridge, opener,
                        self.boundary.origin, cabinet_path, deadline=deadline)
                except TimeoutError:
                    self.fail('Normal cabinet handler exceeded the two-second local request bound.')
                if status != 200:
                    refusal = next((code for code in ('PREVIEW_STALE', 'RUN_STALE',
                        'AUTHORITY_DENIED', 'CAPABILITY_UNAVAILABLE') if code in cabinet_page), 'unclassified')
                    self.fail('Normal cabinet request refused: HTTP ' + str(status) + ' ' + refusal)
                self.assertEqual(urlsplit(cabinet_url).path, '/cabinet')
                self.assertIn('PRIVATE fictional movie card one', cabinet_page)
                self.assertIn('PRIVATE fictional book card', cabinet_page)
                card_csrf = _CSRFToken()
                card_csrf.feed(cabinet_page)
                self.assertTrue(card_csrf.value)
                key = publication['keys_by_category']['movie'][0]
                fields = self.fields_for(publication, key, 'like')
                fields['csrfmiddlewaretoken'] = card_csrf.value
                status, action_url, action_page = _browser_http_via_bridge(bridge, opener, self.boundary.origin,
                    '/cabinet/actions/', deadline=deadline, method='POST', fields=fields)
                self.assertEqual(status, 200)
                self.assertEqual(parse_qs(urlsplit(action_url).query)['action_receipt'],
                                 [fields['command_id']])
                self.assertEqual(FeedbackEvent.objects.count(), 1)
                self.assertEqual(PortableJourneyCommand.objects.filter(kind='card.action',
                    state='committed').count(), 1)
                self.assertTrue(any(word in action_page.lower() for word in ('like', 'liked')))
                self.assertIs(bridge.server_database, connections['default'])
                self.assertIs(bridge.server_database.connection, connections['default'].connection)
                self.assertEqual(self.fake.calls, self.probe_calls_at_setup)
                remaining = max(0, int(deadline - time.monotonic()))
                self.assertGreater(remaining, 0)
                candidate_source_pins = _candidate_source_pins()
                ready = {'schema': 'card61-u3.foreground-ready.v1', 'mode': 'synthetic-test-only',
                    'fixture_base_revision_historical': FIXTURE_BASE_REVISION,
                    'tested_candidate_source_sha256': candidate_source_pins,
                    'fixture_helper_provenance': {'tested_helper_sha256': candidate_source_pins[
                        'backend/shelf/tests/card_slot_walkthrough_fixture.py'],
                        'stage1_review_v3_helper_sha256': STAGE1_REVIEW_V3_HELPER_SHA256,
                        'attribution': 'The tested helper pin is the documented current 3a9f... byte sequence; Review v3 pins different bytes with two rationale-comment lines.'},
                    'origin': self.boundary.origin, 'root_path': str(self.boundary.root),
                    'root_identity': self.boundary.root_identity, 'server_pid': os.getpid(),
                    'serving_thread': threading.current_thread().name, 'port': bridge_port,
                    'shared_disposable_state': True, 'login_template_verified': True,
                    'card_template_verified': True, 'normal_card_handler_verified': True,
                    'fake_adapter_calls_during_serving': self.fake.calls - self.probe_calls_at_setup,
                    'wsgi_startup_inside_tcp_guard': guard.active,
                    'max_remaining_seconds': remaining,
                    'expiry_cleanup_margin_seconds': BRIDGE_CLEANUP_MARGIN_SECONDS,
                    'stop_contract': 'Type STOP and press Enter, or Ctrl-C; both unwind owned server resources.'}
                print('CARD61_U3_FOREGROUND_READY ' + json.dumps(ready, sort_keys=True), flush=True)
                self.assertEqual(bridge.wait_for_stop(sys.stdin, sys.stdout, deadline=deadline), 'STOPPED')
                self.assertEqual(bridge.stop_failures, [])
                self.assertTrue(self.boundary.active)  # The fixture, not the server, owns the root lock.
                self.assertEqual(self.boundary._socket.fileno(), -1)
                print('CARD61_U3_FOREGROUND_STOPPED ' + json.dumps({'server_closed': True,
                    'root_lock_owner': 'fixture-teardown', 'egress_denials': guard.denials,
                    'cleanup_failures': bridge.stop_failures}, sort_keys=True), flush=True)
        finally:
            if bridge is not None:
                bridge.stop()

    def test_foreground_expiry_interrupts_active_handler_and_cleans_resources(self):
        class StalledServer:
            def __init__(self, boundary):
                self.socket = boundary._socket
                self.error_stream = tempfile.TemporaryFile()
                self.entered = self.closed = False
            def handle_request(self):
                self.entered = True
                while True:
                    time.sleep(0.01)
            def server_close(self):
                self.closed = True
                self.socket.close()

        server = StalledServer(self.boundary)
        database = connections['default']
        bridge = ForegroundCardBridge(self.boundary, database, lambda _env, _start: None,
            server_factory=lambda *_args: server)
        root = self.boundary.root
        try:
            deadline = time.monotonic() + 0.2
            bridge.start(deadline)
            with self.assertRaisesRegex(BridgeFailure, 'FIXTURE_LIFETIME_EXPIRED'):
                bridge.serve_one(deadline)
            self.assertTrue(server.entered)
            self.assertTrue(server.closed)
            self.assertTrue(server.error_stream.closed)
            self.assertLess(self.boundary._socket.fileno(), 0)
            self.assertTrue(self.boundary.active)  # Root lock remains fixture-owned.
            self.boundary.close()
            lock_fd = os.open(root / '.portable-lock', os.O_RDWR)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(lock_fd)
        finally:
            bridge.stop()
            if self.boundary.active:
                self.boundary.close()
            if database.connection is not None:
                database.close()

    def test_foreground_expiry_interrupts_stalled_wsgi_application_construction(self):
        started = time.monotonic()
        deadline = started + 0.2

        def stalled_application():
            while True:
                time.sleep(0.01)

        with self.assertRaisesRegex(BridgeFailure, 'FIXTURE_LIFETIME_EXPIRED'):
            ForegroundCardBridge.create_application(stalled_application, deadline)
        self.assertLess(time.monotonic() - started, 0.5)
        # The app was never started; its bound fixture remains owned until normal teardown.
        self.assertTrue(self.boundary.active)
        self.assertGreaterEqual(self.boundary._socket.fileno(), 0)

    def test_idle_wait_stops_at_cleanup_margin_and_closes_server(self):
        class OwnedSocket:
            def __init__(self):
                self.closed = False
            def close(self):
                self.closed = True

        class IdleServer:
            def __init__(self):
                self.socket = OwnedSocket()
                self.error_stream = tempfile.TemporaryFile()
                self.closed = False
            def server_close(self):
                self.closed = True
                self.socket.close()

        server = IdleServer()
        bridge = ForegroundCardBridge(self.boundary, connections['default'], lambda _env, _start: None,
            server_factory=lambda *_args: server)
        output = tempfile.TemporaryFile(mode='w+')
        observed_timeouts = []
        try:
            bridge.start(time.monotonic() + 2)
            deadline = time.monotonic() + 0.2
            cleanup_deadline = deadline - BRIDGE_CLEANUP_MARGIN_SECONDS

            def idle_select(_readers, _writers, _errors, timeout):
                remaining = cleanup_deadline - time.monotonic()
                self.assertGreater(timeout, 0)
                self.assertLessEqual(timeout, remaining + 0.01)
                observed_timeouts.append(timeout)
                time.sleep(timeout)
                return [], [], []

            with self.assertRaisesRegex(BridgeFailure, 'FIXTURE_LIFETIME_EXPIRED'):
                bridge.wait_for_stop(None, output, deadline=deadline, select_fn=idle_select)
            self.assertEqual(len(observed_timeouts), 1)
            self.assertLessEqual(observed_timeouts[0], 0.2 - BRIDGE_CLEANUP_MARGIN_SECONDS)
            self.assertLess(time.monotonic(), deadline + 0.03)
            self.assertTrue(server.closed)
            self.assertTrue(server.socket.closed)
            self.assertTrue(server.error_stream.closed)
            self.assertTrue(self.boundary.active)
            self.assertGreaterEqual(self.boundary._socket.fileno(), 0)
            self.assertEqual(bridge.stop_failures, [])
        finally:
            output.close()
            bridge.stop()

    def test_fixture_refuses_nonfresh_profile_without_changing_existing_publication(self):
        first = publish_walkthrough(self)
        before = (SynthesisRun.objects.count(), PortableCabinetManifest.objects.count(),
                  self.state.publication_revision)
        with self.assertRaises(AuthorityFault):
            publish_walkthrough(self)
        self.assertEqual((SynthesisRun.objects.count(), PortableCabinetManifest.objects.count(),
                          self.state.publication_revision), before)
        self.assertEqual(first['publication_revision'], 1)

    def test_synthetic_publication_uses_real_cabinet_and_fixed_assets(self):
        publication = publish_walkthrough(self)
        current = self.enhance.current_for_interaction(self.ref, profile_ref=self.profile_ref)
        self.assertEqual(current['publication_ref'], publication['publication_ref'])
        self.assertEqual(current['publication_revision'], 1)
        cards = [card for group in current['manifest']['categories'] for card in group['cards']]
        self.assertEqual(len(cards), 4)
        self.assertEqual(sum(card['category'] == 'movie' for card in cards), 3)
        self.assertEqual(sum(card['category'] == 'book' for card in cards), 1)
        self.assertTrue(all(card['provider'] == 'fixture' and
            card['identity_status'] == 'fixture_identity_only' and
            card['evidence_type'] == 'fixture_not_live' for card in cards))
        self.assertEqual(self.http.get('/cabinet', {'profile_ref': self.profile_ref},
            **self.headers).status_code, 200)
        movie_page = self.http.get('/cabinet', {'profile_ref': self.profile_ref, 'category': 'movie'},
            **self.headers)
        self.assertEqual(movie_page.status_code, 200)
        for index in ('one', 'two', 'three'):
            self.assertContains(movie_page, 'PRIVATE fictional movie card ' + index)
        self.assertNotContains(movie_page, 'PRIVATE fictional book card')
        for path, mime in (('/cabinet/actions/script.js', 'text/javascript'),
                           ('/cabinet/actions/style.css', 'text/css'),
                           ('/setup/journey/style.css', 'text/css')):
            asset = self.http.get(path, **self.headers)
            self.assertEqual(asset.status_code, 200)
            self.assertTrue(asset['Content-Type'].startswith(mime))
            self.assertEqual(asset['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.fake.calls, self.probe_calls_at_setup)

    def test_normal_actions_receipts_replay_and_unknown_action_semantics(self):
        publication = publish_walkthrough(self)
        actions = ('like', 'dislike', 'favourite')
        receipts = []
        for key, action in zip(publication['keys_by_category']['movie'], actions):
            fields = self.fields_for(publication, key, action)
            before_rejection = (FeedbackEvent.objects.count(), PortableJourneyCommand.objects.count())
            self.assertEqual(self.post('/cabinet/actions/', fields, csrf=False).status_code, 403)
            self.assertEqual((FeedbackEvent.objects.count(), PortableJourneyCommand.objects.count()), before_rejection)
            response = self.post('/cabinet/actions/', fields)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(parse_qs(urlsplit(response['Location']).query),
                {'profile_ref': [self.profile_ref], 'action_receipt': [fields['command_id']]})
            event_count = FeedbackEvent.objects.count()
            self.assertEqual(self.post('/cabinet/actions/', fields).status_code, 303)
            self.assertEqual(FeedbackEvent.objects.count(), event_count)
            receipt = self.http.get('/cabinet/actions/' + fields['command_id'] + '/', **self.headers)
            self.assertEqual(receipt.status_code, 200)
            self.assertContains(receipt, action)
            receipts.append(fields['command_id'])
        self.assertEqual(FeedbackEvent.objects.count(), 3)
        self.assertEqual(PortableJourneyCommand.objects.filter(kind='card.action', state='committed').count(), 3)
        self.assertEqual(len(set(receipts)), 3)

        invalid = self.fields_for(publication, publication['keys_by_category']['book'][0], 'like')
        before = (FeedbackEvent.objects.count(), PortableJourneyCommand.objects.count())
        self.assertEqual(self.post('/cabinet/actions/', {**invalid, 'action': 'unknown'}).status_code, 422)
        self.assertEqual((FeedbackEvent.objects.count(), PortableJourneyCommand.objects.count()), before)
        self.assertEqual(self.fake.calls, self.probe_calls_at_setup)

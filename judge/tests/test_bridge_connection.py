import socket
import struct
import threading
import zlib
from types import SimpleNamespace

from django.test import SimpleTestCase

from judge.bridge.base_handler import ZlibPacketHandler


class PacketTests(SimpleTestCase):
    def serve(self, *chunks):
        """Send the chunks, hang up, and return the packets seen by a handler that must then end."""
        packets, ended = [], threading.Event()

        class Handler(ZlibPacketHandler):
            def on_packet(self, data):
                packets.append(data)

            def on_disconnect(self):
                ended.set()

        server, client = socket.socketpair()
        self.addCleanup(server.close)
        server.settimeout(5)
        for chunk in chunks:
            client.sendall(chunk)
        client.close()
        thread = threading.Thread(target=Handler, args=(server, ('peer', 1), SimpleNamespace(server_address=None)),
                                  daemon=True)
        thread.start()
        self.assertTrue(ended.wait(3), 'the handler kept reading a closed connection')
        return packets

    def packet(self, text):
        data = zlib.compress(text.encode())
        return struct.pack('!I', len(data)) + data

    def test_whole_packets(self):
        self.assertEqual(self.serve(self.packet('one'), self.packet('two')), ['one', 'two'])

    def test_peer_hangs_up_in_the_middle_of_a_packet(self):
        self.assertEqual(self.serve(self.packet('one'), self.packet('two')[:-3]), ['one'])

    def test_peer_hangs_up_after_the_size(self):
        self.assertEqual(self.serve(struct.pack('!I', 100)), [])

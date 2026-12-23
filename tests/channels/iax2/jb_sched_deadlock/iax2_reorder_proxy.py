"""Twisted UDP proxy that saturates the single IAX2 worker thread while
continuously triggering JB_SCHED -> update_jbsched() collisions with
get_from_jb() on sched_run.

Once a mini voice frame is observed on a call, a background sender thread
continuously feeds the single IAX2 worker thread with alternating:
  - an earlier-timestamp mini-frame (ts - 150 - k) that inserts at the head
    of the jitterbuffer (JB_SCHED -> update_jbsched() with when=1ms), and
  - tail mini-frames (ts) that keep the lone IAX2 worker thread busy holding
    iaxsl[callno] without resetting the 1ms get_from_jb() timer.
"""

import logging
import socket
import struct
import threading
import time
from twisted.internet import protocol, reactor

LOGGER = logging.getLogger(__name__)


class _ReorderUDPProtocol(protocol.DatagramProtocol):
    def __init__(self, peer_a, peer_b):
        self._peer_a = peer_a
        self._peer_b = peer_b
        self._lock = threading.Lock()
        self._active = {}  # dest -> (callno, ts, payload)
        self._stop_event = threading.Event()
        self.injected_count = 0
        self._thread = threading.Thread(target=self._flood_loop, daemon=True)
        self._thread.start()

    def _send(self, data, dest):
        if self.transport:
            self.transport.write(data, dest)

    def datagramReceived(self, data, addr):
        if addr == self._peer_a:
            dest = self._peer_b
        elif addr == self._peer_b:
            dest = self._peer_a
        else:
            return

        # Always forward original packets immediately
        self._send(data, dest)

        # Record latest mini voice frame per destination for the flood thread
        if len(data) >= 4 and (data[0] & 0x80) == 0:
            callno, ts = struct.unpack('!HH', data[:4])
            with self._lock:
                self._active[dest] = (callno, ts, data[4:])

    def _flood_loop(self):
        step = 0
        while not self._stop_event.is_set():
            with self._lock:
                items = list(self._active.items())
            if not items:
                time.sleep(0.005)
                continue

            step += 1
            for dest, (callno, ts, payload) in items:
                # Every 15th iteration (~1.5ms) send an out-of-order head frame
                # (JB_SCHED -> update_jbsched with when=1ms); other 14 iterations
                # send tail frames (JB_OK) to keep the single worker thread
                # saturated without cancelling the 1ms get_from_jb() timer.
                if (step % 15) == 0:
                    earlier_ts = (ts - 150 - (step % 400)) & 0xFFFF
                    pkt = struct.pack('!HH', callno, earlier_ts) + payload
                else:
                    pkt = struct.pack('!HH', callno, ts) + payload
                try:
                    if self.transport:
                        self.transport.getHandle().sendto(pkt, dest)
                        self.injected_count += 1
                except OSError:
                    pass
            # ~10,000 packets/sec per direction -> ~2,000 JB_SCHED/sec + 8,000 JB_OK/sec
            time.sleep(0.0001)

    def stop(self):
        self._stop_event.set()
        self._thread.join(timeout=1.0)


class IAX2ReorderProxy:
    def __init__(self, module_config, test_object):
        listen_port = int(module_config.get('listen-port', 4571))
        peer_a = (
            module_config.get('peer-a-host', '127.0.0.1'),
            int(module_config.get('peer-a-port', 4570)),
        )
        peer_b = (
            module_config.get('peer-b-host', '127.0.0.1'),
            int(module_config.get('peer-b-port', 4569)),
        )

        self._proto = _ReorderUDPProtocol(peer_a, peer_b)
        self._port = reactor.listenUDP(listen_port, self._proto, interface='127.0.0.1')
        LOGGER.info(
            'IAX2ReorderProxy listening on 127.0.0.1:%d (%s <-> %s)',
            listen_port, peer_a, peer_b,
        )
        test_object.register_ami_observer(self._on_ami_connect)
        test_object.register_stop_observer(self._stop)

    def _on_ami_connect(self, ami):
        ami.sendMessage({'Action': 'Command', 'Command': 'iax2 set jb debug on'})

    def _stop(self, result):
        LOGGER.info('IAX2ReorderProxy stopping (injected %d mini-frames)',
                    self._proto.injected_count)
        self._proto.stop()
        if self._port:
            self._port.stopListening()
            self._port = None
        return result

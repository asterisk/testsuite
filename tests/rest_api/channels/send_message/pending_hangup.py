"""
G1: a MESSAGE still pending when the channel is hung up.

Contract, decided 2026-11-11. When the channel hangs up while a MESSAGE is still
pending, the app gets NO ChannelMessageDeliveryStatus. A delivery status travels
as a frame on the channel, and at hangup nobody reads the channel any more, so
the status has nowhere to go. The app learns that the outcome is unknown from
ChannelDestroyed (or StasisEnd) on that channel. This test pins that contract.

The app subscribes to the channel explicitly, sends a MESSAGE, and hangs up the
channel while the SIPp UAS still holds the 200 OK. It must get zero status events
and a ChannelDestroyed for the channel it hung up.

AI assistance: written with Claude Code (Anthropic) and reviewed by the author.
"""

import logging
import traceback

import requests

from twisted.internet import reactor

from asterisk.sipp import SIPpScenario

LOGGER = logging.getLogger(__name__)


class PendingHangup(object):
    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.ari = test_object.ari
        self.ami = None
        self.scenarios = []
        self.channel_id = None
        self.channel_name = None
        self.status_events = []
        self.destroyed = []
        self.hung_up = False

        self.test_object.register_ami_observer(self._on_ami_connection)
        self.test_object.register_ws_event_handler(self._on_ws_event)
        self.test_object.register_stop_observer(self._on_stop)

    def _on_ami_connection(self, ami):
        if ami.id != 0:
            return
        self.ami = ami
        for scenario_def in self.config.get('sipp', []):
            scenario = SIPpScenario(self.test_object.test_name, scenario_def)
            self.scenarios.append(scenario)
            scenario.run(self.test_object)
        reactor.callLater(1.0, self._originate)

    def _originate(self):
        response = self.ari.post('channels', endpoint='PJSIP/bob', app='testsuite')
        LOGGER.info("originate answered %s", response.status_code)

    def _on_ws_event(self, event):
        event_type = event.get('type')
        channel = event.get('channel') or {}

        if event_type == 'StasisStart' and not self.channel_id:
            self.channel_id = channel['id']
            self.channel_name = channel['name']
            self.ari.post('applications', 'testsuite', 'subscription',
                          eventSource='channel:%s' % self.channel_id)
            reactor.callLater(0.5, self._send_message)
            return

        if event_type == 'ChannelMessageDeliveryStatus':
            LOGGER.info("unexpected status event %s", event.get('status'))
            self.status_events.append(event)
            return

        if event_type == 'ChannelDestroyed' and channel.get('id') == self.channel_id:
            LOGGER.info("ChannelDestroyed for %s", channel.get('id'))
            self.destroyed.append(event)

    def _send_message(self):
        url = self.ari.build_url('channels', self.channel_id, 'sendMessage')
        response = requests.post(
            url, params={'content_type': 'text/plain', 'body': 'pending',
                         'request_id': 'pending-at-hangup'}, auth=self.ari.userpass)
        LOGGER.info("sendMessage answered %s", response.status_code)
        reactor.callLater(0.5, self._hangup)

    def _hangup(self):
        self.hung_up = True
        response = self.ari.delete('channels', self.channel_id)
        LOGGER.info("hangup answered %s", response.status_code)
        reactor.callLater(8.0, self._finish)

    def _finish(self):
        self.test_object.stop_reactor()

    def _on_stop(self, *args):
        try:
            for scenario in self.scenarios:
                try:
                    scenario.kill()
                except Exception:
                    pass

            LOGGER.info("summary: hung_up=%s, status events=%d, ChannelDestroyed=%d",
                        self.hung_up, len(self.status_events), len(self.destroyed))

            if not self.hung_up:
                LOGGER.error("Hangup never happened")
                self.test_object.set_passed(False)
            elif self.status_events:
                LOGGER.error("Expected no status event after hangup, got %d",
                             len(self.status_events))
                self.test_object.set_passed(False)
            elif not self.destroyed:
                LOGGER.error("Expected a ChannelDestroyed for %s, got none",
                             self.channel_id)
                self.test_object.set_passed(False)
            elif self.test_object.passed is not False:
                self.test_object.set_passed(True)
        except Exception:
            LOGGER.error("Stop handler raised:\n%s", traceback.format_exc())
            self.test_object.set_passed(False)
        return args[0] if args else None

"""
Test that Asterisk fires ChannelMessageReceived when an in-dialog SIP MESSAGE
is received on a Stasis channel, exactly once per channel.
"""

import logging

from asterisk.sipp import SIPpScenario
from twisted.internet import reactor

LOGGER = logging.getLogger(__name__)


class RecvInDialogMessage(object):
    """Count ChannelMessageReceived events on an active Stasis channel.

    The test waits for the first event, keeps the channel up for a quiet
    period so that a duplicate can still arrive, and then checks that each
    channel got exactly the expected number of events.

    Config keys, all optional:
      expected-count       events for the Stasis channel (default 1)
      subscribe-pjsip-leg  also subscribe the app to the PJSIP channel that
                           sits behind the Stasis channel
      expected-pjsip-count events for that PJSIP channel (default 1)
      quiet-period         seconds to wait after the first event (default 2.0)
    """

    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.channel_id = None
        self.pjsip_channel_id = None
        self.counts = {}
        self.expected_count = self.config.get('expected-count', 1)
        self.quiet_period = self.config.get('quiet-period', 2.0)
        self.subscribe_pjsip_leg = self.config.get('subscribe-pjsip-leg', False)
        self.expected_pjsip_count = self.config.get('expected-pjsip-count', 1)
        self.finishing = False

        self.test_object.register_ami_observer(self._on_ami_connection)
        self.test_object.register_ws_event_handler(self._on_ws_event)
        self.test_object.register_stop_observer(self._on_stop)

    def _on_ami_connection(self, ami):
        if ami.id != 0:
            return
        for scenario_def in self.config.get('sipp', []):
            scenario = SIPpScenario(self.test_object.test_name, scenario_def)
            scenario.run(self.test_object)

    def _on_ws_event(self, event):
        event_type = event.get('type')

        if event_type == 'StasisStart':
            self.channel_id = event.get('channel', {}).get('id')
            LOGGER.debug("Stasis channel up: %s", self.channel_id)
            if self.subscribe_pjsip_leg:
                self._subscribe_pjsip_leg()
            return

        if event_type == 'ChannelMessageReceived':
            msg = event
            channel = event.get('channel')
            LOGGER.debug("ChannelMessageReceived: channel=%s body=%r",
                         channel, event.get('body'))

            expected = self.config.get('expected', {})
            for key, val in expected.items():
                if msg.get(key) != val:
                    LOGGER.error("ChannelMessageReceived field %s: expected %r got %r",
                                 key, val, msg.get(key))
                    self.test_object.set_passed(False)

            if channel is None:
                LOGGER.error("ChannelMessageReceived has no channel field")
                self.test_object.set_passed(False)
            elif channel.get('id') not in (self.channel_id, self.pjsip_channel_id):
                LOGGER.error("ChannelMessageReceived channel %s != stasis channel %s",
                             channel.get('id'), self.channel_id)
                self.test_object.set_passed(False)

            channel_id = channel.get('id') if channel else None
            self.counts[channel_id] = self.counts.get(channel_id, 0) + 1

            if not self.finishing:
                self.finishing = True
                reactor.callLater(self.quiet_period, self._cleanup)

    def _subscribe_pjsip_leg(self):
        channels = self.test_object.ari.get('channels').json()
        legs = [c for c in channels if c.get('name', '').startswith('PJSIP/')]
        if len(legs) != 1:
            LOGGER.error("Expected one PJSIP channel, found %d", len(legs))
            self.test_object.set_passed(False)
            return
        self.pjsip_channel_id = legs[0]['id']
        app = self.test_object.apps.split(',')[0]
        self.test_object.ari.post('applications', app, 'subscription',
                                  eventSource='channel:%s' % self.pjsip_channel_id)
        LOGGER.debug("Subscribed to PJSIP channel %s", self.pjsip_channel_id)

    def _cleanup(self):
        if self.channel_id:
            self.test_object.ari.set_allow_errors(True)
            self.test_object.ari.delete('channels', self.channel_id)
            self.test_object.ari.set_allow_errors(False)
        reactor.callLater(1.0, self.test_object.stop_reactor)

    def _on_stop(self, *args):
        if not self.counts:
            LOGGER.error("No ChannelMessageReceived event for in-dialog MESSAGE")
            self.test_object.set_passed(False)
            return

        expected = {self.channel_id: self.expected_count}
        if self.pjsip_channel_id:
            expected[self.pjsip_channel_id] = self.expected_pjsip_count

        for channel_id in set(expected) | set(self.counts):
            want = expected.get(channel_id, 0)
            got = self.counts.get(channel_id, 0)
            if got != want:
                LOGGER.error("ChannelMessageReceived events for channel %s: "
                             "expected %d got %d", channel_id, want, got)
                self.test_object.set_passed(False)

        if self.test_object.passed is not False:
            self.test_object.set_passed(True)

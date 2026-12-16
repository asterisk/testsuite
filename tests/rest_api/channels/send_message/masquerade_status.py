"""
Copyright (C) 2026

Bug 2 of PR 2118: the delivery keeps a channel pointer captured at send time.
When the PJSIP channel is masqueraded while a MESSAGE is still pending, the
status event must still reach the app and name the surviving channel.

Flow: ARI originates PJSIP/bob into Stasis. We subscribe the app to the channel
explicitly, so events survive the end of the Stasis session. sendMessage goes
out and the SIPp UAS holds the 200 OK for 4 seconds. During that time AMI
Redirect moves the channel. The module logs every channel id and name it sees
and the channel the status event names. """

import logging
import traceback

import requests

from twisted.internet import reactor

from asterisk.sipp import SIPpScenario

LOGGER = logging.getLogger(__name__)


class MasqueradeStatus(object):
    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.ari = test_object.ari
        self.ami = None
        self.scenarios = []
        self.channel_id = None
        self.channel_name = None
        self.seen = []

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
        if event_type in ('StasisStart', 'StasisEnd', 'ChannelDestroyed',
                          'ChannelMessageDeliveryStatus', 'ChannelStateChange',
                          'ChannelVarset', 'ChannelDialplan'):
            LOGGER.info("event %s channel id=%s name=%s %s", event_type,
                        channel.get('id'), channel.get('name'),
                        event.get('status', ''))
        if event_type == 'StasisStart' and not self.channel_id:
            self.channel_id = channel['id']
            self.channel_name = channel['name']
            self.ari.post('applications', 'testsuite', 'subscription',
                          eventSource='channel:%s' % self.channel_id)
            reactor.callLater(0.5, self._send_message)
        if event_type == 'ChannelMessageDeliveryStatus':
            self.seen.append(event)
            reactor.callLater(1.0, self._finish)

    def _give_up(self):
        LOGGER.info("no status event within the wait time")
        self._finish()

    def _send_message(self):
        url = self.ari.build_url('channels', self.channel_id, 'sendMessage')
        response = requests.post(
            url, params={'content_type': 'text/plain', 'body': 'masquerade',
                         'request_id': 'after-masquerade'}, auth=self.ari.userpass)
        LOGGER.info("sendMessage answered %s", response.status_code)
        reactor.callLater(8.0, self._give_up)
        reactor.callLater(1.0, self._redirect)

    def _redirect(self):
        LOGGER.info("AMI redirect of %s", self.channel_name)
        deferred = self.ami.redirect(self.channel_name, 'after-redirect', 's', 1)
        deferred.addCallbacks(
            lambda result: LOGGER.info("redirect result %r", result),
            lambda failure: LOGGER.info("redirect failed %s", failure))

    def _finish(self):
        self.test_object.stop_reactor()

    def _on_stop(self, *args):
        try:
            for scenario in self.scenarios:
                scenario.kill()
            LOGGER.info("original channel id=%s name=%s, status events=%d",
                        self.channel_id, self.channel_name, len(self.seen))
            for event in self.seen:
                LOGGER.info("status event named id=%s name=%s status=%s",
                            event['channel'].get('id'), event['channel'].get('name'),
                            event.get('status'))
        except Exception:
            LOGGER.error("stop handler raised:\n%s", traceback.format_exc())
        if len(self.seen) != 1:
            LOGGER.error("Expected exactly 1 status event after the masquerade, got %d",
                         len(self.seen))
            self.test_object.set_passed(False)
        elif self.seen[0].get('channel', {}).get('id') != self.channel_id:
            LOGGER.error("Status event names channel %r, expected the surviving %r",
                         self.seen[0].get('channel', {}).get('id'), self.channel_id)
            self.test_object.set_passed(False)
        elif self.seen[0].get('status') != 'delivered':
            LOGGER.error("Expected status delivered, got %r", self.seen[0].get('status'))
            self.test_object.set_passed(False)
        elif self.test_object.passed is not False:
            self.test_object.set_passed(True)
        return args[0] if args else None

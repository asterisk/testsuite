"""
Copyright (C) 2026

Scenario with two PJSIP legs in one ARI bridge. SIPp 'alice' calls in and the
ARI application originates 'bob'. Both are bridged, then sendMessage is called
on alice's channel. Used by tests that check what the bridge peer sees.
"""

import logging
import traceback

import requests

from twisted.internet import reactor

from asterisk.sipp import SIPpScenario

LOGGER = logging.getLogger(__name__)


class BridgedLegsScenario(object):
    """Bridge two PJSIP channels, send one MESSAGE on alice, check the peer."""

    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.ari = test_object.ari

        self.scenarios = []
        self.alice_id = None
        self.bob_id = None
        self.bridge_id = None
        self.entered_bridge = set()
        self.sent = False
        self.events = []
        self.completed = False

        self.request_id = self.config.get('request_id', 'bridged-legs')
        self.expect_status = self.config.get('expect-status', 'delivered')
        self.quiet_time = float(self.config.get('quiet-time', 2.0))
        self.forbidden_log = self.config.get('forbidden-log', [])

        self.test_object.register_ami_observer(self._on_ami_connection)
        self.test_object.register_ws_event_handler(self._on_ws_event)
        self.test_object.register_stop_observer(self._on_stop)

    def _on_ami_connection(self, ami):
        if ami.id != 0:
            return
        for scenario_def in self.config.get('sipp', []):
            scenario = SIPpScenario(self.test_object.test_name, scenario_def)
            self.scenarios.append(scenario)
            scenario.run(self.test_object)

    def _fail(self, text, *args):
        LOGGER.error(text, *args)
        self.test_object.set_passed(False)

    def _on_ws_event(self, event):
        event_type = event.get('type')

        if event_type == 'StasisStart':
            channel = event.get('channel', {})
            name = channel.get('name') or ''
            if name.startswith('PJSIP/alice') and not self.alice_id:
                self.alice_id = channel['id']
                response = self.ari.post('channels', endpoint='PJSIP/bob',
                                         app='testsuite')
                if response.status_code // 100 != 2:
                    self._fail("Originate bob failed: %d", response.status_code)
                    self.test_object.stop_reactor()
            elif name.startswith('PJSIP/bob') and not self.bob_id:
                self.bob_id = channel['id']
                self._bridge_both()
            return

        if event_type == 'ChannelEnteredBridge':
            self.entered_bridge.add(event['channel']['id'])
            if len(self.entered_bridge) == 2 and not self.sent:
                reactor.callLater(1.0, self._send_message)
            return

        if event_type == 'ChannelMessageDeliveryStatus':
            self.events.append(event)
            if event.get('request_id') != self.request_id:
                self._fail("Status event for unknown request_id: %r", event)
            elif event.get('status') != self.expect_status:
                self._fail("Expected status %r, got %r", self.expect_status,
                           event.get('status'))
            elif event.get('channel', {}).get('id') != self.alice_id:
                self._fail("Status event names channel %r, expected alice %r",
                           event.get('channel', {}).get('id'), self.alice_id)
            reactor.callLater(self.quiet_time, self._finish)

    def _bridge_both(self):
        response = self.ari.post('bridges', type='mixing')
        if response.status_code // 100 != 2:
            self._fail("Create bridge failed: %d", response.status_code)
            self.test_object.stop_reactor()
            return
        self.bridge_id = response.json()['id']
        response = self.ari.post('bridges', self.bridge_id, 'addChannel',
                                 channel='%s,%s' % (self.alice_id, self.bob_id))
        if response.status_code // 100 != 2:
            self._fail("addChannel failed: %d", response.status_code)
            self.test_object.stop_reactor()

    def _send_message(self):
        self.sent = True
        url = self.ari.build_url('channels', self.alice_id, 'sendMessage')
        response = requests.post(
            url,
            params={'content_type': 'text/plain', 'body': 'Hello from ARI plain text',
                    'request_id': self.request_id},
            auth=self.ari.userpass)
        if response.status_code != 202:
            self._fail("sendMessage expected 202, got %d %s",
                       response.status_code, response.text)
            self.test_object.stop_reactor()

    def _finish(self):
        if self.completed:
            return
        self.completed = True
        self.ari.set_allow_errors(True)
        for channel_id in (self.alice_id, self.bob_id):
            if channel_id:
                self.ari.delete('channels', channel_id)
        self.ari.set_allow_errors(False)
        reactor.callLater(1.0, self.test_object.stop_reactor)

    def _check_log(self):
        path = '%s/var/log/asterisk/full.txt' % self.test_object.ast[0].base
        try:
            with open(path, errors='replace') as log:
                text = log.read()
        except IOError:
            LOGGER.warning("Could not read %s, skipping log check", path)
            return
        for needle in self.forbidden_log:
            if needle in text:
                self._fail("Asterisk log contains %r", needle)

    def _on_stop(self, *args):
        try:
            self._verify_and_cleanup()
        except Exception:
            LOGGER.error("Stop handler raised:\n%s", traceback.format_exc())
            self.test_object.set_passed(False)
        return args[0] if args else None

    def _verify_and_cleanup(self):
        for scenario in self.scenarios:
            try:
                scenario.kill()
            except Exception:
                pass

        if not self.sent:
            self._fail("sendMessage was never called")
        if len(self.events) != 1:
            self._fail("Expected exactly 1 delivery status event, got %d",
                       len(self.events))
        self._check_log()

        if self.test_object.passed is not False:
            self.test_object.set_passed(True)

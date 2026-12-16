"""
Characterization L2: sendMessage on one member of a softmix bridge with a
third member.

alice, bob and carol are PJSIP legs in one mixing bridge. sendMessage goes to
alice. This module does not judge scope. It records, for every leg, whether it
got a MESSAGE, what the app got as status events, and whether Asterisk logged
"Don't know how to indicate condition". The only failure is a harness error.

AI assistance: written with Claude Code (Anthropic) and reviewed by the author.
"""

import logging
import traceback

import requests

from twisted.internet import reactor

from asterisk.sipp import SIPpScenario

LOGGER = logging.getLogger(__name__)


class SoftmixThreeParty(object):
    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.ari = test_object.ari

        self.scenarios = []
        self.legs = {}
        self.bridge_id = None
        self.entered = set()
        self.sent = False
        self.status_events = []
        self.send_status_code = None
        self.completed = False
        self.request_id = 'softmix-three'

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

    def _on_ws_event(self, event):
        event_type = event.get('type')

        if event_type == 'StasisStart':
            channel = event.get('channel', {})
            name = channel.get('name') or ''
            for leg in ('alice', 'bob', 'carol'):
                if name.startswith('PJSIP/%s' % leg) and leg not in self.legs:
                    self.legs[leg] = channel['id']
                    if leg == 'alice':
                        self._originate('bob')
                    elif leg == 'bob':
                        self._originate('carol')
                    elif leg == 'carol':
                        self._bridge_all()
                    break
            return

        if event_type == 'ChannelEnteredBridge':
            self.entered.add(event['channel']['id'])
            if len(self.entered) == 3 and not self.sent:
                reactor.callLater(1.0, self._send_message)
            return

        if event_type == 'ChannelMessageDeliveryStatus':
            self.status_events.append(event)
            LOGGER.info("L2 status event request_id=%s status=%s channel=%s",
                        event.get('request_id'), event.get('status'),
                        event.get('channel', {}).get('name'))
            reactor.callLater(2.0, self._finish)

    def _originate(self, leg):
        response = self.ari.post('channels', endpoint='PJSIP/%s' % leg, app='testsuite')
        LOGGER.info("L2 originate %s answered %s", leg, response.status_code)

    def _bridge_all(self):
        response = self.ari.post('bridges', type='mixing')
        self.bridge_id = response.json()['id']
        ids = ','.join(self.legs[leg] for leg in ('alice', 'bob', 'carol'))
        response = self.ari.post('bridges', self.bridge_id, 'addChannel', channel=ids)
        LOGGER.info("L2 addChannel answered %s", response.status_code)

    def _send_message(self):
        self.sent = True
        url = self.ari.build_url('channels', self.legs['alice'], 'sendMessage')
        response = requests.post(
            url,
            params={'content_type': 'text/plain', 'body': 'softmix three',
                    'request_id': self.request_id},
            auth=self.ari.userpass)
        self.send_status_code = response.status_code
        LOGGER.info("L2 sendMessage on alice answered %s", response.status_code)
        reactor.callLater(6.0, self._finish)

    def _finish(self):
        if self.completed:
            return
        self.completed = True
        self.ari.set_allow_errors(True)
        for channel_id in self.legs.values():
            self.ari.delete('channels', channel_id)
        self.ari.set_allow_errors(False)
        reactor.callLater(1.0, self.test_object.stop_reactor)

    def _on_stop(self, *args):
        try:
            for scenario in self.scenarios:
                try:
                    scenario.kill()
                except Exception:
                    pass
            LOGGER.info("L2 summary: sendMessage HTTP %s, legs %s, entered bridge %d, "
                        "status events %d", self.send_status_code, sorted(self.legs),
                        len(self.entered), len(self.status_events))
            for event in self.status_events:
                LOGGER.info("L2 status %s from %s", event.get('status'),
                            event.get('channel', {}).get('name'))
            if self.send_status_code is None:
                LOGGER.error("L2 harness error: sendMessage was never called")
                self.test_object.set_passed(False)
            elif self.test_object.passed is not False:
                self.test_object.set_passed(True)
        except Exception:
            LOGGER.error("Stop handler raised:\n%s", traceback.format_exc())
            self.test_object.set_passed(False)
        return args[0] if args else None

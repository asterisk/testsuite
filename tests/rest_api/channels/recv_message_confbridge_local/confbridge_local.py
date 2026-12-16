"""Check received-message events across Local channels and ConfBridge."""

import logging

from asterisk.sipp import SIPpScenario
from twisted.internet import reactor

LOGGER = logging.getLogger(__name__)
BODY = 'Hello from sender\r\n'


def channel_role(name):
    if name.startswith('PJSIP/sender-'):
        return 'sender PJSIP'
    if name.startswith('PJSIP/receiver-'):
        return 'receiver PJSIP'
    if name.startswith('Local/sender@conference-'):
        return 'sender Local' + name[-2:]
    if name.startswith('Local/receiver@conference-'):
        return 'receiver Local' + name[-2:]
    return None


class ConfBridgeLocal(object):
    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.channels = {}
        self.events = {}
        self.scenarios = []
        self.completed = 0
        self.body = module_config.get('body', BODY)
        self.content_type = module_config.get('content-type', 'text/plain')
        self.local_content_type = module_config.get('local-content-type')

        test_object.register_ami_observer(self._on_ami_connection)
        test_object.register_ws_event_handler(self._on_ws_event)
        test_object.register_stop_observer(self._on_stop)

    def _on_ami_connection(self, ami):
        if ami.id != 0:
            return
        for scenario_def in self.config.get('sipp', []):
            scenario = SIPpScenario(self.test_object.test_name, scenario_def)
            self.scenarios.append(scenario)
            scenario.run(self.test_object).addCallback(self._on_sipp_complete)

    def _on_sipp_complete(self, scenario):
        if not scenario.passed:
            LOGGER.error('SIPp scenario %s failed', scenario.name)
            self.test_object.set_passed(False)
        self.completed += 1
        if self.completed == len(self.scenarios):
            reactor.callLater(2.0, self.test_object.stop_reactor)
        return scenario

    def _on_ws_event(self, event):
        channel = event.get('channel', {})
        role = channel_role(channel.get('name', ''))
        if not role:
            return

        self.channels.setdefault(role, set()).add(channel.get('id'))
        if event.get('type') != 'ChannelMessageReceived':
            return

        self.events.setdefault(role, []).append(event)
        if event.get('body') != self.body:
            LOGGER.error('%s received unexpected body %r', role, event.get('body'))
            self.test_object.set_passed(False)
        if role == 'sender PJSIP':
            if event.get('content_type') != self.content_type:
                LOGGER.error('Sender PJSIP event has wrong content type: %r', event)
                self.test_object.set_passed(False)
        elif self.local_content_type:
            if event.get('content_type') != self.local_content_type:
                LOGGER.error('%s event has wrong content type: %r', role, event)
                self.test_object.set_passed(False)
        elif any(key in event for key in ('content_type', 'from', 'to')):
            LOGGER.error('%s event has unexpected message metadata: %r', role, event)
            self.test_object.set_passed(False)

    def _on_stop(self, *args):
        expected = {
            'sender PJSIP': 1,
            'sender Local;1': 0,
            'sender Local;2': 1,
            'receiver Local;1': 1,
            'receiver Local;2': 0,
            'receiver PJSIP': 0,
        }
        for role, count in expected.items():
            channels = self.channels.get(role, set())
            events = self.events.get(role, [])
            if len(channels) != 1 or None in channels:
                LOGGER.error('Expected one %s channel, got %r', role, channels)
                self.test_object.set_passed(False)
            if len(events) != count:
                LOGGER.error('Expected %d events for %s, got %d', count, role, len(events))
                self.test_object.set_passed(False)

        if self.completed != 2:
            LOGGER.error('Expected both SIPp scenarios to finish, got %d', self.completed)
            self.test_object.set_passed(False)
        if self.test_object.passed is not False:
            self.test_object.set_passed(True)
        return args[0] if args else None

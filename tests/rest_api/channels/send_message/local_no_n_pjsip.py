"""
Characterization L5 (rebuilt): Local pair WITHOUT /n, MESSAGE pending, on the
L1 topology.

SIPp UAC calls into the dialplan. Dial(Local/s@stasis-leg) without /n runs the
Local pair. The PJSIP leg is bridged to Local;1 by the dialplan's Dial. The app
gets Local;2 in Stasis, subscribes to it explicitly, and calls sendMessage on it
while the MESSAGE is pending.

Records only. Does not judge scope. Writes what the app sees, and whether
LocalOptimizationBegin / LocalOptimizationEnd fired in full.txt.

AI assistance: written with Claude Code (Anthropic) and reviewed by the author.
"""

import logging
import traceback

import requests

from twisted.internet import reactor

from asterisk.sipp import SIPpScenario

LOGGER = logging.getLogger(__name__)


class LocalNoNPjsip(object):
    def __init__(self, module_config, test_object):
        self.config = module_config
        self.test_object = test_object
        self.ari = test_object.ari

        self.scenarios = []
        self.app_id = None
        self.app_name = None
        self.sent = False
        self.send_status_code = None
        self.status_events = []
        self.stasis_names = []
        self.completed = False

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
        channel = event.get('channel') or {}

        if event_type == 'StasisStart':
            name = channel.get('name') or ''
            self.stasis_names.append(name)
            if self.app_id is None and name.startswith('Local/') and ';2' in name:
                self.app_id = channel['id']
                self.app_name = name
                self.ari.post('applications', 'testsuite', 'subscription',
                              eventSource='channel:%s' % self.app_id)
                reactor.callLater(1.0, self._send_message)
            return

        if event_type == 'ChannelMessageDeliveryStatus':
            self.status_events.append(event)
            LOGGER.info("L5b status event status=%s channel=%s",
                        event.get('status'), channel.get('name'))
            reactor.callLater(2.0, self._finish)

    def _send_message(self):
        self.sent = True
        url = self.ari.build_url('channels', self.app_id, 'sendMessage')
        response = requests.post(
            url,
            params={'content_type': 'text/plain',
                    'body': 'Hello from ARI plain text',
                    'request_id': 'local-no-n'},
            auth=self.ari.userpass)
        self.send_status_code = response.status_code
        LOGGER.info("L5b sendMessage on %s answered %s", self.app_name,
                    response.status_code)
        reactor.callLater(6.0, self._finish)

    def _finish(self):
        if self.completed:
            return
        self.completed = True
        self.ari.set_allow_errors(True)
        if self.app_id:
            self.ari.delete('channels', self.app_id)
        self.ari.set_allow_errors(False)
        reactor.callLater(1.0, self.test_object.stop_reactor)

    def _on_stop(self, *args):
        try:
            for scenario in self.scenarios:
                try:
                    scenario.kill()
                except Exception:
                    pass
            path = '%s/var/log/asterisk/full.txt' % self.test_object.ast[0].base
            try:
                with open(path, errors='replace') as log:
                    text = log.read()
            except IOError:
                text = ''
            begins = text.count('LocalOptimizationBegin')
            ends = text.count('LocalOptimizationEnd')
            LOGGER.info("L5b summary: sendMessage HTTP %s, app channel %s, "
                        "status events %d, LocalOptimizationBegin %d, "
                        "LocalOptimizationEnd %d", self.send_status_code,
                        self.app_name, len(self.status_events), begins, ends)
            for event in self.status_events:
                LOGGER.info("L5b app got status %s", event.get('status'))
            if self.send_status_code is None:
                LOGGER.error("L5b harness error: sendMessage was never called")
                self.test_object.set_passed(False)
            elif self.test_object.passed is not False:
                self.test_object.set_passed(True)
            LOGGER.info("L5b guard: sendMessage on Local;2 returned %s", self.send_status_code)
        except Exception:
            LOGGER.error("Stop handler raised:\n%s", traceback.format_exc())
            self.test_object.set_passed(False)
        return args[0] if args else None

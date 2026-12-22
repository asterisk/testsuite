"""Change the MWI resource list during the test.

Installs mwilist_changed.conf over mwilist.conf and reloads res_pjsip, so the
next refresh of the list subscription keeps a100 (mb100), drops a101 (mb101)
and adds a102 (mb102).

Once the reload is done, mb100 is updated. The NOTIFY for that tells the SIPp
scenario that it can refresh the subscription.
"""

import logging
import os

LOGGER = logging.getLogger(__name__)


def change_list(test_object, triggered_by, source, extra):
    """Callback: install the changed list and reload res_pjsip"""

    def reload_done(cli):
        """The CLI command ended, check that the reload worked"""
        if 'reloaded successfully' not in cli.output:
            LOGGER.error("res_pjsip reload failed: %s", cli.output)
            test_object.set_passed(False)
            return
        test_object.ami[0].sendMessage({
            'Action': 'MWIUpdate',
            'Mailbox': 'mb100',
            'NewMessages': '4',
            'OldMessages': '0'
        })

    def reload_failed(failure):
        """The CLI command could not be run"""
        LOGGER.error("res_pjsip reload failed: %s", failure)
        test_object.set_passed(False)

    ast = test_object.ast[0]
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'mwilist_changed.conf')
    LOGGER.info("Changing the MWI list to a100,a102")
    ast.install_config(path, 'mwilist.conf')
    deferred = ast.cli_exec('module reload res_pjsip.so')
    deferred.addCallbacks(reload_done, reload_failed)
    return True

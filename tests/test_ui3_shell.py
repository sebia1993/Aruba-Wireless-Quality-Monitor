import re
import unittest

from awqm.operations_shell import operations_shell


class ConsoleTests(unittest.TestCase):
    def test_menu_and_routes(self):
        for desktop in (False, True):
            page = operations_shell(desktop=desktop, role="operator").decode()
            nav = page.split('<nav id="nav"', 1)[1].split('</nav>', 1)[0]
            self.assertEqual(re.findall('data-view="([^"]+)"', nav),
                             ['overview', 'observations', 'incidents', 'diagnostics', 'settings'])
            self.assertEqual(re.findall('data-settings-tab="([^"]+)"', page),
                             ['devices', 'groups', 'account', 'collection', 'data', 'display', 'advanced'])
            for old in ['operations', 'admin', 'noc']:
                self.assertIn(f'data-view="{old}"', page)
            self.assertIn('id="expand-detail"', page)
            self.assertNotIn('{{', page)

    def test_display_scope_never_injects_markup(self):
        page = operations_shell(desktop=False, role='operator', preference_scope='"><script>bad()</script>').decode()
        self.assertNotIn('bad()', page)
        self.assertIn('data-preference-scope=""', page)
        scope = 'c' * 64
        self.assertIn(f'data-preference-scope="{scope}"', operations_shell(
            desktop=False, role='operator', preference_scope=scope).decode())

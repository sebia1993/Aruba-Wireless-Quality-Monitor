import re
import unittest
from unittest.mock import patch

from awqm.operations_shell import operations_shell


class ConsoleTests(unittest.TestCase):
    def test_menu_and_routes(self):
        for desktop in (False, True):
            page = operations_shell(desktop=desktop, role="operator").decode()
            nav = page.split('<nav id="nav"', 1)[1].split('</nav>', 1)[0]
            self.assertEqual(re.findall('data-view="([^"]+)"', nav),
                             ['overview', 'observations', 'settings'])
            self.assertEqual(re.findall('data-settings-tab="([^"]+)"', page),
                             ['devices', 'collection', 'quality', 'data', 'display'])
            self.assertIn('data-settings-tab="display"', page)
            self.assertNotIn('data-settings-tab="hang"', page)
            self.assertNotIn('<details id="settings-advanced"', page)
            self.assertNotIn('id="overview-service-control"', page)
            self.assertIn('data-view="noc"', page)
            self.assertIn('<details id="operator-display-settings"', page)
            self.assertIn('<summary>글자, 색상 및 표 설정</summary>', page)
            for removed in ("operator-display-settings-btn", "operator-palette-open", "operator-display-freeze", "operator-apply-update", "refresh"):
                self.assertNotIn(f'id="{removed}"', page)
            self.assertIn('id="operator-collection-control"', page)
            self.assertIn('AP 상태', nav)
            self.assertNotIn('id="quality-pages" aria-label="품질 및 장애 화면" hidden', page)
            self.assertNotIn('id="quality-incidents"', page)
            self.assertNotIn('id="topbar-diagnostics"', page)
            for retired in ("kiosk-slide-period","wlc-quick-scope","prepare-handoff","check-service-setup"):
                self.assertNotIn(f'id="{retired}"',page)
            self.assertIn('id="expand-detail"', page)
            self.assertNotIn('{{', page)

    def test_display_scope_never_injects_markup(self):
        page = operations_shell(desktop=False, role='operator', preference_scope='"><script>bad()</script>').decode()
        self.assertNotIn('bad()', page)
        self.assertIn('data-preference-scope=""', page)
        scope = 'c' * 64
        self.assertIn(f'data-preference-scope="{scope}"', operations_shell(
            desktop=False, role='operator', preference_scope=scope).decode())

    def test_runtime_version_applies_to_both_hosts_and_ignores_invalid_text(self):
        for desktop in (True, False):
            with patch("awqm.operations_shell.__version__", "2.3.4-rc.5", create=True):
                page = operations_shell(desktop=desktop, role="operator").decode()
            self.assertIn('id="awqm-runtime-version" class="app-runtime-version">AWQM v2.3.4-rc.5</span>', page)
            self.assertIn('id="awqm-settings-version" class="app-runtime-version" hidden>현재 AWQM 버전: v2.3.4-rc.5</p>', page)
            with patch("awqm.operations_shell.__version__", "<img src=FIXTURE-SENTINEL>", create=True):
                page = operations_shell(desktop=desktop, role="operator").decode()
            self.assertNotIn("FIXTURE-SENTINEL", page)
            self.assertIn("현재 AWQM 버전: 미확인", page)

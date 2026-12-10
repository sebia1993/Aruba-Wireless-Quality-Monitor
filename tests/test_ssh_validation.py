import unittest
from unittest.mock import Mock, patch

from awqm.collector import PinnedSSH
from awqm.ssh_shell import ShellDisconnected
from tools.ssh_validation import validate

class SSHValidationTests(unittest.TestCase):
    def test_actual_loopback_ssh_and_host_pinning(self):
        r=validate()
        self.assertEqual(r["result"],"pass")
        self.assertEqual(len(r["checks"]),5)
        self.assertTrue(all(x=="pass" for x in r["checks"].values()))
        self.assertFalse(r["real_wlc_validated"])
        self.assertFalse(r["enterprise_aaa_validated"])


    def test_pinned_collector_reuses_one_tcp_socket_and_bounds_connect(self):
        ssh = PinnedSSH("127.0.0.1", "fixture")
        wire, client = Mock(), Mock()
        with patch("awqm.collector.socket.create_connection", return_value=wire) as dial:
            ssh._connect_client(client, "fixture", "fixture")
        dial.assert_called_once_with(("127.0.0.1", 22), timeout=4.0)
        self.assertIs(client.connect.call_args.kwargs["sock"], wire)
        wire.close.assert_not_called()

    def test_tcp_timeout_does_not_attempt_auth_or_a_second_connection(self):
        ssh = PinnedSSH("127.0.0.1", "fixture")
        client = Mock()
        with patch("awqm.collector.socket.create_connection", side_effect=TimeoutError) as dial:
            with self.assertRaises(ShellDisconnected):
                ssh._connect_client(client, "fixture", "fixture")
        dial.assert_called_once()
        client.connect.assert_not_called()

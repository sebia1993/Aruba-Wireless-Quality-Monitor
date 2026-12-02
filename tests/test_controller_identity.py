import unittest
from unittest.mock import Mock

from awqm.controller_identity import lookup_hostname, valid_hostname
from awqm.ssh_shell import ShellPromptTimeout, ShellSession
from test_scheduler import Channel, Clock, Transport


class ControllerIdentityTests(unittest.TestCase):
    def shell(self, greeting):
        channel = Channel([greeting])
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        return session, channel

    def test_reported_prompt_and_changed_markers_survive_split_responses(self):
        session, channel = self.shell(b"fixture*#")
        channel.next_response = [
            b"show hostname\r\nhostname is ",
            "서울 WLC-2".encode("utf-8") + b"\r\nfixture#",
        ]
        self.assertEqual(lookup_hostname(session), ("서울 WLC-2", "confirmed"))
        channel.next_response = [b"show cpuload\r\nrows end in #\r\nother#",
                          b" is a data line\r\nfixture^#"]
        self.assertEqual(session.run("show cpuload"), "rows end in #\nother# is a data line")
        self.assertEqual(channel.sent, ["no paging\n", "show hostname\n", "show cpuload\n"])

    def test_aruba_user_mode_and_marked_contexts(self):
        for opening, closing in [
            (b"(Fixture MCC) *[mynode] # ", b"(Fixture MCC) ^[mynode] # "),
            (b"(Fixture-MCC) >", b"(Fixture-MCC)*#"),
            (b"fixture-1>", b"fixture-1*#"),
        ]:
            with self.subTest(opening=opening):
                session, channel = self.shell(opening)
                channel.next_response = [b"show hostname\r\n% Permission denied\r\n" + closing]
                self.assertEqual(lookup_hostname(session), (None, "permission_denied"))
                self.assertFalse(channel.closed)

    def test_non_unicode_banner_does_not_obscure_ascii_prompt(self):
        session, channel = self.shell("승인된 사용자만".encode("cp949") + b"\r\nfixture*#")
        channel.next_response = [b"show hostname\r\nhostname is Device 5\r\nfixture*#"]
        self.assertEqual(lookup_hostname(session), ("Device 5", "confirmed"))

    def test_controller_can_redraw_its_prompt_when_echoing_the_command(self):
        session, channel = self.shell(b"fixture*#")
        channel.next_response = [b"\r\nfixture*# show hostname\r\nhostname is Actual Name\r\nfixture#"]
        self.assertEqual(lookup_hostname(session), ("Actual Name", "confirmed"))
        channel.next_response = [b"unrelated# show hostname\r\nhostname is Unconfirmed\r\nfixture#"]
        self.assertEqual(lookup_hostname(session), (None, "parse_error"))

    def test_missing_prompt_is_an_open_failure(self):
        for banner in (b"Login information ends with #", b"press return to continue >", b"-----#"):
            with self.subTest(banner=banner), self.assertRaises(ShellPromptTimeout):
                self.shell(banner)

    def test_delayed_initial_prompt_uses_full_open_timeout(self):
        clock = Clock()
        channel = Channel([b"fixture*#"])
        channel.recv_ready = lambda: clock.now() >= 12 and bool(channel.chunks)
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        self.assertGreaterEqual(clock.now(), 12)

    def test_timeout_or_closed_channel_after_open_is_a_hostname_transport_failure(self):
        for closed in (False, True):
            with self.subTest(closed=closed):
                session, channel = self.shell(b"fixture*#")
                channel.next_response = [b"show hostname\r\nhostname is Unconfirmed\r\n"]
                channel.closed = closed
                self.assertEqual(lookup_hostname(session), (None, "transport_error"))
                self.assertIsNone(session.channel)
                self.assertIsNone(session.prompt)

    def test_literal_pager_text_inside_a_hostname_never_sends_space(self):
        session, channel = self.shell(b"fixture*#")
        clock_sleep = session.sleep
        channel.next_response = [b"show hostname\r\nhostname is Floor --More--"]

        def finish_reply(delay):
            clock_sleep(delay)
            session.sleep = clock_sleep
            channel.chunks.append(b"\r\nfixture*#")

        session.sleep = finish_reply
        self.assertEqual(lookup_hostname(session), ("Floor --More--", "confirmed"))
        self.assertEqual(channel.sent, ["no paging\n", "show hostname\n"])

    def test_a_paged_reply_advances_once_and_preserves_the_output(self):
        session, channel = self.shell(b"fixture*#")
        send = channel.sendall

        def send_part(command):
            send(command)
            if command == " ":
                channel.chunks.append(b"part two\r\nfixture#")

        channel.sendall = send_part
        channel.next_response = [b"show version\r\npart one\r\n--More--\r\n"]
        self.assertEqual(session.run("show version"), "part one\npart two")
        self.assertEqual(channel.sent, ["no paging\n", "show version\n", " "])

    def test_failure_categories_never_use_prompt_or_cli_output_as_name(self):
        for raw, status in [
            ("% Invalid input detected", "unsupported"), ("% Permission denied", "permission_denied"),
            ("fixture#", "parse_error"), ("hostname is " + "A" * 64, "parse_error"),
            ("hostname is A\nhostname is B", "parse_error"), ("hostname is A\x00B", "parse_error"),
            ("hostname is A\u202eB", "parse_error"), ("Free-form banner\nhostname is HQ", "parse_error"),
        ]:
            with self.subTest(raw=raw):
                session = Mock()
                session.run.return_value = raw
                self.assertEqual(lookup_hostname(session), (None, status))
        session = Mock()
        session.run.side_effect = OSError("private channel failure detail")
        self.assertEqual(lookup_hostname(session), (None, "transport_error"))

    def test_permitted_hostname_characters_and_length(self):
        session = Mock()
        for name in ("A", "A" * 63, "Floor #2 (QA) *?", "동관 WLC+1", "Permission denied",
                     "% Invalid command"):
            with self.subTest(name=name):
                session.run.return_value = "hostname is " + name
                self.assertEqual(lookup_hostname(session), (name, "confirmed"))
                self.assertTrue(valid_hostname(name))
        for value in (None, "", " ", "A\nB", "A\x7f", "\ufffd", "A" * 64):
            self.assertFalse(valid_hostname(value))


if __name__ == "__main__":
    unittest.main()

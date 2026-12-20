import unittest
from awqm.scheduler import Scheduler,Protection,Poll
from awqm.ssh_shell import ShellSession,ShellError

class Clock:
    def __init__(self):self.t=0
    def now(self):return self.t
    def sleep(self,n):self.t+=n

class Channel:
    def __init__(self, chunks, paging_response=None):
        self.next_response=[];self.chunks=list(chunks);self.sent=[];self.closed=False
        greeting = b"".join(self.chunks).rstrip().splitlines()
        self.paging_response = greeting[-1] if paging_response is None and greeting else paging_response
    def recv_ready(self):return bool(self.chunks)
    def recv(self,n):return self.chunks.pop(0)
    def sendall(self, x):
        self.sent.append(x)
        if x.startswith("show "):
            self.chunks.extend(self.next_response)
            self.next_response = []
        if x == "no paging\n" and self.paging_response:
            self.chunks.append(self.paging_response)
    def close(self):self.closed=True

class Transport:
    def __init__(self,c):self.client=self;self.c=c
    def invoke_shell(self,**kw):return self.c
    def close(self):pass

class SchedulerTests(unittest.TestCase):
    def test_priority_no_overlap(self):
        s=Scheduler(mode="standard")
        self.assertEqual(s.next(0).name,"show cpuload")
        self.assertIsNone(s.next(1))
        s.protection.cpu(20,1);s.finish(1)
        self.assertEqual(s.next(1).name,"show ap radio-summary")
        s.finish(80)
        self.assertGreater(s.due["show ap radio-summary"],80)
    def test_resume_does_not_replay_ten_minutes_of_missed_cpu_slots(self):
        cpu = Poll("show cpuload", 30, 10, 0)
        scheduler = Scheduler(start=0, polls=(cpu,), mode="standard")
        self.assertEqual(scheduler.next(0), cpu)
        scheduler.finish(1)
        self.assertEqual(scheduler.next(601), cpu)
        self.assertIsNone(scheduler.next(601))
        scheduler.finish(602)
        self.assertIsNone(scheduler.next(602))
        self.assertIsNone(scheduler.next(630))
        self.assertEqual(scheduler.next(631), cpu)

    def test_inventory_advance_reuses_single_periodic_slot(self):
        inv = Poll("show ap database long", 600, 60, 5)
        cpu = Poll("show cpuload", 30, 10, 0)
        s = Scheduler(polls=(inv, cpu), mode="standard")
        s.due.update({inv.name: 600, cpu.name: 180})
        s.protection.cpu(30, 160)
        self.assertEqual("accepted", s.request_inventory_advance(170, 0, deadline=210))
        self.assertEqual("coalesced", s.request_inventory_advance(172, 0, deadline=212))
        self.assertEqual(600, s.due[inv.name])
        self.assertEqual(cpu, s.next(180))
        s.protection.cpu(25, 181); s.finish(181)
        self.assertEqual(inv, s.next(181)); s.finish(185)
        self.assertEqual(781, s.due[inv.name])
        self.assertIsNone(s.inventory_advance)
        s.protection.cpu(25, 345)
        self.assertEqual("cooldown", s.request_inventory_advance(350, 185, deadline=365))
        self.assertEqual(781, s.due[inv.name])

    def test_inventory_advance_revokes_before_dispatch_without_moving_schedule(self):
        inv = Poll("show ap database long", 600, 60, 5)
        for pause in (False, True):
            s = Scheduler(polls=(inv,), mode="standard")
            s.due[inv.name] = 600
            self.assertEqual("protected", s.request_inventory_advance(180, 0, deadline=210))
            s.protection.cpu(24, 175)
            self.assertEqual("accepted", s.request_inventory_advance(180, 0, deadline=210))
            if pause:
                s.paused = True
            else:
                s.protection.cpu(72, 181)
            self.assertIsNone(s.next(182))
            self.assertIsNone(s.inventory_advance)
            self.assertEqual(600, s.due[inv.name])
        s = Scheduler(polls=(inv,), mode="standard")
        s.due[inv.name] = 205
        s.protection.cpu(35, 180)
        self.assertEqual("scheduled_soon", s.request_inventory_advance(180, 0, deadline=210))
        self.assertIsNone(s.inventory_advance)

    def test_cpu_protection(self):
        p=Protection();d=Poll("detail",60,30,4,True)
        p.cpu(20,0);self.assertTrue(p.allowed(d,0))
        p.cpu(75,30);p.cpu(75,60);self.assertFalse(p.allowed(d,60))
        p.cpu(88,70);self.assertEqual(p.effective(70),"critical")
        p.cpu(20,80);p.cpu(20,90);p.cpu(20,100);self.assertTrue(p.allowed(d,100))
        self.assertFalse(p.allowed(d,200))
    def test_budget(self):
        p=Protection();p.cpu(20,0)
        p.account(0,11,True)
        self.assertFalse(p.allowed(Poll("detail",60,30,4,True),12))
    def test_shell(self):
        c=Channel([b"(demo) [node] # "])
        clock=Clock();s=ShellSession(Transport(c),clock.now,clock.sleep)
        s.open();c.next_response=[b"show cpuload\r\nuser 1%, system 2%, idle 97%\r\n(demo) [node] # "]
        self.assertEqual(s.run("show cpuload"),"user 1%, system 2%, idle 97%")
        self.assertEqual(c.sent,["no paging\n", "show cpuload\n"])
    def test_prompt_with_trailing_newline(self):
        c=Channel([b"(demo) # \r\n"]);clock=Clock()
        s=ShellSession(Transport(c),clock.now,clock.sleep);s.open()
        c.next_response=[b"show version\r\nversion fixture\r\n(demo) # \r\n"]
        self.assertEqual(s.run("show version"),"version fixture")
    def test_timeout_closes(self):
        c=Channel([b"(demo) # "]);clock=Clock()
        s=ShellSession(Transport(c),clock.now,clock.sleep);s.open()
        with self.assertRaises(ShellError):s.run("show version",timeout=.1,idle_timeout=.1)
        self.assertTrue(c.closed)
    def test_unapproved_cli(self):
        c=Channel([b"(demo) # "]);clock=Clock()
        s=ShellSession(Transport(c),clock.now,clock.sleep);s.open()
        with self.assertRaises(ValueError):s.run("reload")
        with self.assertRaises(ValueError):s.run("no paging")
        self.assertEqual(c.sent,["no paging\n"])

    def test_paging_setup_must_finish_before_any_show(self):
        for response in (b"", b"no paging\r\nother#", b"no paging\r\nPassword:"):
            with self.subTest(response=response):
                c = Channel([b"fixture*#"], paging_response=response)
                clock = Clock()
                s = ShellSession(Transport(c), clock.now, clock.sleep)
                with self.assertRaises(ShellError):
                    s.open()
                self.assertTrue(c.closed)
                self.assertIsNone(s.channel)
                with self.assertRaises(ShellError):
                    s.run("show cpuload")
                self.assertEqual(c.sent, ["no paging\n"])

    def test_no_paging_rejection_and_user_mode_allow_paginated_collection(self):
        for opening, setup, expected_setup in (
            (b"wlc*#", b"no paging\r\n% Permission denied\r\nwlc*#", ["no paging\n"]),
            (b"wlc#", b"no paging\r\n% Invalid command\r\nwlc#", ["no paging\n"]),
            (b"wlc#", "권한 없음\r\nwlc#".encode("cp949"), ["no paging\n"]),
            (b"wlc>", None, []),
        ):
            with self.subTest(opening=opening, setup=setup):
                channel = Channel([opening], paging_response=setup)
                clock = Clock()
                session = ShellSession(Transport(channel), clock.now, clock.sleep)
                self.addCleanup(session.close)
                session.open()
                self.assertEqual(channel.sent, expected_setup)
                send = channel.sendall

                def reply(input_text):
                    send(input_text)
                    if input_text == "show ap radio-summary\n":
                        channel.chunks = [b"show ap radio-summary\r\nrow one\r\n  \x1b[7m-- Mo",
                                          b"re --\x1b[0m"]
                    elif input_text == " ":
                        if channel.sent.count(" ") == 1:
                            channel.chunks = [b"\x08"*10 + b" "*10, b"\x08"*10 + b"  row two\r\n--More--"]
                        else:
                            channel.chunks = [b"\r\x1b[2K  row three\r\n" + opening]
                channel.sendall = reply
                self.assertEqual(session.run("show ap radio-summary"), "row one\n    row two \n  row three")
                self.assertEqual(channel.sent, [*expected_setup, "show ap radio-summary\n", " ", " "])

    def test_inline_pager_text_in_table_row_is_observation_data(self):
        clock = Clock()
        channel = Channel([b"wlc>"])
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        channel.next_response = [b"show ap radio-summary\r\nAP name: Floor -- More --"]
        def finish(delay):
            clock.sleep(delay)
            session.sleep = clock.sleep
            channel.chunks.append(b"\r\nwlc>")
        session.sleep = finish
        self.assertEqual(session.run("show ap radio-summary"), "AP name: Floor -- More --")
        self.assertEqual(channel.sent, ["show ap radio-summary\n"])

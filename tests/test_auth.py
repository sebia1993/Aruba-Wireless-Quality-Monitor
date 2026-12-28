import tempfile,unittest,threading
from pathlib import Path
from tools.fixtures.https.auth import Auth,AuthDenied,AuthBusy,ArubaVerifier,COLLECTION_PROOF_SECONDS

class AuthTests(unittest.TestCase):
    def test_page_binding_checks_distinct_logins_before_updating_idle_age(self):
        now = [0]
        auth = Auth({"op": "operator"}, lambda *_: True, clock=lambda: now[0], idle=20)
        first = auth.login("op", "fixture")
        second = auth.login("op", "fixture")
        initial = auth.session(first)
        current = auth.session(second)
        self.assertNotEqual(initial.view_id, current.view_id)
        self.assertNotEqual(current.csrf, current.view_id)
        now[0] = 19
        with self.assertRaises(AuthDenied):
            auth.session(second, view_id=initial.view_id)
        self.assertEqual(auth.session(second, view_id=current.view_id, touch=False).touched, 0)
        now[0] = 20
        with self.assertRaises(AuthDenied):
            auth.session(second, view_id=current.view_id)

    def test_collection_proof_is_single_use_and_bound_to_session_and_operation(self):
        now=[0];scope=("w1","pause",3)
        auth=Auth({"admin":"admin","op":"operator"},lambda u,p:p=="accepted",clock=lambda:now[0],user_limit=10)
        first=auth.login("admin","accepted");second=auth.login("admin","accepted")
        csrf=auth.session(first).csrf
        proof=auth.reauthenticate_collection(first,csrf,scope,"accepted")
        self.assertNotIn(proof,repr(auth.sessions))
        for token,key,action,grant in (
                (second,auth.session(second).csrf,scope,proof),(first,csrf,("all","pause",3),proof),
                (first,csrf,("w1","resume",3),proof),(first,csrf,("w1","pause",4),proof),
                (first,"invalid",scope,proof),(first,csrf,scope,None)):
            with self.subTest(action=action),self.assertRaises(AuthDenied):
                with auth.authorize_collection(token,key,action,grant):self.fail("invalid grant")
        with auth.authorize_collection(first,csrf,scope,proof) as user:self.assertEqual(user,"admin")
        with self.assertRaises(AuthDenied),auth.authorize_collection(first,csrf,scope,proof):pass
        proof=auth.reauthenticate_collection(first,csrf,scope,"accepted")
        now[0]+=COLLECTION_PROOF_SECONDS
        with self.assertRaises(AuthDenied),auth.authorize_collection(first,csrf,scope,proof):pass
        op=auth.login("op","accepted")
        with self.assertRaises(AuthDenied):auth.reauthenticate_collection(op,auth.session(op).csrf,scope,"accepted")
        proof=auth.reauthenticate_collection(first,csrf,scope,"accepted")
        auth.set_roles({"admin":"operator","op":"operator"})
        with self.assertRaises(AuthDenied),auth.authorize_collection(first,csrf,scope,proof):pass

    def test_collection_verification_uses_login_limits_and_drops_revoked_sessions(self):
        scope=("all","resume",0);now=[0];calls=[]
        def verify(user,password):
            calls.append(user)
            return password=="accepted"
        auth=Auth({"admin":"admin"},verify,clock=lambda:now[0],user_limit=2,global_limit=2,window=300)
        token=auth.login("admin","accepted");csrf=auth.session(token).csrf
        with self.assertRaises(AuthDenied):auth.reauthenticate_collection(token,csrf,scope,"declined")
        with self.assertRaises(AuthBusy):auth.reauthenticate_collection(token,csrf,scope,"accepted")
        with self.assertRaises(AuthBusy):auth.login("admin","accepted")
        self.assertEqual(calls,["admin","admin"])
        now[0]=300
        entered=threading.Event();release=threading.Event();result=[]
        def delayed(user,password):
            entered.set()
            return release.wait(3)
        auth.verifier=delayed
        def request():
            try:result.append(auth.reauthenticate_collection(token,csrf,scope,"accepted"))
            except AuthDenied:result.append("denied")
        thread=threading.Thread(target=request);thread.start()
        try:
            self.assertTrue(entered.wait(2))
            auth.set_roles({"admin":"operator"})
        finally:
            release.set();thread.join(3)
        self.assertEqual(result,["denied"])
        self.assertFalse(auth.sessions)
        self.assertNotIn("accepted",repr(auth.audit))

    def test_old_or_logged_out_session_cannot_spend_proof(self):
        clock=[0];scope=("w1","resume",5)
        auth=Auth({"admin":"admin"},lambda u,p:p=="accepted",clock=lambda:clock[0],idle=20,absolute=30,user_limit=10)
        token=auth.login("admin","accepted");csrf=auth.session(token).csrf
        with self.assertRaises(AuthDenied),auth.authorize_collection(token,csrf,scope,None):pass
        clock[0]=19
        auth.session(token)
        first=auth.reauthenticate_collection(token,csrf,scope,"accepted")
        with self.assertRaises(AuthDenied):auth.reauthenticate_collection(token,csrf,scope,"incorrect")
        with self.assertRaises(AuthDenied),auth.authorize_collection(token,csrf,scope,first):pass
        proof=auth.reauthenticate_collection(token,csrf,scope,"accepted")
        clock[0]=30
        with self.assertRaises(AuthDenied),auth.authorize_collection(token,csrf,scope,proof):pass
        token=auth.login("admin","accepted");csrf=auth.session(token).csrf
        proof=auth.reauthenticate_collection(token,csrf,scope,"accepted")
        auth.logout(token,csrf)
        with self.assertRaises(AuthDenied),auth.authorize_collection(token,csrf,scope,proof):pass

    def test_roles_sessions_expiry(self):
        t=[0];calls=[]
        def verify(u,p):calls.append(u);return p=="fixture-only"
        auth=Auth({"op":"operator","admin":"admin"},verify,clock=lambda:t[0],idle=30,absolute=100)
        with self.assertRaises(AuthDenied):auth.login("unknown","fixture-only")
        self.assertEqual(calls,[])
        token=auth.login("op","fixture-only")
        s=auth.session(token);self.assertEqual(s.role,"operator")
        self.assertNotIn(token,auth.sessions)
        with self.assertRaises(AuthDenied):auth.session(token,"admin")
        with self.assertRaises(AuthDenied):auth.logout(token,"wrong")
        auth.logout(token,s.csrf)
        with self.assertRaises(AuthDenied):auth.session(token)
        token=auth.login("admin","fixture-only")
        t[0]=31
        with self.assertRaises(AuthDenied):auth.session(token)
        t[0]=61;token=auth.login("op","fixture-only")
        auth.set_roles({"op":"admin"})
        with self.assertRaises(AuthDenied):auth.session(token)
    def test_throttle_and_verifier_failure(self):
        t=[0];calls=[]
        def verify(u,p):calls.append(u);raise RuntimeError("do not leak")
        a=Auth({"op":"operator"},verify,clock=lambda:t[0],user_limit=2,global_limit=5)
        for _ in range(2):
            with self.assertRaises(AuthDenied):a.login("op","not-persisted")
        with self.assertRaises(AuthBusy):a.login("op","not-persisted")
        self.assertEqual(len(calls),2)
        self.assertNotIn("not-persisted",repr(a.audit))
        t[0]=61
        with self.assertRaises(AuthDenied):a.login("op","wrong")
        self.assertEqual(len(calls),3)
    def test_pinned_adapter(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/"known_hosts";p.touch()
            calls=[]
            class Transport:
                def is_authenticated(self):return True
            class SSH:
                def __init__(self,host,path):calls.append(("target",host));self.client=self
                def connect(self,u,p):calls.append(("connect",u))
                def get_transport(self):return Transport()
                def close(self):calls.append(("close",))
            v=ArubaVerifier("192.0.2.10",p,SSH)
            self.assertTrue(v("op","fixture"))
            self.assertEqual(calls,[("target","192.0.2.10"),("connect","op"),("close",)])

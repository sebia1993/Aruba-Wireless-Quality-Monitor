"""Existing Aruba identity authorization, session lifecycle and bounded login.

No web passwords are persisted. A configured, pinned controller is used solely
to verify the supplied credentials, not to open a CLI. Local role mapping is
authorization, not a separate account database. No fallback after a login
attempt; production central AAA integration remains a separate approval.
"""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from threading import RLock,Lock
import hashlib,hmac,ipaddress,re,secrets,time
from pathlib import Path
from awqm.collector import PinnedSSH

ROLES={"operator","admin"}
ID=re.compile(r"[A-Za-z0-9_.@\\-]{1,128}",re.ASCII)
class AuthDenied(Exception):pass
class AuthBusy(Exception):pass
class ReauthenticationDenied(AuthDenied):pass

COLLECTION_PROOF_SECONDS = 60

def validate_roles(mapping):
    if not isinstance(mapping,dict) or not 1<=len(mapping)<=1000:
        raise ValueError("approved role mapping required")
    if any(not isinstance(k,str) or not ID.fullmatch(k) or v not in ROLES for k,v in mapping.items()):
        raise ValueError("invalid identity or role")
    if len({k.casefold() for k in mapping})!=len(mapping):
        raise ValueError("ambiguous identities")
    return dict(mapping)

class ArubaVerifier:
    def __init__(self,host,known_hosts,transport_factory=PinnedSSH):
        self.host=str(ipaddress.ip_address(host))
        self.known_hosts=Path(known_hosts)
        if not self.known_hosts.is_file():raise ValueError("trusted known_hosts required")
        self.factory=transport_factory
    def __call__(self,username,password):
        # Only the configured address may receive credentials.
        ssh=self.factory(self.host,str(self.known_hosts.resolve()))
        try:
            ssh.connect(username,password)
            transport=ssh.client.get_transport()
            return bool(transport and transport.is_authenticated())
        finally:ssh.close()

@dataclass(frozen=True)
class CollectionProof:
    digest:str
    scope:tuple[str,str,int]
    expires:float

@dataclass
class Session:
    username:str
    role:str
    created:float
    touched:float
    csrf:str
    collection_proof:CollectionProof | None = None

    @property
    def view_id(self):
        # Correlation only. A view ID cannot replace the cookie or CSRF check.
        return hashlib.sha256(("awqm-view:" + self.csrf).encode("ascii")).hexdigest()

class Auth:
    def __init__(self,roles,verifier,clock=time.monotonic,idle=1800,absolute=28800,
                 global_limit=10,user_limit=3,window=60,max_sessions=100,audit_sink=None):
        self.roles=validate_roles(roles);self.verifier=verifier;self.clock=clock
        self.idle=idle;self.absolute=absolute;self.global_limit=global_limit;self.user_limit=user_limit
        self.window=window;self.max_sessions=max_sessions
        self.lock=RLock();self.verify_lock=Lock()
        self.global_attempts=deque();self.user_attempts={}
        self.sessions={};self.audit=deque(maxlen=1000);self.audit_sink=audit_sink
    def _key(self,token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()
    def _event(self,user,event):
        # No password, token, CLI output or exception text.
        entry={"username":user if user in self.roles else None,
               "event":event,"at":int(time.time())}
        if self.audit_sink:self.audit_sink(entry)
        self.audit.append(entry)
    def _prune(self,now):
        for k,s in list(self.sessions.items()):
            if now-s.created>=self.absolute or now-s.touched>=self.idle or self.roles.get(s.username)!=s.role:
                del self.sessions[k]
            elif s.collection_proof and now>=s.collection_proof.expires:
                s.collection_proof=None
        while self.global_attempts and now-self.global_attempts[0]>=self.window:self.global_attempts.popleft()
        for k,q in list(self.user_attempts.items()):
            while q and now-q[0]>=self.window:q.popleft()
            if not q:del self.user_attempts[k]
    def _count_attempt(self,user,now):
        if len(self.global_attempts)>=self.global_limit:raise AuthBusy("login temporarily limited")
        self.global_attempts.append(now)
        q=self.user_attempts.setdefault(user.casefold(),deque())
        if len(q)>=self.user_limit:raise AuthBusy("login temporarily limited")
        q.append(now)
    def _verify(self,user,password):
        if not self.verify_lock.acquire(blocking=False):raise AuthBusy("authentication busy")
        try:
            try:return self.verifier(user,password) is True
            except AuthBusy:raise
            except Exception:return False
        finally:self.verify_lock.release()
    def login(self,user,password):
        if not isinstance(user,str) or not ID.fullmatch(user) or not isinstance(password,str) or not 1<=len(password)<=1024:
            raise AuthDenied("authentication failed")
        with self.lock:
            now=self.clock();self._prune(now)
            self._count_attempt(user,now)
            role=self.roles.get(user)
            if role is None:
                self._event(user,"denied");raise AuthDenied("authentication failed")
            if len(self.sessions)>=self.max_sessions:raise AuthBusy("session capacity reached")
        ok=self._verify(user,password)
        with self.lock:
            now=self.clock();self._prune(now)
            if not ok or self.roles.get(user)!=role:
                self._event(user,"denied");raise AuthDenied("authentication failed")
            if len(self.sessions)>=self.max_sessions:raise AuthBusy("session capacity reached")
            token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
            self._event(user,"login")
            self.sessions[self._key(token)]=Session(user,role,now,now,csrf)
            return token
    def session(self,token,role=None,touch=True,*,view_id=None):
        if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",token):raise AuthDenied("session required")
        with self.lock:
            now=self.clock();self._prune(now)
            s=self.sessions.get(self._key(token))
            if not s or role is not None and s.role!=role:raise AuthDenied("access denied")
            if view_id is not None and view_id != s.view_id:
                raise AuthDenied("session changed")
            if touch:s.touched=now
            return Session(s.username,s.role,s.created,s.touched,s.csrf)
    def logout(self,token,csrf):
        with self.lock:
            s=self.session(token,touch=False)
            if not isinstance(csrf,str) or not hmac.compare_digest(s.csrf,csrf):raise AuthDenied("invalid csrf")
            self.sessions.pop(self._key(token),None);self._event(s.username,"logout")
    def _collection_session(self,token,csrf):
        s=self.session(token,"admin",touch=False)
        if not isinstance(csrf,str) or not csrf.isascii() or not hmac.compare_digest(s.csrf,csrf):
            raise AuthDenied("invalid csrf")
        return self.sessions[self._key(token)]
    def reauthenticate_collection(self,token,csrf,scope,password):
        with self.lock:
            s=self._collection_session(token,csrf)
            s.collection_proof=None
            if not isinstance(password,str) or not 1<=len(password)<=1024:
                raise ReauthenticationDenied("reauthentication denied")
            self._count_attempt(s.username,self.clock())
        ok=self._verify(s.username,password)
        with self.lock:
            s=self._collection_session(token,csrf)
            if not ok:
                self._event(s.username,"reauth_denied")
                raise ReauthenticationDenied("reauthentication denied")
            proof=secrets.token_urlsafe(32)
            self._event(s.username,"collection_reauth")
            s.collection_proof=CollectionProof(self._key(proof),scope,self.clock()+COLLECTION_PROOF_SECONDS)
            return proof
    @contextmanager
    def authorize_collection(self,token,csrf,scope,proof):
        # Serialize consumption and the revisioned local write with logout/role revocation.
        with self.lock:
            s=self._collection_session(token,csrf)
            grant=s.collection_proof
            if (not grant or not isinstance(proof,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",proof)
                    or not hmac.compare_digest(grant.digest,self._key(proof)) or grant.scope!=scope
                    or self.clock()>=grant.expires):
                raise ReauthenticationDenied("fresh reauthentication required")
            s.collection_proof=None
            yield s.username
    def set_roles(self,mapping):
        with self.lock:
            self.roles=validate_roles(mapping)
            self._prune(self.clock())
    def role_counts(self):
        with self.lock:
            return {role: sum(current == role for current in self.roles.values()) for role in ("admin","operator")}

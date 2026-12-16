"""Per-desktop operator AP focus episodes and notes, independent of RF incident policy."""

import hmac
import json
import re
import sqlite3
from contextlib import closing, contextmanager

from . import ap_alias_backup as alias_backup

BANDS = frozenset(("5GHz", "2.4GHz"))
IMPACT = frozenset(("unknown", "affected", "resolved"))
MAX_ACTIVE = 32  # storage bound; the approved provider's smaller operational cap wins
_MAX_NOTES = 500
_FINGERPRINT = re.compile(r"[0-9a-f]{64}", re.ASCII)


class FocusConflict(ValueError):
    """The operator's view no longer names the same active episode."""


def _text(value, size, *, empty=False):
    if (type(value) is not str or len(value.strip()) > size or
            not (empty or value.strip()) or any(ord(ch)<32 and ch not in "\n\t" for ch in value)):
        raise ValueError("invalid focus history text")
    return value.strip()


class APFocusHistory:
    def __init__(self, path, clock):
        self.path,self._clock = path,clock
        with self._db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS episode(
                id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, label TEXT NOT NULL, location TEXT NOT NULL,
                band TEXT NOT NULL, controller TEXT NOT NULL DEFAULT '', started INTEGER NOT NULL, ended INTEGER,
                provider_generation INTEGER, provider_epoch TEXT, final_down REAL, final_up REAL, final_at INTEGER,
                CHECK(ended IS NULL OR ended>=started))""")
            cols = {r[1] for r in db.execute("PRAGMA table_info(episode)").fetchall()}
            if "controller" not in cols:
                db.execute("ALTER TABLE episode ADD COLUMN controller TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_ap ON episode(fingerprint) WHERE ended IS NULL")
            db.execute("""CREATE TABLE IF NOT EXISTS note(
                id INTEGER PRIMARY KEY, episode_id INTEGER NOT NULL REFERENCES episode(id) ON DELETE CASCADE,
                text TEXT NOT NULL, impact TEXT NOT NULL, created INTEGER NOT NULL, edited INTEGER)""")
            db.execute("CREATE INDEX IF NOT EXISTS notes_by_episode ON note(episode_id,id DESC)")
            db.execute("""CREATE TABLE IF NOT EXISTS ap_location(
                fingerprint TEXT PRIMARY KEY, location TEXT NOT NULL)""")

    @contextmanager
    def _db(self, *, write=False):
        with closing(sqlite3.connect(self.path,timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _item(row):
        return {key:row[key] for key in ("id","label","location","band","controller","started","ended","impact",
                                         "final_down","final_up","final_at")}

    @staticmethod
    def _query():
        return """SELECT e.*,COALESCE((SELECT n.impact FROM note n WHERE n.episode_id=e.id ORDER BY n.id DESC LIMIT 1),
                            'unknown') AS impact FROM episode e"""

    def track(self, fingerprint, label, location, band, *, controller="", generation=None, epoch=None):
        if type(fingerprint) is not str or not _FINGERPRINT.fullmatch(fingerprint) or band not in BANDS:
            raise ValueError("invalid focus target")
        if (generation is None) != (epoch is None) or (generation is not None and (
            type(generation) is not int or generation<1 or type(epoch) is not str or not 1<=len(epoch)<=80
        )):
            raise ValueError("invalid focus provider receipt")
        label,location=_text(label,160),_text(location,160,empty=True)
        controller=_text(controller,160,empty=True)
        with self._db(write=True) as db:
            old=db.execute(self._query()+" WHERE fingerprint=? AND ended IS NULL",(fingerprint,)).fetchone()
            if old is not None:
                return self._item(old)
            if db.execute("SELECT COUNT(*) FROM episode WHERE ended IS NULL").fetchone()[0]>=MAX_ACTIVE:
                raise FocusConflict("focus_capacity")
            eid=db.execute("""INSERT INTO episode(fingerprint,label,location,band,controller,started,provider_generation,provider_epoch)
                          VALUES(?,?,?,?,?,?,?,?)""",
                           (fingerprint,label,location,band,controller,int(self._clock()),generation,epoch)).lastrowid
            return self._item(db.execute(self._query()+" WHERE id=?",(eid,)).fetchone())

    def locations(self):
        with self._db() as db:
            return dict(db.execute("SELECT fingerprint,location FROM ap_location"))

    def locations_for(self, fingerprints):
        """Resolve registered labels for this visible page only."""
        ids = tuple(dict.fromkeys(fingerprints))
        if len(ids) > 200 or any(type(key) is not str or not _FINGERPRINT.fullmatch(key) for key in ids):
            raise ValueError("invalid AP location scope")
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._db() as db:
            return dict(db.execute("SELECT fingerprint,location FROM ap_location WHERE fingerprint IN ("+
                                   placeholders+")", ids))

    def export_location_backup(self, bindings):
        """Map current Desktop physical identity to backup-only references."""
        current = bindings()
        projected, unavailable = {}, 0
        with self._db() as db:
            stored = dict(db.execute("SELECT fingerprint,location FROM ap_location"))
        for reference, fingerprint in current.items():
            if fingerprint not in stored:
                continue
            try:
                value = alias_backup.alias_label(stored[fingerprint])
            except ValueError:
                unavailable += 1
            else:
                projected[reference] = value
        return alias_backup.encode_alias_backup(projected), unavailable

    @staticmethod
    def _location_backup_plan(db, bindings, signer, incoming, mode):
        current = bindings()
        before, changes, unavailable = {}, {}, 0
        for reference, label in incoming.items():
            fingerprint = current.get(reference)
            if type(fingerprint) is not str or not _FINGERPRINT.fullmatch(fingerprint):
                unavailable += 1
                continue
            row = db.execute("SELECT location FROM ap_location WHERE fingerprint=?", (fingerprint,)).fetchone()
            old = row[0] if row else None
            before[reference] = [fingerprint, old]
            if old is not None:
                try:
                    alias_backup.alias_label(old)
                except ValueError:
                    unavailable += 1
                    continue  # Don't overwrite older free-form location data.
            if old != label and (old is None or mode == "replace"):
                changes[reference] = (fingerprint, label, old is None)
        proof = json.dumps(["desktop-ap-alias-v1",mode,incoming,before], sort_keys=True,
                           ensure_ascii=True,separators=(",", ":")).encode("ascii")
        return {"changes":len(changes),"unavailable":unavailable,"revision":signer(proof)}, changes

    def preview_location_backup(self, bindings, signer, raw, mode):
        if mode not in ("merge", "replace"):
            raise ValueError("invalid AP alias backup mode")
        incoming = alias_backup.decode_alias_backup(raw)
        with self._db() as db:
            db.execute("BEGIN")
            plan, _ = self._location_backup_plan(db, bindings, signer, incoming, mode)
            return plan

    def restore_location_backup(self, bindings, signer, raw, mode, revision):
        if mode not in ("merge","replace") or type(revision) is not str or not _FINGERPRINT.fullmatch(revision):
            raise ValueError("invalid AP alias backup confirmation")
        incoming = alias_backup.decode_alias_backup(raw)
        with self._db(write=True) as db:
            plan, changes = self._location_backup_plan(db, bindings, signer, incoming, mode)
            if not hmac.compare_digest(plan["revision"], revision):
                raise FocusConflict("stale_ap_alias_backup")
            added = sum(is_new for _, _, is_new in changes.values())
            if added and db.execute("SELECT COUNT(*) FROM ap_location").fetchone()[0] + added > 10000:
                raise FocusConflict("location_capacity")
            for fingerprint,label,_ in changes.values():
                db.execute("""INSERT INTO ap_location VALUES(?,?)
                    ON CONFLICT(fingerprint) DO UPDATE SET location=excluded.location""",(fingerprint,label))
                db.execute("UPDATE episode SET location=? WHERE fingerprint=? AND ended IS NULL",(label,fingerprint))
            return {"changed":len(changes),"unavailable":plan["unavailable"]}

    def set_location(self,fingerprint,location):
        if type(fingerprint) is not str or not _FINGERPRINT.fullmatch(fingerprint):
            raise ValueError("invalid AP scope")
        location=_text(location,120,empty=True)
        with self._db(write=True) as db:
            if location:
                if not db.execute("SELECT 1 FROM ap_location WHERE fingerprint=?",(fingerprint,)).fetchone() and (
                    db.execute("SELECT COUNT(*) FROM ap_location").fetchone()[0]>=10000
                ):
                    raise FocusConflict("location_capacity")
                db.execute("INSERT OR REPLACE INTO ap_location(fingerprint,location) VALUES(?,?)",(fingerprint,location))
            else:
                db.execute("DELETE FROM ap_location WHERE fingerprint=?",(fingerprint,))
            db.execute("UPDATE episode SET location=? WHERE fingerprint=? AND ended IS NULL",(location,fingerprint))
        return location

    def incident_flags(self, *, by_controller=False):
        """Return internal keys. A prior WLC's notes must not follow a moved AP."""
        def key(row):
            return (row[0], row[1]) if by_controller else row[0]
        with self._db() as db:
            active = {key(r) for r in db.execute("SELECT fingerprint,controller FROM episode WHERE ended IS NULL")}
            noted = {key(r) for r in db.execute(
                "SELECT DISTINCT fingerprint,controller FROM episode JOIN note ON note.episode_id=episode.id")}
        return active, noted

    def active_index(self):
        with self._db() as db:
            return {fingerprint:eid for fingerprint,eid in db.execute(
                "SELECT fingerprint,id FROM episode WHERE ended IS NULL")}

    def current(self,fingerprint):
        with self._db() as db:
            row=db.execute(self._query()+" WHERE fingerprint=? AND ended IS NULL",(fingerprint,)).fetchone()
            return dict(row) if row else None

    def detail(self,eid):
        with self._db() as db:
            row=db.execute(self._query()+" WHERE id=?",(eid,)).fetchone()
            if row is None:
                return None
            return {**self._item(row),"notes":[
                dict(n) for n in db.execute(
                    "SELECT id,text,impact,created,edited FROM note WHERE episode_id=? ORDER BY id LIMIT ?",(eid,_MAX_NOTES))
            ]}

    def finish(self,eid, *, final=None):
        from math import isfinite
        with self._db(write=True) as db:
            row=db.execute(self._query()+" WHERE id=?",(eid,)).fetchone()
            if row is None or row["ended"] is not None:
                raise FocusConflict("focus_generation_changed")
            end=max(int(self._clock()),row["started"])
            down=up=at=None
            if isinstance(final,dict):
                d,u,t=final.get("down"),final.get("up"),final.get("at")
                if (type(t) is int and row["started"]<=t<=end and
                        all(type(x) in (int,float) and isfinite(x) and x>=0 for x in (d,u))):
                    down,up,at=d,u,t
            db.execute("UPDATE episode SET ended=?,final_down=?,final_up=?,final_at=? WHERE id=?",(end,down,up,at,eid))
            return self._item(db.execute(self._query()+" WHERE id=?",(eid,)).fetchone())

    def note(self,eid,text,impact=None, *, note_id=None):
        text=_text(text,2000)
        if impact is not None and impact not in IMPACT:
            raise ValueError("invalid service impact")
        with self._db(write=True) as db:
            now=int(self._clock())
            row=db.execute(self._query()+" WHERE id=?",(eid,)).fetchone()
            if row is None:
                raise FocusConflict("focus_missing")
            if note_id is None:
                if db.execute("SELECT COUNT(*) FROM note WHERE episode_id=?",(eid,)).fetchone()[0]>=_MAX_NOTES:
                    raise FocusConflict("note_capacity")
                db.execute("INSERT INTO note(episode_id,text,impact,created) VALUES(?,?,?,?)",
                           (eid,text,impact or row["impact"],now))
            else:
                old=db.execute("SELECT impact FROM note WHERE episode_id=? AND id=?",(eid,note_id)).fetchone()
                if old is None:
                    raise FocusConflict("note_missing")
                db.execute("UPDATE note SET text=?,impact=?,edited=? WHERE episode_id=? AND id=?",
                           (text,impact or old["impact"],now,eid,note_id))
        return self.detail(eid)

    def list(self, *, ended=False, query="", impact=None, controller="", page=1,
             notes=False, start=0, end=2**62, windows=None):
        if not 0 <= start < end <= 2**62 or type(notes) is not bool:
            raise ValueError("invalid focus range")
        query=_text(query,128,empty=True).casefold()
        controller=_text(controller,160,empty=True)
        if type(page) is not int or not 1<=page<=10000 or (impact is not None and impact not in IMPACT):
            raise ValueError("invalid focus filters")
        with self._db() as db:
            db.create_function("casefold",1,str.casefold,deterministic=True)
            rows=db.execute("SELECT * FROM ("+self._query()+""") e
              WHERE (e.ended IS NOT NULL)=? AND (? IS NULL OR e.impact=?) AND (?='' OR e.controller=?)
              AND COALESCE(e.ended,e.started)>=? AND COALESCE(e.ended,e.started)<?
              AND (? OR EXISTS(SELECT 1 FROM json_each(?) w
                  WHERE e.controller=json_extract(w.value,'$[0]')
                    AND e.started>=json_extract(w.value,'$[1]') AND e.started<json_extract(w.value,'$[2]')))
              AND (?=0 OR EXISTS(SELECT 1 FROM note n WHERE n.episode_id=e.id))
              AND (?='' OR instr(casefold(e.label),?)>0 OR instr(casefold(e.location),?)>0
               OR EXISTS(SELECT 1 FROM note n WHERE n.episode_id=e.id AND instr(casefold(n.text),?)>0))
              ORDER BY COALESCE(e.ended,e.started) DESC,e.id DESC LIMIT 51 OFFSET ?""",
                            (int(ended),impact,impact,controller,controller,start,end,windows is None,
                             json.dumps(windows or ()),int(notes),query,query,query,query,(page-1)*50)).fetchall()
            return {"rows":[self._item(row) for row in rows[:50]],"page":page,"has_next":len(rows)>50}

"""T05: exercise the real pre-UI3 Profiles code against an isolated profile in both directions.

Run from a checkout containing BASE_SHA (e.g. actions/checkout with fetch-depth: 0).
No installation, network, SSH, operational profile or service is involved.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile

BASE_SHA = "122e139b95295c9047fef61fd1e43f730c389598"
ROOT = Path(__file__).resolve().parents[1]
HOSTS = [f"192.0.2.{n}" for n in range(1, 5)]
REPLACEMENT = "192.0.2.40"
PIN = "SHA256:" + "A" * 43
REMEMBER = sys.platform == "win32"


def check_profile(profiles, hosts, password):
    assert [(p.id, p.host) for p in profiles.list()] == [(f"WLC-{i}", h) for i, h in enumerate(hosts, 1)]
    assert profiles.shared_credentials() == ("fixture", password if REMEMBER else "", REMEMBER)
    assert profiles.hostnames()["WLC-1"] == ("fixture-01", 1000)
    with profiles._database() as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT host,port,fingerprint FROM ssh_host_keys ORDER BY host").fetchall() == [
            (host, 22, PIN) for host in HOSTS
        ]


def legacy(phase):
    # -I ignores PYTHONPATH and the invoking checkout. Import only this pinned archive.
    archive = Path.cwd().resolve()
    sys.path.insert(0, str(archive))
    from awqm import device_profiles
    assert Path(device_profiles.__file__).resolve() == archive / "awqm" / "device_profiles.py"
    assert not hasattr(device_profiles.Profiles, "display_groups")
    profiles = device_profiles.Profiles(archive.parent / "profile")
    if phase == "seed":
        profiles.configure_shared("fixture", "fixture-seed", REMEMBER, HOSTS)
        with profiles._database() as db:
            db.executemany("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           [(host, PIN) for host in HOSTS])
        assert profiles.record_hostname(profiles.list()[0], PIN, "fixture-01", 1000)
        profiles.set_poll_interval(90)
    else:
        check_profile(profiles, HOSTS, "fixture-upgraded")
        assert profiles.poll_interval() == 120
        # Keep one HA pair unchanged. Reuse the fourth slot for a different endpoint.
        profiles.configure_shared("fixture", "fixture-rollback", REMEMBER, HOSTS[:3] + [REPLACEMENT])
        profiles.set_poll_interval(180)
        profiles.set_alerts_enabled(True)


def pair(number):
    return {"id": f"pair-{number}", "type": "ha", "name": f"Pair {number}", "members": [
        {"controller": f"WLC-{number * 2 - 1}", "role": "Active"},
        {"controller": f"WLC-{number * 2}", "role": "Standby"},
    ]}


def verify():
    from awqm.device_profiles import Profiles

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        archive, old, profile = root / "base.zip", root / "base", root / "profile"
        subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), BASE_SHA, "awqm"],
                       cwd=ROOT, check=True, timeout=60)
        with ZipFile(archive) as source:
            assert source.comment.decode("ascii") == BASE_SHA
            source.extractall(old)

        def run_old(phase):
            subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), phase],
                           cwd=old, check=True, timeout=60)

        run_old("seed")
        upgraded = Profiles(profile)
        check_profile(upgraded, HOSTS, "fixture-seed")
        assert upgraded.poll_interval() == 90
        assert upgraded.display_groups()["groups"] == []
        upgraded.configure_shared("fixture", "fixture-upgraded", REMEMBER, HOSTS)
        upgraded.set_poll_interval(120)
        upgraded.set_display_groups([pair(1), pair(2)], upgraded.display_groups()["revision"])
        upgraded.set_display_preferences({"theme": "light"})
        assert upgraded.display_groups()["groups"] == [pair(1), pair(2)]

        run_old("rollback")
        reopened = Profiles(profile)
        check_profile(reopened, HOSTS[:3] + [REPLACEMENT], "fixture-rollback")
        assert reopened.poll_interval() == 180 and reopened.alerts_enabled()
        assert reopened.display_preferences() == {"theme": "light"}
        result = reopened.display_groups()
        assert result["groups"] == [pair(1)]
        renamed = dict(pair(1), name="Reopened")
        reopened.set_display_groups([renamed], result["revision"])
        assert Profiles(profile).display_groups()["groups"] == [renamed]
        check_profile(Profiles(profile), HOSTS[:3] + [REPLACEMENT], "fixture-rollback")
    print(json.dumps({"result": "PASS", "legacy_source": BASE_SHA, "dpapi": REMEMBER,
                      "sequence": ["legacy", "current", "legacy", "current"],
                      "profile_integrity": True, "pins_preserved": 4, "unchanged_pairs": 1,
                      "invalidated_pairs": 1, "installed_exe_test": False}))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Profile validation requires assertions enabled")
    if sys.flags.isolated and sys.argv[1:] in (["seed"], ["rollback"]):
        legacy(sys.argv[1])
    elif len(sys.argv) == 1:
        verify()
    else:
        raise SystemExit("Run python -m tools.ui3_profile_rollback")

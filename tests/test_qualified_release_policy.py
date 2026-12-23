from copy import deepcopy
from pathlib import Path
import re
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/qualified-release.yml"
REPOSITORY = "sebia1993/Aruba-Wireless-Quality-Monitor"
SOURCE = "a" * 40
REQUEST_HEAD = "b" * 40
DIGEST = "c" * 64


def load_policy():
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"^          # BEGIN RELEASE POLICY\n(.*?)^          # END RELEASE POLICY$", text, re.M | re.S)
    if match is None:
        raise AssertionError("Executable release policy not found")
    namespace = {"__name__": "qualified_release_policy_test"}
    exec(compile(textwrap.dedent(match.group(1)), str(WORKFLOW), "exec"), namespace)
    return namespace


class QualifiedReleasePolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = load_policy()

    def environment(self, branch="main", event="push", request=None):
        return {
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_REF_NAME": branch,
            "GITHUB_REF": "refs/heads/" + branch,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_SHA": REQUEST_HEAD,
            "RELEASE_REQUEST": request or f"AWQM stable release request: v1.0.16 123456 {SOURCE}",
        }

    def stable(self):
        return self.policy["parse_request"](self.environment())

    def run_evidence(self):
        return {"id": 123456, "head_sha": SOURCE, "head_branch": "release/awqm-1.0.16",
                "repository": {"full_name": REPOSITORY}, "head_repository": {"full_name": REPOSITORY},
                "path": ".github/workflows/windows-build.yml", "event": "push",
                "status": "completed", "conclusion": "success", "run_attempt": 1}

    def jobs_evidence(self):
        names = ["windows", "browser-ui", "dependency-audit", "service-lifecycle", "installed-app", "standard-user-launch"]
        return {"total_count": 6, "jobs": [{"name": name, "head_sha": SOURCE, "run_attempt": 1,
                "status": "completed", "conclusion": "success"} for name in names]}

    def test_only_explicit_main_push_can_request_stable(self):
        request = self.stable()
        self.assertEqual((request["mode"], request["tag"], request["version"], request["run_id"], request["sha"]),
                         ("stable", "v1.0.16", "1.0.16", 123456, SOURCE))
        changes = [{"GITHUB_REPOSITORY": "foreign/repository"}, {"GITHUB_REF_NAME": "feature/awqm-tray-status"},
                   {"GITHUB_REF": "refs/tags/main"}, {"GITHUB_EVENT_NAME": "workflow_dispatch"},
                   {"GITHUB_EVENT_NAME": "pull_request"}, {"GITHUB_SHA": "short"}]
        for changeset in changes:
            with self.subTest(changes=changeset), self.assertRaises(ValueError):
                self.policy["parse_request"](self.environment() | changeset)
        for value in [f"AWQM stable release request: v1.0.16-rc.1 123456 {SOURCE}",
                      f"AWQM stable release request: v1.0.16 0 {SOURCE}",
                      f"AWQM stable release request: v1.0.16 123456 {SOURCE}\nextra",
                      "AWQM stable release request: v1.0.16 123456 shortsha",
                      f"AWQM release request: v1.0.16 123456 {SOURCE}"]:
            with self.subTest(request=value), self.assertRaises(ValueError):
                self.policy["parse_request"](self.environment(request=value))

    def test_preview_dispatch_keeps_branch_and_rc_boundaries(self):
        for branch in ["feature/unified-launcher", "feature/awqm-tray-status", "feature/routine-raw-viewer",
                       "feature/ui-3.0-simplification"]:
            request = self.policy["parse_request"](self.environment(branch, "workflow_dispatch",
                       f"AWQM release request: v1.0.16-rc.2 123456 {SOURCE}"))
            self.assertEqual((request["mode"], request["version"]), ("preview", "1.0.16"))
            evidence = self.run_evidence() | {"head_branch": branch}
            self.policy["validate_run"](request, evidence)
            evidence["head_branch"] = "feature/unified-launcher" if branch != "feature/unified-launcher" else "main"
            with self.assertRaises(ValueError):
                self.policy["validate_run"](request, evidence)
        valid = self.environment("feature/unified-launcher", "push", f"AWQM release request: v1.0.16 123456 {SOURCE}")
        self.assertEqual(self.policy["parse_request"](valid)["mode"], "preview")
        for branch, event, tag in [("feature/awqm-tray-status", "push", "v1.0.16"),
                                   ("feature/routine-raw-viewer", "push", "v1.0.16"),
                                   ("feature/ui-3.0-simplification", "push", "v1.0.29-rc.1"),
                                   ("feature/ui-3.0-simplification-test", "workflow_dispatch", "v1.0.29-rc.1"),
                                   ("release/awqm-1.0.16", "workflow_dispatch", "v1.0.16"),
                                   ("feature/awqm-tray-status", "workflow_dispatch", "v1.0.16-rc.0"),
                                   ("feature/awqm-tray-status", "workflow_dispatch", "v1.0.16-beta.1")]:
            with self.subTest(branch=branch, event=event, tag=tag), self.assertRaises(ValueError):
                self.policy["parse_request"](self.environment(branch, event, f"AWQM release request: {tag} 123456 {SOURCE}"))

    def test_menu_audit_preview_is_exact_branch_rc_only_and_still_requires_full_run(self):
        branch = "fix/menu-audit-v1.0.37"
        tag = "v1.0.37-rc.2"
        env = self.environment(branch, "workflow_dispatch",
                               f"AWQM release request: {tag} 123456 {SOURCE}")
        request = self.policy["parse_request"](env)
        self.assertEqual((request["mode"], request["tag"]), ("preview", tag))
        run = self.run_evidence() | {"head_branch": branch, "event": "workflow_dispatch"}
        self.policy["validate_completed"](request, run, self.jobs_evidence())
        with self.assertRaises(ValueError):
            self.policy["validate_completed"](request, run | {"head_branch": "main"}, self.jobs_evidence())
        with self.assertRaises(ValueError):
            self.policy["validate_completed"](request, run, {"jobs": [], "total_count": 0})
        for changed in (env | {"GITHUB_EVENT_NAME": "push"},
                        env | {"RELEASE_REQUEST": env["RELEASE_REQUEST"].replace(tag, "v1.0.37")},
                        env | {"RELEASE_REQUEST": env["RELEASE_REQUEST"].replace(tag, "v1.0.38-rc.2")}):
            with self.assertRaises(ValueError):
                self.policy["parse_request"](changed)

    def test_refactor_preview_is_exact_branch_rc_only_and_still_requires_full_run(self):
        branch = "refactor/p5-service-rf"
        tag = "v1.0.37-rc.2"
        env = self.environment(branch, "workflow_dispatch",
                               f"AWQM release request: {tag} 123456 {SOURCE}")
        request = self.policy["parse_request"](env)
        self.assertEqual((request["mode"], request["tag"]), ("preview", tag))
        run = self.run_evidence() | {"head_branch": branch, "event": "workflow_dispatch"}
        self.policy["validate_completed"](request, run, self.jobs_evidence())
        with self.assertRaises(ValueError):
            self.policy["validate_completed"](request, run | {"head_branch": "main"}, self.jobs_evidence())
        with self.assertRaises(ValueError):
            self.policy["validate_completed"](request, run, {"jobs": [], "total_count": 0})
        for changed in (env | {"GITHUB_EVENT_NAME": "push"},
                        env | {"GITHUB_REF_NAME": branch + "-other", "GITHUB_REF": "refs/heads/" + branch + "-other"},
                        env | {"RELEASE_REQUEST": env["RELEASE_REQUEST"].replace(tag, "v1.0.37")},
                        env | {"RELEASE_REQUEST": env["RELEASE_REQUEST"].replace(tag, "v1.0.38-rc.2")}):
            with self.assertRaises(ValueError):
                self.policy["parse_request"](changed)

    def test_desktop_start_503_preview_is_exact_branch_rc_only_and_still_requires_full_run(self):
        branch = "fix/desktop-start-503-hardening"
        tag = "v1.0.49-rc.1"
        env = self.environment(branch, "workflow_dispatch",
                               f"AWQM release request: {tag} 123456 {SOURCE}")
        request = self.policy["parse_request"](env)
        self.assertEqual((request["mode"], request["tag"], request["version"]), ("preview", tag, "1.0.49"))
        run = self.run_evidence() | {"head_branch": branch, "event": "workflow_dispatch"}
        self.policy["validate_completed"](request, run, self.jobs_evidence())
        with self.assertRaises(ValueError):
            self.policy["validate_completed"](request, run | {"head_branch": "main"}, self.jobs_evidence())
        with self.assertRaises(ValueError):
            self.policy["validate_completed"](request, run, {"jobs": [], "total_count": 0})
        for changed in (env | {"GITHUB_EVENT_NAME": "push"},
                        env | {"GITHUB_REF_NAME": branch + "-other", "GITHUB_REF": "refs/heads/" + branch + "-other"},
                        env | {"RELEASE_REQUEST": env["RELEASE_REQUEST"].replace(tag, "v1.0.49")},
                        env | {"RELEASE_REQUEST": env["RELEASE_REQUEST"].replace(tag, "v1.0.50-rc.1")}):
            with self.assertRaises(ValueError):
                self.policy["parse_request"](changed)

    def test_run_must_bind_exact_source_repository_workflow_and_branch(self):
        request, run = self.stable(), self.run_evidence()
        self.policy["validate_run"](request, run)
        self.policy["validate_run"](request, run | {"head_branch": "main", "event": "workflow_dispatch"})
        for field, value in [("id", 654321), ("head_sha", "d" * 40), ("head_branch", "feature/routine-raw-viewer"),
                             ("head_branch", "release/awqm-untrusted"), ("repository", {"full_name": "foreign/repo"}),
                             ("head_repository", {"full_name": "foreign/fork"}), ("path", ".github/workflows/quick.yml"),
                             ("event", "pull_request")]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.policy["validate_run"](request, run | {field: value})

    def test_completed_gate_requires_all_six_jobs_in_same_attempt(self):
        request, run, jobs = self.stable(), self.run_evidence(), self.jobs_evidence()
        self.policy["validate_completed"](request, run, jobs)
        for change in [{"status": "in_progress"}, {"conclusion": "failure"}, {"run_attempt": 2}]:
            with self.subTest(run=change), self.assertRaises(ValueError):
                self.policy["validate_completed"](request, run | change, jobs)
        for field, value in [("name", "windows"), ("head_sha", "e" * 40), ("run_attempt", 2),
                             ("status", "queued"), ("conclusion", "skipped")]:
            invalid = deepcopy(jobs)
            invalid["jobs"][-1][field] = value
            with self.subTest(job_field=field), self.assertRaises(ValueError):
                self.policy["validate_completed"](request, run, invalid)
        for invalid in [{"total_count": 6, "jobs": jobs["jobs"][:-1]}, jobs | {"total_count": 7}]:
            with self.assertRaises(ValueError):
                self.policy["validate_completed"](request, run, invalid)

    def test_stable_source_must_be_same_tree_ancestor_and_match_version(self):
        request = self.stable()
        comparison = {"merge_base_commit": {"sha": SOURCE}, "base_commit": {"sha": SOURCE}, "files": []}
        self.policy["validate_lineage"](request, comparison)
        self.policy["validate_version"](request, "1.0.16\n")
        self.policy["validate_main"](request, {"object": {"type": "commit", "sha": REQUEST_HEAD}})
        for invalid in [comparison | {"merge_base_commit": {"sha": "d" * 40}},
                        comparison | {"files": [{"filename": "awqm/desktop_app.py"}]},
                        comparison | {"base_commit": {"sha": "d" * 40}}]:
            with self.assertRaises(ValueError):
                self.policy["validate_lineage"](request, invalid)
        with self.assertRaises(ValueError):
            self.policy["validate_version"](request, "1.0.15")
        with self.assertRaises(ValueError):
            self.policy["validate_main"](request, {"object": {"type": "commit", "sha": "d" * 40}})

    def test_installer_artifact_must_be_unique_current_and_hash_bound(self):
        request = self.stable()
        artifact = {"id": 999, "name": "AWQM-unified-installer", "expired": False,
                    "workflow_run": {"id": 123456, "head_sha": SOURCE}, "digest": "sha256:" + DIGEST}
        self.assertEqual(self.policy["select_artifact"](request, {"artifacts": [artifact]})["id"], 999)
        invalids = [[], [artifact, artifact]]
        for change in [{"expired": True}, {"digest": "sha256:bad"}, {"workflow_run": {"id": 1, "head_sha": SOURCE}},
                       {"workflow_run": {"id": 123456, "head_sha": "d" * 40}}, {"name": "other"}]:
            invalids.append([artifact | change])
        for invalid in invalids:
            with self.subTest(artifacts=invalid), self.assertRaises(ValueError):
                self.policy["select_artifact"](request, {"artifacts": invalid})

    def test_publication_mode_asset_and_latest_must_match_verified_release(self):
        request = self.stable()
        url = f"https://github.com/{REPOSITORY}/releases/download/v1.0.16/AWQM.exe"
        release = {"id": 987, "tag_name": "v1.0.16", "draft": False, "prerelease": False,
                   "target_commitish": SOURCE, "assets": [{"name": "AWQM.exe", "state": "uploaded",
                   "digest": "sha256:" + DIGEST, "browser_download_url": url}]}
        self.assertEqual(self.policy["validate_release"](request, release, DIGEST, False), url)
        self.policy["validate_release"](request, release | {"draft": True}, DIGEST, True)
        draft_asset = release["assets"][0] | {"browser_download_url": f"https://github.com/{REPOSITORY}/releases/download/untagged-draft/AWQM.exe", "digest": None}
        self.policy["validate_release"](request, release | {"draft": True, "assets": [draft_asset]}, DIGEST, True)
        self.policy["validate_latest"](request, release, release)
        for changes in [{"draft": True}, {"prerelease": True}, {"tag_name": "v1.0.15"},
                        {"target_commitish": "d" * 40}, {"assets": []}, {"assets": release["assets"] * 2}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.policy["validate_release"](request, release | changes, DIGEST, False)
        for changes in [{"name": "AWQM.zip"}, {"state": "new"}, {"digest": "sha256:" + "e" * 64},
                        {"browser_download_url": "https://example.invalid/AWQM.exe"}]:
            with self.subTest(asset=changes), self.assertRaises(ValueError):
                self.policy["validate_release"](request, release | {"assets": [release["assets"][0] | changes]}, DIGEST, False)
        with self.assertRaises(ValueError):
            self.policy["validate_latest"](request, release, release | {"id": 876})
        preview = self.policy["parse_request"](self.environment("feature/awqm-tray-status", "workflow_dispatch",
                   f"AWQM release request: v1.0.16 123456 {SOURCE}"))
        self.policy["validate_release"](preview, release | {"prerelease": True}, DIGEST, False)
        with self.assertRaises(ValueError):
            self.policy["validate_release"](preview, release, DIGEST, False)

    def test_standard_user_native_recovery_fixture_dependencies_precede_execution(self):
        full = (ROOT / ".github/workflows/windows-build.yml").read_text(encoding="utf-8")
        section = full.split("  standard-user-launch:\n", 1)[1]
        section = re.split(r"^  [a-z][a-z-]+:\n", section, maxsplit=1, flags=re.M)[0]
        install = section.index("python -m pip install -r requirements.txt pywinpty==3.1.2")
        self.assertLess(install, section.index("-DataUninstallChoice RECOVERY_HISTORY"))
        self.assertLess(install, section.index("-DataUninstallChoice RECOVERY_FULL"))
        self.assertLess(install, section.index("python -m tools.ui2_hosted_trial"))
        self.assertEqual(section.count("python -m pip install -r requirements.txt pywinpty==3.1.2"), 1)

    def test_dispatch_and_publish_flags_keep_stable_separate_from_preview(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("github.ref == 'refs/heads/main' && github.event_name == 'push'", workflow)
        self.assertIn("AWQM stable release request: ", workflow)
        self.assertIn("--draft=false --prerelease=false --latest", workflow)
        self.assertIn("--draft=false --prerelease --latest=false", workflow)
        self.assertIn("curl --fail --silent --show-error --location", workflow)
        self.assertNotRegex(workflow, r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        full = (ROOT / ".github/workflows/windows-build.yml").read_text(encoding="utf-8")
        self.assertIn("- 'release/awqm-1.0.16'", full)
        self.assertIn("contains(github.event.head_commit.message, '[awqm-full]')", full)
        self.assertNotIn("AWQM stable release request:", full)


if __name__ == "__main__":
    unittest.main()

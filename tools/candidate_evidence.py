"""Write the local qualification receipt and build-environment SBOM for one installer."""
import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from .check_dependency_audit import PIN, normalize
from .windows_runtime import verify_report


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def write_evidence(installer, freeze, native, destination):
    checkout = Path(__file__).resolve().parents[1]
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Missing candidate commit")
    version = (checkout / "VERSION.txt").read_text().strip()
    runtime = json.loads(native.read_text(encoding="utf-8-sig"))
    verify_report(runtime)
    components = []
    names = set()
    for line in freeze.read_text(encoding="utf-8-sig").splitlines():
        pin = PIN.fullmatch(line)
        if not pin or normalize(pin[1]) in names:
            raise ValueError("An exact, unique build dependency is required")
        name = normalize(pin[1])
        names.add(name)
        components.append({"type": "library", "name": name, "version": pin[2],
                           "purl": f"pkg:pypi/{name}@{quote(pin[2], safe='')}"})
    if not components:
        raise ValueError("Empty build dependency inventory")
    for key, name in (("python", "CPython"), ("sqlite", "SQLite"),
                      ("openssl", "CPython OpenSSL"), ("cryptography_openssl", "cryptography OpenSSL")):
        components.append({"type": "library", "name": name, "version": runtime[key]})
    installer_hash = digest(installer)
    app = {"type": "application", "name": "AWQM", "version": version,
           "hashes": [{"alg": "SHA-256", "content": installer_hash}],
           "properties": [{"name": "awqm:git:commit", "value": sha}]}
    bom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
           "metadata": {"component": app}, "components": components}
    destination.mkdir(parents=True, exist_ok=False)
    sbom = destination / "build-sbom.cdx.json"
    sbom.write_text(json.dumps(bom, indent=2) + "\n", encoding="utf-8")
    receipt = {"source_sha": sha, "version": version, "installer": installer.name,
               "installer_sha256": installer_hash, "build_dependencies_sha256": digest(freeze),
               "native_runtime_sha256": digest(native), "build_sbom_sha256": digest(sbom)}
    (destination / "candidate.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    source_report = checkout / "docs" / "FOLLOWUP_DEVELOPMENT_REPORT_KO.md"
    report = source_report.read_text(encoding="utf-8") + "\n## 이 빌드의 후보 식별 정보\n\n"
    report += f"- 소스 커밋 `{sha}`\n- 버전 `{version}`\n"
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if run_id.isascii() and run_id.isdecimal():
        report += (f"- [이 소스의 Windows 검증 실행 {run_id}]"
                   f"(https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/{run_id})\n")
    for name, key in ((installer.name, "installer"), (sbom.name, "build_sbom"),
                      (native.name, "native_runtime"), (freeze.name, "build_dependencies")):
        report += f"- {name} SHA-256 `{receipt[key + '_sha256']}`\n"
    # Keep the established candidate-artifact filename used by recovery tools.
    (destination / "REMAINING_DEVELOPMENT_REPORT_KO.md").write_text(report, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installer", "freeze", "native", "destination"):
        parser.add_argument(name, type=Path)
    write_evidence(**vars(parser.parse_args()))

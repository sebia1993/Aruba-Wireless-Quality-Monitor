"""Synthetic end-to-end proof of settings backup secret/control isolation."""
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm import dpapi
from awqm.collection_policy import save_collection_policy
from awqm.rf_quality_policy import RFQualityPolicy, load_rf_quality_policy, save_rf_quality_policy
from tools.browser_device_validation import server
from tools.settings_bundle_service_browser import settings


PASSWORD="AWQM-FIXTURE-SHARED-PASSWORD-CANARY"
BLOB=b"AWQM-FIXTURE-DPAPI-BLOB-CANARY:"
FAKE_INPUT="AWQM-UNSUPPORTED-FIXTURE-INPUT"


def main():
    executable=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as directory, sync_playwright() as pw, patch.object(
            dpapi,"protect",side_effect=lambda data:BLOB+data),patch.object(
            dpapi,"unprotect",side_effect=lambda data:data[len(BLOB):]):
        with server(Path(directory)/"desktop") as (url,key,devices),pw.chromium.launch(executable_path=executable) as browser:
            profile_store=devices.profiles
            profile_store.configure_shared("fixture",PASSWORD,True,["192.0.2.10"])
            root=profile_store.root
            files={"config/known_hosts":b"AWQM-FIXTURE-HOST-KEY-CANARY",
                   "config/field-approval.json":b"AWQM-FIXTURE-FIELD-APPROVAL-CANARY",
                   "control/fixture-ledger.db":b"AWQM-FIXTURE-CONTROL-LEDGER-CANARY",
                   "control/fixture-account":b"AWQM-FIXTURE-CONTROL-ACCOUNT-CANARY",
                   "control/fixture-lock":b"AWQM-FIXTURE-CONTROL-LOCK-CANARY"}
            for relative,content in files.items():
                path=root/relative
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(content)
            def private_profile_fields():
                with closing(sqlite3.connect((root/"devices.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
                    return (db.execute("SELECT username,revision,credential FROM shared_account").fetchall(),
                            db.execute("SELECT id,host,username,fingerprint,known_hosts,revision,credential FROM profiles").fetchall())
            private=private_profile_fields()
            assert private[0][0][2].startswith(BLOB) and len(private[1])==1
            saved_collection=save_collection_policy(root,devices.collection_policy)
            devices.collection_policy=saved_collection
            profile_store.set_poll_interval(saved_collection.business_interval)
            profile_store.set_quiet_collection(saved_collection.differentiated)
            runtime=[(saved_collection,saved_collection.business_interval,saved_collection.differentiated)]
            devices.monitor.collection_runtime_snapshot=lambda:runtime[0]
            devices.monitor.configure_collection_policy=lambda policy:runtime.__setitem__(0,(
                policy,policy.business_interval,policy.differentiated))
            devices.monitor.restore_collection_runtime=lambda snapshot:runtime.__setitem__(0,snapshot)
            source=save_rf_quality_policy(root,RFQualityPolicy(util_watch=53),actor="fixture")
            page=browser.new_page()
            page.set_default_timeout(7000)
            traffic=[]
            responses=[]
            applies=[]
            page.on("request",lambda req:traffic.append(req.post_data_buffer or b""))
            page.on("response",lambda result:responses.append(result)
                    if result.url.endswith("/api/desktop/analysis") else None)
            page.on("request",lambda req:applies.append(req.url) if req.url.endswith("/policy-apply") else None)
            page.goto(url+"#settings="+key)
            panel=settings(page)
            def expect_untouched_scope():
                scope=panel.get_by_text("백업·복원 제외:",exact=False)
                expect(scope).to_contain_text("장비 등록 IP·역할")
                expect(scope).to_contain_text("개별 계정 예외")
                expect(scope).to_contain_text("AP 가용성·보관 설정")
                expect(scope).to_contain_text("권한·동의 상태")
                expect(scope).to_be_visible()

            expect_untouched_scope()
            with page.expect_download() as event:
                panel.get_by_role("button",name="통합 백업 다운로드").click()
            raw=event.value.path().read_bytes()
            assert event.value.suggested_filename=="AWQM-settings-bundle.json"
            assert json.loads(raw)["sections"]["policy"]["payload"]["sections"]["rf_policy"]["util_watch"]==53
            before=save_rf_quality_policy(root,replace(source,util_watch=65),actor="fixture")
            malformed=json.loads(raw)
            malformed["sections"]["policy"]["payload"]["sections"]["rf_policy"]["control_account"]={"password":FAKE_INPUT}
            picker=panel.locator("input[type=file]")
            picker.set_input_files({"name":"invalid.json","mimeType":"application/json","buffer":json.dumps(malformed).encode()})
            expect(panel.get_by_role("status")).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
            expect(panel.get_by_role("button",name="미리 본 설정 복원")).to_be_disabled()
            assert not applies and load_rf_quality_policy(root)==before

            picker.set_input_files({"name":"clean.json","mimeType":"application/json","buffer":raw})
            panel.get_by_role("checkbox",name="화면 설정",exact=False).uncheck()
            panel.get_by_label("복원 방식").select_option("replace")
            panel.get_by_role("button",name="선택한 설정 미리보기").click()
            apply=panel.get_by_role("button",name="미리 본 설정 복원")
            expect(apply).to_be_enabled()
            expect_untouched_scope()
            expect(panel.get_by_text("복원해도 이 PC의 기존 값은 유지됩니다.",exact=False)).to_be_visible()
            apply.click()
            expect(panel.get_by_role("status")).to_contain_text("운영 정책 확인 완료")
            assert len(applies)==1 and load_rf_quality_policy(root).util_watch==53
            assert profile_store.shared_credentials()==("fixture",PASSWORD,True)
            assert private_profile_fields()==private
            assert all((root/relative).read_bytes()==value for relative,value in files.items())
            all_payloads=[raw,*traffic,*(response.body() for response in responses)]
            canaries=[PASSWORD.encode(),BLOB,*files.values(),FAKE_INPUT.encode()]
            assert not any(needle in item for needle in canaries for item in all_payloads)
            assert not devices.monitor.requests
    print("Desktop settings bundle: exclusion canaries absent on wire/file, nested forbidden import rejected, valid RF restore retains credentials and control files")


if __name__=="__main__":
    main()

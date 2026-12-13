import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from deploy import audit_production
from mediasmith import remote, runtime
from mediasmith.errors import MediaError


@override_settings(REQUIRE_MEDIA_READY=True, ALLOW_UPLOADS=True, ALLOW_DIRECT_URLS=True, ALLOW_YOUTUBE=True)
class RuntimeProtectionTests(SimpleTestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        self.enterContext(override_settings(JOBS=self.folder))
        self.enterContext(patch("mediasmith.runtime.boot_id", return_value="boot-test"))
        self.enterContext(patch("mediasmith.runtime.time.time", return_value=1000))
        self.enterContext(patch("mediasmith.runtime.APPROVAL_FILE", self.folder / "approval.json"))

    def record(self, **values):
        data = {"worker": "worker-test", "boot": "boot-test", "ready": True, "updated": 1000, **values}
        (self.folder / ".worker-status.json").write_text(json.dumps(data), encoding="utf-8")

    def test_worker_must_confirm_confinement_in_this_boot(self):
        for state in ({"boot": "ancien"}, {"updated": 950}, {"ready": False}):
            self.record(**state)
            with self.assertRaisesMessage(MediaError, "confinement"):
                remote.require_source("upload")
        self.record()
        remote.require_source("upload")

    def test_web_blocks_requested_remote_sources_without_fresh_approval(self):
        self.record(egress=False)
        for kind in ("url", "youtube"):
            with self.assertRaisesMessage(MediaError, "filtrage sortant"):
                remote.require_source(kind)
        self.record(egress=True, approval_issued=900)
        remote.require_source("url")
        self.record(egress=True, approval_issued=300)
        with self.assertRaisesMessage(MediaError, "filtrage sortant"):
            remote.require_source("url")

    def test_worker_proof_rejects_restarts_writable_files_and_expiry(self):
        approval = self.folder / "approval.json"
        proof = {"boot": "boot-test", "worker": "worker-test", "issued": 1000, "firewall": "a" * 64}
        approval.write_text(json.dumps(proof), encoding="utf-8")
        self.assertFalse(runtime.egress_approved("worker-test", "boot-test"))
        approval.chmod(0o444)
        self.assertTrue(runtime.egress_approved("worker-test", "boot-test"))
        self.assertFalse(runtime.egress_approved("other-worker", "boot-test"))
        self.assertFalse(runtime.egress_approved("worker-test", "new-boot"))
        with patch("mediasmith.runtime.time.time", return_value=1600):
            self.assertFalse(runtime.egress_approved("worker-test", "boot-test"))


class ProductionAuditTests(SimpleTestCase):
    def test_ct_original_guard_accepts_trixie_json_without_family(self):
        condition = {"op": "==", "left": {"ct": {"key": "ip daddr", "dir": "original"}}, "right": "@site_v4"}
        rule = {"expr": [{"match": condition}, {"drop": None}]}
        self.assertTrue(audit_production.matches(rule, condition["left"], "@site_v4"))
        with_family = {"ct": {"key": "daddr", "dir": "original", "family": "ip"}}
        rule["expr"][0]["match"] = {**condition, "left": with_family}
        self.assertTrue(audit_production.matches(rule, condition["left"], "@site_v4"))
        self.assertFalse(audit_production.matches(rule, condition["left"], "@other"))
        with_family["ct"]["family"] = "ip6"
        self.assertFalse(audit_production.matches(rule, condition["left"], "@site_v4"))

    def test_audit_exit_status_distinguishes_failure_and_missing_proof(self):
        stream = io.StringIO()
        report = audit_production.Report(stream)
        report.add("NON VÉRIFIÉ", "certificat", required=False)
        self.assertEqual(report.result(), 0)
        report.add("NON VÉRIFIÉ", "pare-feu")
        self.assertEqual(report.result(), 2)
        report.check(False, "moteur")
        self.assertEqual(report.result(), 1)

    def test_audit_fingerprint_changes_with_policy_but_not_traffic(self):
        initial = {"expr": [{"counter": {"packets": 0, "bytes": 0}}, {"drop": None}], "handle": 1}
        later = {"expr": [{"counter": {"packets": 9, "bytes": 500}}, {"drop": None}], "handle": 2}
        self.assertEqual(audit_production.cleaned_nft(initial), audit_production.cleaned_nft(later))
        later["expr"][-1] = {"accept": None}
        self.assertNotEqual(audit_production.cleaned_nft(initial), audit_production.cleaned_nft(later))

    def test_audit_rejects_personal_paths_and_writable_extra_mounts(self):
        volume = {"Destination": "/data", "Type": "volume", "Name": "test_media_data", "RW": True}
        self.assertTrue(audit_production.valid_mounts({"mounts": [volume]}, "test_media_data", False))
        for entry in (
            {"Destination": "/var/run/docker.sock", "Type": "bind", "RW": False},
            {"Destination": "/run/secrets/extra", "Type": "bind", "RW": True},
            {"Destination": "/home/personnel", "Type": "bind", "RW": False},
        ):
            self.assertFalse(audit_production.valid_mounts({"mounts": [volume, entry]}, "test_media_data", False))

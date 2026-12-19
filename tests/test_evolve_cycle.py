"""Test autonomous progress and retained research-only revisions."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import run_evolve_cycle as cycle


class CycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/"cycle"
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)

    def test_separate_causal_fixture(self):
        a,b = cycle.fixture(0),cycle.fixture(1)
        self.assertEqual(len(a),900)
        self.assertLess(a[-1]["timestamp"],b[0]["timestamp"])
        self.assertNotEqual(cycle.campaign_data_sha256(a),cycle.campaign_data_sha256(b))

    def test_resume_and_review_previous_receipt(self):
        # Real SQLite, actual agent evaluation and existing learning checkpoint.
        a=cycle.step(self.root)
        self.assertEqual(a["families"],{})
        self.assertEqual(a["agent"]["risk_cases"],9)
        v=a["revision"]
        pin=cycle._digest(a)
        b=cycle.step(self.root)
        self.assertEqual(b["discovery"]["status"],"PARTIAL")
        self.assertEqual(len(b["discovery"]["remaining_candidates"]),5)
        self.assertEqual(cycle.read_revision(self.root,v,pin),a)
        self.assertEqual(cycle.read_revision(self.root,v,cycle._digest(b)),b)
        self.assertEqual(cycle.step(self.root)["discovery"]["remaining_candidates"].__len__(),3)
        for key,val in cycle.GUARDS.items():
            self.assertEqual(b[key],val)
        with cycle.LearningStore(self.root/v/"learning.sqlite",read_only=True)._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM skills WHERE status='ACTIVE'").fetchone()[0],0)
            self.assertGreater(db.execute("SELECT COUNT(*) FROM learnings").fetchone()[0],0)
        with self.assertRaises(ValueError):
            cycle.read_revision(self.root,v,"../progress.json")

    def test_private_directory_and_rejected_link(self):
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            cycle.step(self.root)
        self.root.chmod(0o700)
        folder=self.root/cycle.revision()
        folder.mkdir(mode=0o700)
        (folder/"learning.sqlite").symlink_to("/dev/null")
        with self.assertRaises(ValueError):
            cycle.step(self.root)

    def test_guard_receipt_tampering(self):
        v=cycle.revision()
        self.root.mkdir(mode=0o700)
        folder=self.root/v
        folder.mkdir(mode=0o700)
        body=dict(schema=cycle.SCHEMA,revision=v,**cycle.GUARDS)
        pin=cycle._digest(body)
        cycle.save(folder/(pin+".json"),body)
        wrapper=json.loads((folder/(pin+".json")).read_text())
        wrapper["body"]["live_trading_authorized"]=True
        wrapper["sha256"]=cycle._digest(wrapper["body"])
        (folder/(pin+".json")).write_text(json.dumps(wrapper))
        with self.assertRaises(ValueError):
            cycle.read_revision(self.root,v,pin)

    def test_frozen_candidate_is_only_researched(self):
        # Exercise orchestration of existing holdout interface without
        # fabricating a passing market candidate.
        v=cycle.revision()
        self.root.mkdir(mode=0o700)
        folder=self.root/v
        folder.mkdir(mode=0o700)
        report=cycle.agent_review()
        store=cycle.LearningStore(folder/"learning.sqlite")
        checked=store.checkpoint_agent_evaluation(report)
        cycle._publish(report,folder/"agent-report.json")
        cycle.retain(folder,dict(schema=cycle.SCHEMA,revision=v,discovery={"status":"COMPLETE"},
            agent={"checkpoint":checked,"report_sha256":cycle._digest(report)},families={},**cycle.GUARDS))
        with patch.object(cycle,"freeze_holdout_candidate",return_value={
            "status":"FROZEN","plan":{"campaign_id":"campaign"},"plan_id":"plan","plan_sha256":"pin"
        }), patch.object(cycle,"evaluate_frozen_holdout",return_value={
            "result_id":"result","result_sha256":"digest","disposition":"REJECTED_OR_INSUFFICIENT"
        }) as holdout:
            result=cycle.step(self.root)
        self.assertEqual(result["families"]["sma"]["status"],"HOLDOUT_EVALUATED")
        self.assertEqual(result["families"]["sma"]["disposition"],"REJECTED_OR_INSUFFICIENT")
        self.assertEqual(holdout.call_args.kwargs["plan_sha256"],"pin")
        self.assertFalse(result["strategy_promotion_authorized"])


if __name__=="__main__":
    unittest.main()

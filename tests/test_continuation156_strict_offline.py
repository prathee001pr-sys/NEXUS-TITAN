"""Strict-warning subprocess gates for previously reported reliability issues.

The selected tests are existing offline fixtures, not broker or live-market
validation. No warning filter is relaxed and no production permissions change.
"""
from pathlib import Path
import os
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("files", [
    ("tests/test_stage42_gateway_risk_e2e.py",),
    ("tests/test_stage121_startup_hardening.py",
     "tests/test_stage123_recovery_fault_lab.py",
     "tests/test_stage142_isolated_crash_runner_contract.py",
     "tests/test_stage88_combined_fo_reliability.py",
     "tests/test_stage89_synthetic_option_close.py"),
    ("tests/test_stage201_205_batch.py",),
    ("tests/test_stage206_210_batch.py",),
    ("tests/test_stage186_190_batch.py", "tests/test_stage191_195_batch.py",
     "tests/test_stage196_200_batch.py"),
    ("tests/test_stage166_170_batch.py", "tests/test_stage176_180_batch.py"),
    ("tests/test_stage83_fo_capital_reconciliation.py", "tests/test_stage91_94_batch_audits.py",
     "tests/test_full_chain_fo_data_to_sandbox_e2e.py"),
    ("tests/test_stage211_215_batch.py",),
    ("tests/test_continuation163_166_evolve_services.py", "tests/test_phase6_evolve_services.py"),
    ("tests/test_continuation167_170_agent_feedback.py", "tests/test_phase6_agent_runtime.py", "tests/test_phase6_ai_agents.py"),
    ("tests/test_option_chain_ingest.py", "tests/test_stage26_historical_fo_bundle.py",
     "tests/test_stage44_historical_fo_catalog.py", "tests/test_stage59_futures_history.py",
     "tests/test_stage71_fo_asof_alignment.py", "tests/test_sessions.py"),
    ("tests/test_stage142_backtest_validation.py", "tests/test_stage58_execution_stress.py",
     "tests/test_stage60_purged_oos_research.py", "tests/test_stage61_fo_evidence_scorecard.py"),
    ("tests/test_continuation179_182_fo_cost_margin.py", "tests/test_stage129_132_fo_research.py",
     "tests/test_stage133_136_execution_research.py", "tests/test_stage99_expiry_margin_review.py",
     "tests/test_stage100_fo_reconciliation_gate.py"),
    ("tests/test_continuation183_186_fo_paper_readiness.py", "tests/test_permissions.py",
     "tests/test_stage95_fo_closed_trade_pipeline.py", "tests/test_stage96_accounting_review.py",
     "tests/test_stage96_real_stage95_integration.py"),
    ("tests/test_continuation187_190_feed_paper_validation.py", "tests/test_market_data_service.py",
     "tests/test_stage141_historical_integrity.py", "tests/test_stage142_backtest_validation.py",
     "tests/test_stage143_shadow_reconciliation.py", "tests/test_stage144_research_acceptance.py",
     "tests/test_stage133_136_execution_research.py"),
    ("tests/test_continuation191_194_recovery_stress.py", "tests/test_stage9_shadow_validation.py",
     "tests/test_market_data_service.py", "tests/test_stage61_fo_evidence_scorecard.py",
     "tests/test_stage58_execution_stress.py"),
    ("tests/test_continuation195_198_recovery_security.py", "tests/test_stage54_multi_ledger_recovery_audit.py",
     "tests/test_stage96_accounting_review.py", "tests/test_stage52_release_security_audit.py",
     "tests/test_stage96_real_stage95_integration.py"),
    ("tests/test_continuation199_202_integration_governance.py", "tests/test_master_integration.py",
     "tests/test_evolve.py", "tests/test_phase6_agent_runtime.py", "tests/test_stage224_final_audit.py"),
    ("tests/test_continuation203_206_intelligence_performance.py", "tests/test_signal_consensus.py",
     "tests/test_trading_intelligence_pipeline.py", "tests/test_stage6_strategy_lab.py",
     "tests/test_stage221_profile.py", "tests/test_stage70_fo_integration_gate.py"),
    ("tests/test_continuation207_210_fo_stress_evidence.py", "tests/test_stage206_210_batch.py",
     "tests/test_stage76_fo_portfolio_risk_fence.py", "tests/test_stage15_evidence_integrity.py",
     "tests/test_stage186_190_batch.py", "tests/test_stage221_profile.py"),
    ("tests/test_continuation211_214_evolve_agent_security.py", "tests/test_stage211_215_batch.py",
     "tests/test_phase6_agent_runtime.py", "tests/test_continuation167_170_agent_feedback.py"),
    ("tests/test_continuation215_218_integration_recovery.py", "tests/test_stage216_220_batch.py",
     "tests/test_stage122_verified_recovery.py", "tests/test_master_integration.py",
     "tests/test_stage206_210_batch.py"),
    ("tests/test_fo_local_intake.py", "tests/test_stage59_futures_history.py",
     "tests/test_stage44_historical_fo_catalog.py", "tests/test_stage71_fo_asof_alignment.py",
     "tests/test_stage60_purged_oos_research.py"),
], ids=["fo-gateway", "recovery", "fo-data-intake", "fo-execution", "fo-portfolio-replay", "fo-accounting-evidence", "fo-capital-chain", "evolve-review", "evolve-services", "agent-feedback", "historical-fo-import", "fo-oos-replay", "fo-cost-margin-reconciliation", "fo-paper-readiness", "feed-paper-validation", "recovery-stress", "recovery-security", "integration-governance", "intelligence-performance", "fo-stress-evidence", "evolve-agent-security", "integration-recovery", "fo-local-intake"])
def test_strict_offline_regression_group(files):
    env = dict(os.environ)
    env.pop("PYTEST_ADDOPTS", None)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-o", "addopts=", "-W", "error", *files],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=120, check=False,
    )
    assert completed.returncode == 0, (
        f"Strict offline regression failed: {files!r}\n"
        f"{completed.stdout[-12000:]}\n{completed.stderr[-4000:]}"
    )

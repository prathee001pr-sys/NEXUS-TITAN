"""Run a fixed, synthetic Indian F&O operator acceptance suite.

Uses existing end-to-end fixtures and the actual selected-account pipeline.
Never accepts real inputs, connects providers, loads user keys or places orders.
A local test pass is not production or real-data paper-trading acceptance.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
# Pin each scenario, including its pytest parameter ID, in the offline receipt.
GROUPS = (
    ("tests/test_fo_governed_agent_study.py", "test_study_restart_freezes_fit_and_counts_alias_reuse", ()),
    ("tests/test_fo_governed_agent_study.py", "test_changed_lesson_cannot_score_later_cohort", ()),
    ("tests/test_fo_governed_agent_study.py", "test_gap_restarts_lookback_and_no_overnight_label", ()),
    ("tests/test_fo_governed_agent_study.py", "test_candidate_rejection_and_unseen_calibration_bucket", ()),
    ("tests/test_fo_governed_agent_study.py", "test_single_role_and_conflict_trace", ()),
    ("tests/test_fo_governed_agent_study.py", "test_failed_review_cannot_promote_or_log_exception_payload", ()),
    ("tests/test_fo_governed_agent_study.py", "test_excursions_exclude_path_after_intrabar_exit", ()),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_closed_order_evolve_lesson_survives_reopen", ()),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_closed_trade_complete_pipeline_partial_fills_charges_dashboard_and_restart",
     ("CE-NIFTY", "CE-BANKNIFTY", "PE-NIFTY", "PE-BANKNIFTY")),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_denied_permission_never_reserves_capital",
     ("access0-True-False", "access1-False-False", "access2-1-False", "access3-True-True", "access4-False-True")),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_duplicate_fill_and_close_cannot_double_debit_or_credit", ()),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_kill_stop_recovery_and_protective_reduce_only_exit", ()),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_missing_fee_or_wrong_execution_price_is_rejected", ()),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_tampered_durable_ledger_is_not_reported_as_valid_dashboard", ()),
    ("tests/test_stage86_mandatory_fo_risk.py", "test_raw_reserve_and_fill_cannot_skip_risk_boundary", ()),
    ("tests/test_stage86_mandatory_fo_risk.py", "test_legacy_stage77_gateway_cannot_bypass_selected_account_boundary", ()),
    ("tests/test_stage83_fo_capital_reconciliation.py", "test_per_underlying_gross_commitment_not_just_pending_hold", ()),
    ("tests/test_stage96_real_stage95_integration.py", "test_actual_stage95_closed_trade_pipeline_and_accounting", ()),
    ("tests/test_stage96_real_stage95_integration.py", "test_actual_stage95_open_without_market_evidence_has_no_equity", ()),
    ("tests/test_fo_local_intake.py", "test_full_session_predeclared_oos_profile", ("NIFTY", "BANKNIFTY")),
    ("tests/test_fo_quote_replay.py", "test_quote_replay_from_files_with_fees",
     ("nifty-call", "nifty-put", "banknifty-call", "banknifty-put")),
    ("tests/test_fo_quote_replay.py", "test_displayed_depth_controls_inventory_and_realized_cost_basis",
     ("zero-entry", "below-one-lot", "partial-buy", "zero-exit", "partial-exit")),
    ("tests/test_fo_quote_replay.py", "test_example_cli_and_missing_depth_are_actionable", ()),
    ("tests/test_options_order_reconciliation.py", "test_roundtrip_cash_cannot_go_one_paisa_negative_but_can_sell_from_zero", ()),
    ("tests/test_fo_prepare_intake.py", "test_prepared_source_to_replay_reconciliation", ("NIFTY-CE", "NIFTY-PE", "BANKNIFTY-CE", "BANKNIFTY-PE")),
    ("tests/test_fo_prepare_intake.py", "test_prepared_replay_respects_source_depth", ("0-500-NO_ENTRY_FILL-0", "500-0-OPEN_POSITION-50")),
    ("tests/test_fo_prepare_intake.py", "test_pinned_prepared_runner_uses_isolated_copy", ()),
    ("tests/test_fo_prepare_intake.py", "test_pinned_runner_rejects_changed_bytes_before_replay", ("depth.json", "replay.json", "future/future.csv", "options/chain_0.csv", "preparation-evidence.json")),
    ("tests/test_fo_prepare_intake.py", "test_pinned_runner_rejects_missing_file_and_wrong_digest", ()),
    ("tests/test_fo_prepare_intake.py", "test_pinned_runner_rejects_rehashed_promotion_claim", ()),
    ("tests/test_fo_cross_market_restart_acceptance.py", "test_restart_preserves_cross_market_capital_and_veto", ("NIFTY-BANKNIFTY", "BANKNIFTY-NIFTY")),
    ("tests/test_portfolio_risk_freeze_hardening.py", "test_freeze_never_allows_odd_lot", ("24-0", "25-25", "26-25", "49-25", "50-50", "62-50", "249-200", "250-200")),
    ("tests/test_portfolio_risk_freeze_hardening.py", "test_whole_lots_both_directions", ("BUY-95", "SELL-105")),
    ("tests/test_portfolio_risk_freeze_hardening.py", "test_wrong_configuration_and_false_spec_deny", ()),
    ("tests/test_fo_clock_transaction_hardening.py", "test_wall_clock_failure_blocks_reservation", ()),
    ("tests/test_fo_clock_transaction_hardening.py", "test_bad_clock_blocks_valuation_but_not_protective_cancel", ()),
    ("tests/test_fo_clock_transaction_hardening.py", "test_event_insert_fault_rolls_back_signed_transaction", ()),
    ("tests/test_fo_clock_transaction_hardening.py", "test_journal_limit_applies_before_reopening", ()),
    ("tests/test_selected_fo_dashboard_read_model.py", "test_default_dashboard_is_unattached", ()),
    ("tests/test_selected_fo_dashboard_read_model.py", "test_selected_account_separate_from_legacy", ()),
    ("tests/test_selected_fo_dashboard_read_model.py", "test_open_position_without_marks_has_no_equity", ()),
    ("tests/test_selected_fo_dashboard_read_model.py", "test_kill_switch_persists_in_display_after_restart", ()),
    ("tests/test_selected_fo_dashboard_read_model.py", "test_tampered_source_removes_balances", ()),
    ("tests/test_selected_fo_dashboard_read_model.py", "test_unprotected_legacy_book_cannot_attach", ()),
    ("tests/test_remote_history_directional.py", "test_fixed_rule_known_direction_and_neutral", ("up", "down", "flat")),
    ("tests/test_remote_history_directional.py", "test_daily_reset_incomplete_profile_and_no_overnight_target", ()),
    ("tests/test_remote_history_directional.py", "test_future_target_changes_only_outcome_not_origin_prediction", ()),
    ("tests/test_remote_history_directional.py", "test_exact_tie_and_decimal_context", ()),
    ("tests/test_remote_history_directional.py", "test_flat_target_is_a_miss", ()),
    ("tests/test_remote_history_directional.py", "test_network_denied_before_fetch", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_multiple_cases_separate_market_capital_and_no_fill", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_tampered_second_bundle_blocks_complete_batch", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_wrong_manifest_digest_blocks_before_replay", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_false_authority_and_bad_economics_block", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_no_case_path_or_market_data_in_cli_failure", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_bad_plan_blocked_before_first_replay", ("duplicate", "unordered", "identity", "digest", "path")),
    ("tests/test_private_fo_replay_cli.py", "test_single_command_replays_verified_private_bundle", ()),
    ("tests/test_private_fo_replay_cli.py", "test_prepare_only_still_supported_and_no_overwrite", ()),
    ("tests/test_private_fo_replay_cli.py", "test_replay_failure_does_not_claim_success", ()),
    ("tests/test_remote_history_monthly.py", "test_monthly_profile_excludes_incomplete_dates_and_no_overnight_returns", ()),
    ("tests/test_remote_history_monthly.py", "test_two_complete_dates_exclude_overnight_changes", ()),
    ("tests/test_remote_history_monthly.py", "test_no_complete_dates_does_not_fabricate_correlation", ()),
    ("tests/test_remote_history_monthly.py", "test_spot_seven_columns_missing_volume_not_zero", ()),
    ("tests/test_remote_history_monthly.py", "test_futures_missing_volume_remains_blocked", ()),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_decimal_context_cannot_change_tick_rounding", ()),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_deep_close_proof_denied", ()),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_overlong_reference_denied", ()),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_bundle_writer_returns_independent_digest_and_no_overwrite", ()),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_wrong_bundle_inventory_never_creates_directory", ()),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_failed_bundle_write_leaves_no_valid_entrypoint", ("future.json", "intake.json")),
    ("tests/test_ready_v1_consolidated_hardening.py", "test_nonnegative_slippage_buffer_does_not_increase_size", ("BUY-95", "SELL-105")),
    ("tests/test_fo_flat_cash_sequence.py", "test_actual_replay_carries_cash_not_reset_balances", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_loss_stop_prevents_next_replay", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_drawdown_stop_prevents_next_replay", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_filled_entry_debit_cap_rejects_projection", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_no_fill_keeps_cash_unchanged", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_same_date_cross_market_cases_blocked", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_tampered_later_source_rejects_batch", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_unresolved_inventory_blocks_cash_carry", ()),
    ("tests/test_fo_flat_cash_sequence.py", "test_invalid_policy_denied_before_replay", ("initial_cash_paise-True", "initial_cash_paise-0", "max_filled_entry_debit_bps-10001", "closed_drawdown_stop_bps-0", "consecutive_loss_stop-1.5")),
    ("tests/test_fo_concurrent_selected_ledger.py", "test_reader_retains_one_revision_during_concurrent_commit", ("inspect", "inspect_local_synthetic_risk_state")),
    ("tests/test_fo_concurrent_selected_ledger.py", "test_concurrent_signed_writers_only_one_capital_reservation", ("distinct", "duplicate")),
    ("tests/test_fo_concurrent_selected_ledger.py", "test_overlimit_risk_revision_cannot_be_displayed_or_used", ()),
    ("tests/test_fo_independent_replay_batch.py", "test_leg_accounting_mismatch_denied", ("entry-cash", "entry-inventory", "exit-cash", "exit-inventory", "fee-total", "entry-notional")),
    ("tests/test_fo_independent_replay_batch.py", "test_leg_identity_mismatch_denied", ("entry-unfilled", "future-depth", "exit-order", "same-snapshot")),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_checkpoint_preserves_signed_hold_and_stop", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_old_checkpoint_never_claims_current_balance", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_existing_directory_never_overwritten", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_changed_checkpoint_digest_denied", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_rehashed_damaged_journal_denied", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_other_original_scope_cannot_verify_checkpoint", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_invalid_source_risk_state_blocks_export", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_page_budget_blocks_before_output", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_missing_active_db_never_recreated_by_reads", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_corrupted_risk_state_blocks_legacy_integrity_view", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_relative_path_does_not_follow_changed_working_directory", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_missing_stop_record_on_empty_signed_book_blocks_reopen", ()),
    ("tests/test_selected_fo_recovery_checkpoint.py", "test_process_exit_before_commit_preserves_signed_journal", ()),
    ("tests/test_encrypted_fo_recovery_checkpoint.py", "test_encrypted_roundtrip_preserves_hold_and_stop", ()),
    ("tests/test_encrypted_fo_recovery_checkpoint.py", "test_wrong_key_and_rehashed_ciphertext_rejected", ()),
    ("tests/test_encrypted_fo_recovery_checkpoint.py", "test_nonce_changes_for_same_snapshot", ()),
    ("tests/test_encrypted_fo_recovery_checkpoint.py", "test_other_scope_rejected_with_same_backup_key", ()),
    ("tests/test_encrypted_fo_recovery_checkpoint.py", "test_existing_output_not_overwritten", ()),
    ("tests/test_fo_portable_runner.py", "test_reproducible_artifact_and_demo_parity", ()),
    ("tests/test_fo_portable_runner.py", "test_private_workflow_from_raw_csv_to_reconciled_sequence", ()),
    ("tests/test_fo_portable_runner.py", "test_private_input_failure_is_sanitized", ()),
    ("tests/test_fo_portable_runner.py", "test_embedded_notebook_executes_the_delivered_binary", ()),
    ("tests/test_fo_portable_runner.py", "test_portable_prepare_preserves_private_output_boundary", ()),
    ("tests/test_fo_portable_runner.py", "test_portable_vendor_screen_and_pair_audit", ()),
    ("tests/test_fo_portable_runner.py", "test_notebook_result_preserves_valid_sequence_stop", ()),
    ("tests/test_fo_portable_runner.py", "test_portable_screen_denies_nonregular_or_linked_files", ("screen-header", "screen-rows")),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_invalid_stored_json_fails_terminal_without_adapter", ("duplicate", "nan", "overflow", "malformed", "deep")),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_aggregate_output_budget_and_no_extra_retry", ()),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_adapter_error_does_not_persist_private_message", ()),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_workflow_replay_after_restart_never_duplicates_adapter_or_message", ()),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_changed_graph_cannot_extend_old_workflow", ()),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_legacy_workflow_requires_review", ()),
    ("tests/test_agent_runtime_workflow_integrity.py", "test_bad_later_node_preflight_before_any_adapter", ("unknown-agent", "bad-tool", "bad-input", "duplicate-dep", "numeric-id")),
    ("tests/test_evolve_specialist_acceptance.py", "test_fixed_twelve_specialist_cycle", ()),
    ("tests/test_evolve_specialist_acceptance.py", "test_qa_missing_source_cannot_pass", ()),
    ("tests/test_evolve_specialist_acceptance.py", "test_offline_mode_rejects_supplied_provider", ()),
    ("tests/test_evolve_specialist_acceptance.py", "test_qa_does_not_accept_truthy_test_claim", ("integer", "false-string", "true-string", "none", "false-bool")),
    ("tests/test_intelligence_scope_hardening.py", "test_other_symbol_cannot_reuse_risk_approval", ("other", "space", "none", "numeric")),
    ("tests/test_intelligence_scope_hardening.py", "test_invalid_lot_blocks_risk", ("bool", "zero", "negative", "float")),
    ("tests/test_intelligence_scope_hardening.py", "test_approved_quantity_must_be_bounded_whole_lots", ("odd-lot", "oversize")),
    ("tests/test_intelligence_scope_hardening.py", "test_same_evidence_alias_cannot_confirm_two_roles", ()),
    ("tests/test_intelligence_scope_hardening.py", "test_contradictory_quality_flags_block_consensus", ("stale", "coerced", "missing", "warning")),
    ("tests/test_intelligence_scope_hardening.py", "test_bad_ohlcv_does_not_create_valid_market_state", ("high", "low", "overflow-price", "overflow-volume")),
    ("tests/test_agent_runtime_read_model.py", "test_registered_without_tasks_is_not_working", ()),
    ("tests/test_agent_runtime_read_model.py", "test_measured_status_denominators_and_no_private_payload", ()),
    ("tests/test_agent_runtime_read_model.py", "test_missing_runtime_db_not_created", ()),
    ("tests/test_agent_runtime_read_model.py", "test_dashboard_opt_in_keeps_agent_and_trading_reports_separate", ()),
    ("tests/test_agent_runtime_read_model.py", "test_corrupt_task_metrics_fail_closed", ("status", "attempts", "duration")),
    ("tests/test_fo_replay_window_inventory.py", "test_discovered_window_matches_existing_preparation", ()),
    ("tests/test_fo_replay_window_inventory.py", "test_missing_companion_never_fabricated", ()),
    ("tests/test_fo_replay_window_inventory.py", "test_zero_depth_not_reported_as_one_lot", ()),
    ("tests/test_fo_replay_window_inventory.py", "test_nonminute_rows_are_not_rounded_to_minute", ()),
    ("tests/test_fo_replay_window_inventory.py", "test_bounded_output_keeps_exact_window_count", ()),
    ("tests/test_fo_replay_window_inventory.py", "test_invalid_output_limit_denied", ("bool", "zero", "oversize")),
    ("tests/test_agent_runtime_recovery_boundary.py", "test_recovery_during_callback_prevents_next_adapter", ()),
    ("tests/test_agent_runtime_recovery_boundary.py", "test_invalid_return_value_never_reinvokes_callback", ()),
    ("tests/test_agent_runtime_recovery_boundary.py", "test_retry_safe_exception_can_still_retry", ()),
    ("tests/test_agent_runtime_recovery_boundary.py", "test_corrupted_inbox_not_consumed", ("duplicate", "nonfinite")),
    ("tests/test_fo_portable_runner.py", "test_portable_discovers_replay_windows", ()),
    ("tests/test_fo_reference_comparison.py", "test_exact_match_is_not_authenticated", ()),
    ("tests/test_fo_reference_comparison.py", "test_offsetting_differences_never_match", ()),
    ("tests/test_fo_reference_comparison.py", "test_pinned_files_and_portable_cli", ()),
    ("tests/test_fo_reference_comparison.py", "test_duplicate_key_blocks_even_if_pinned", ()),
    ("tests/test_fo_prepared_reference_comparison.py", "test_fresh_prepared_case_and_source_integrity", ("NIFTY-CE", "NIFTY-PE", "BANKNIFTY-CE", "BANKNIFTY-PE",)),
    ("tests/test_fo_prepared_reference_comparison.py", "test_portable_match_difference_and_tamper", ()),
    ("tests/test_fo_prepared_reference_comparison.py", "test_nonclosed_case_not_accepted", ()),
    ("tests/test_fo_reference_batch.py", "test_two_market_batch_and_no_authority", ()),
    ("tests/test_fo_reference_batch.py", "test_offsetting_case_deltas_do_not_cancel", ()),
    ("tests/test_fo_reference_batch.py", "test_invalid_batch_preflight_blocks_before_replay", ("duplicate", "unordered", "path", "identity", "reference-pin", "document", "reused-document", "manifest-pin",)),
    ("tests/test_fo_reference_batch.py", "test_late_change_to_earlier_document_blocks", ()),
    ("tests/test_fo_reference_batch.py", "test_portable_batch_differences_and_blocked", ()),
    ("tests/test_fo_forward_progress.py", "test_complete_claimed_sessions_with_no_trade", ("NIFTY", "BANKNIFTY",)),
    ("tests/test_fo_forward_progress.py", "test_empty_index_future_and_due", ()),
    ("tests/test_fo_forward_progress.py", "test_missing_middle_day_excludes_later_cash", ()),
    ("tests/test_fo_forward_progress.py", "test_unsafe_day_ends_clean_prefix", ()),
    ("tests/test_fo_forward_progress.py", "test_future_claim_blocks", ()),
    ("tests/test_fo_forward_progress.py", "test_contiguous_cash_drift_blocks", ()),
    ("tests/test_fo_forward_progress.py", "test_portable_progress_and_blocked", ()),
    ("tests/test_fo_forward_progress.py", "test_no_data_requires_review", ()),
    ("tests/test_fo_forward_progress.py", "test_forward_extension_replays_previous_and_current_claims", ()),
    ("tests/test_fo_forward_progress.py", "test_forward_extension_blocks_invalid_history", ("removed", "changed-claim", "old-observation")),
    ("tests/test_fo_forward_progress.py", "test_forward_extension_portable_cli_and_missing_pair", ()),
    ("tests/test_fo_historical_coverage.py", "test_real_fixture_repeated_read_only", ()),
    ("tests/test_fo_historical_coverage.py", "test_missing_session_is_not_success", ()),
    ("tests/test_fo_historical_coverage.py", "test_changed_source_after_first_pass", ()),
    ("tests/test_fo_historical_coverage.py", "test_outer_manifest_mutation_detected", ()),
    ("tests/test_fo_historical_coverage.py", "test_reused_directory_rejected", ()),
    ("tests/test_fo_portable_runner.py", "test_portable_historical_coverage", ()),
    ("tests/test_fo_historical_coverage.py", "test_full_session_oos_counts", ("False", "True")),
    ("tests/test_fo_historical_coverage.py", "test_session_oos_rejects_partial_grid", ()),
    ("tests/test_fo_historical_coverage.py", "test_missing_session_oos_does_not_claim_complete", ()),
    ("tests/test_fo_historical_coverage.py", "test_oos_aggregation_uses_counts_not_session_average", ()),
    ("tests/test_fo_historical_coverage.py", "test_origin_regime_classification_fixed_and_context_independent", ()),
    ("tests/test_fo_historical_coverage.py", "test_regime_counts_reconcile_with_actual_session", ("False", "True")),
    ("tests/test_fo_historical_coverage.py", "test_regime_weakness_pooled_counts_and_sample_gate", ()),
    ("tests/test_fo_historical_coverage.py", "test_corrupted_regime_receipt_blocks", ("authority",)),
    ("tests/test_fo_historical_coverage.py", "test_weakness_review_actual_later_cohort", ()),
    ("tests/test_fo_historical_coverage.py", "test_weakness_review_deterministic_discovery", ()),
    ("tests/test_fo_historical_coverage.py", "test_weakness_review_empty_predictions_is_data_task", ()),
    ("tests/test_fo_historical_coverage.py", "test_weakness_review_rejects_invalid_cohort", ("same_day", "reused_source", "authority")),
    ("tests/test_fo_historical_coverage.py", "test_weakness_review_no_retained_predictions_is_inconclusive", ()),
    ("tests/test_fo_historical_coverage.py", "test_registered_review_exact_schedule", ()),
    ("tests/test_fo_historical_coverage.py", "test_registered_review_rejects_changed_lineage", ("hypotheses", "schedule", "authority")),
    ("tests/test_fo_historical_coverage.py", "test_registration_rejects_invalid_schedule", ("same_day", "duplicate")),
    ("tests/test_fo_historical_coverage.py", "test_research_memory_rebuilds_registered_history", ()),
    ("tests/test_fo_historical_coverage.py", "test_research_memory_blocks_invalid_history", ("duplicate_registration", "reused_session", "registration_pin")),
    ("tests/test_fo_historical_coverage.py", "test_research_memory_portable_runner", ()),
    ("tests/test_stage64_shadow_trial_governance.py", "test_surplus_observations_cannot_cover_another_session", ()),
    ("tests/test_stage64_shadow_trial_governance.py", "test_trial_metrics_independent_of_decimal_context", ()),
    ("tests/test_fo_contract_minutes.py", "test_csv_fold_has_no_cross_contract_overnight_or_gap_labels", ()),
    ("tests/test_fo_contract_minutes.py", "test_wrong_pin_blocks_before_memory", ()),
    ("tests/test_fo_contract_minutes.py", "test_duplicate_trade_ids_and_ambiguous_seconds", ()),
    ("tests/test_fo_contract_minutes.py", "test_recovery_idempotent_and_transaction_conflict_rolls_back", ()),
    ("tests/test_fo_contract_minutes.py", "test_real_data_path_uses_veto_and_reconciles_modeled_charges", ()),
    ("tests/test_fo_contract_minutes.py", "test_later_date_comparison_has_no_authority_and_memory_is_stable", ()),
    ("tests/test_fo_contract_minutes.py", "test_historical_costs_flat_fee_and_dated_rates", ()),
    ("tests/test_fo_contract_minutes.py", "test_quantity_diagnostics_keeps_raw_values_and_label_variants", ()),
    ("tests/test_fo_contract_minutes.py", "test_quantity_diagnostics_zero_and_missing_regular_labels_are_not_proof", ()),
    ("tests/test_fo_contract_minutes.py", "test_spread_stress_replays_same_windows_without_mutating_baseline", ()),
    ("tests/test_fo_contract_minutes.py", "test_spread_stress_preserves_risk_denial", ()),
    ("tests/test_fo_contract_minutes.py", "test_serial_capital_carries_cash_and_skips_overlapping_contracts", ()),
    ("tests/test_fo_contract_minutes.py", "test_serial_capital_window_boundary_loss_limits", ()),
    ("tests/test_fo_contract_minutes.py", "test_serial_capital_uses_existing_risk_veto", ()),
    ("tests/test_fo_contract_minutes.py", "test_serial_capital_empty_window_is_not_trading_evidence", ()),
    ("tests/test_fo_contract_minutes.py", "test_volume_stress_zero_volume_blocks_entries_without_memory_changes", ()),
    ("tests/test_fo_contract_minutes.py", "test_entry_volume_cap_uses_previous_completed_bar_and_whole_lots", ()),
    ("tests/test_fo_contract_minutes.py", "test_volume_cap_never_overrides_risk_denial", ()),
)
EXPECTED_IDENTITIES = frozenset(
    (".".join(Path(path).with_suffix("").parts), f"{name}[{param}]" if param else name)
    for path, name, params in GROUPS for param in (params or (None,))
)
EXPECTED_CASES = len(EXPECTED_IDENTITIES)
EXPECTED_NODES = tuple(
    f"{path}::{name}[{param}]" if param is not None else f"{path}::{name}"
    for path, name, params in GROUPS for param in (params or (None,))
)
if len(EXPECTED_NODES) != EXPECTED_CASES:
    raise RuntimeError("duplicate acceptance node declaration")
MAX_XML_BYTES = 256_000


def validate_xml(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_XML_BYTES:
        raise ValueError("bounded acceptance receipt required")
    # Require the UTF-8 pytest receipt profile before screening declarations.
    # Otherwise UTF-16 can hide a DTD from a byte-level ASCII search.
    decoded = raw.decode("utf-8")
    if "\x00" in decoded or "<!DOCTYPE" in decoded.upper() or "<!ENTITY" in decoded.upper():
        raise ValueError("unsupported XML declaration or encoding")
    tree = ET.fromstring(decoded)
    suites = [tree] if tree.tag == "testsuite" else list(tree) if tree.tag == "testsuites" else []
    if len(suites) != 1 or suites[0].tag != "testsuite":
        raise ValueError("expected one acceptance suite")
    suite = suites[0]
    if (suite.get("tests") != str(EXPECTED_CASES) or
            any(suite.get(k) != "0" for k in ("errors", "failures", "skipped"))):
        raise ValueError("incomplete or failed acceptance suite")
    cases = suite.findall("testcase")
    if len(cases) != EXPECTED_CASES:
        raise ValueError("missing acceptance cases")
    identities = set()
    for case in cases:
        identity = (case.get("classname"), case.get("name"))
        if identity in identities or any(case.find(tag) is not None for tag in ("error", "failure", "skipped")):
            raise ValueError("duplicate or unsuccessful acceptance case")
        identities.add(identity)
    if identities != EXPECTED_IDENTITIES:
        raise ValueError("acceptance scenario coverage mismatch")
    return hashlib.sha256(raw).hexdigest()


def run_acceptance():
    result = {"schema": "titan.fo.operator.synthetic-acceptance.v1",
              "status": "BLOCKED", "expected_cases": EXPECTED_CASES,
              "passed_cases": 0, "receipt_sha256": None,
              "actual_market_data_verified": False, "realistic_fo_backtest_verified": False,
              "global_risk_veto_verified": False, "global_capital_authority_verified": False,
              "paper_order_authorized": False, "production_ready": False,
              "live_trading_authorized": False, "broker_orders_transmitted": 0}
    try:
        with tempfile.TemporaryDirectory(prefix="titan-fo-acceptance-") as tmp:
            home = Path(tmp)
            xml = home / "acceptance.xml"
            env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR")
                   if k in os.environ}
            env.update(HOME=tmp, PYTHONPATH=str(ROOT/"src"), PYTHONNOUSERSITE="1",
                       PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
            args = [sys.executable, "-m", "pytest", "-o", "addopts=", "-q",
                    "-p", "no:cacheprovider", "-W", "error::ResourceWarning",
                    "--junitxml", str(xml), "--basetemp", str(home/"test-data"),
                    *EXPECTED_NODES]
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                proc = subprocess.run(args,cwd=ROOT,env=env,stdin=subprocess.DEVNULL,
                                      stdout=out,stderr=err,timeout=180,check=False)
            if proc.returncode != 0:
                raise ValueError("acceptance test failure")
            with xml.open("rb") as f:
                raw = f.read(MAX_XML_BYTES+1)
            result["receipt_sha256"] = validate_xml(raw)
            result["passed_cases"] = EXPECTED_CASES
            result["status"] = "SYNTHETIC_ACCEPTANCE_PASSED"
    except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired) as exc:
        result["failure_type"] = type(exc).__name__
    return result


def main():
    if len(sys.argv) != 1:
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False}))
        return 2
    result = run_acceptance()
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0 if result["status"] == "SYNTHETIC_ACCEPTANCE_PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())

# Independent finding ledger, SW-001 through SW-073

This checks the supplied 0.1.2 implementation and the 0.1.3 result, not an unavailable 0.1.0/0.1.1 source history. Original evidence logs were not used as pass results. Assertions are scoped to the named behavior; no test proves every interleaving, hardware integration or physical human identity.

Observed examples are selected from `matrix-release-normal.log`; see the full ordered log for all parameters and skips.

## SW-001
The settings endpoint gated first-PIN creation on a setup token; the old token was logged and decisions were not bound to a single final snapshot. Private bootstrap file and transactional decision now. No physical-person identity proof.
Observed tests: `tests/test_sw001_approvals.py::test_setup_token_lifecycle` (PASSED); `tests/test_runtime_v013.py::test_bootstrap_lifecycle_without_logging` (PASSED).

## SW-002
Shell purge validated the path but admitted a database filename as ownership. Replaced with path-bound private receipts and strict preflight.
Observed tests: `tests/test_install_uninstall.py::test_db_name_and_exact_confirmation_do_not_authorize_purge` (PASSED); `tests/test_install_uninstall.py::test_protected_locations_refused_without_touching_them[home]` (PASSED).

## SW-003
Claim uses a writer lock. Lease recovery and stale completion were incomplete under specific schedules; see SW-066–069.
Observed tests: `tests/test_sw003_leases.py::test_three_processes_execute_queue_without_duplicates` (PASSED); `tests/test_sw003_leases.py::test_live_lease_is_not_reclaimed_by_recovery` (PASSED); `tests/test_native_queue.py::test_two_live_spawn_workers_hold_distinct_claims` (PASSED).

## SW-004
A unique key and request fingerprint prevent ordinary duplicate creation. Malformed legacy rows must not silently match; see engine report.
Observed tests: `tests/test_sw004_to_sw017.py::test_conflict_is_409_with_explicit_error` (PASSED); `tests/test_sw004_to_sw017.py::test_same_payload_same_key_returns_original_across_restart` (PASSED); `tests/test_execution_v013.py::test_legacy_key_requires_proven_request_equivalence` (PASSED).

## SW-005
Cancellation intent persisted across crash, but a late successful finish could clear accepted intent. Current terminal-write policy checked separately.
Observed tests: `tests/test_sw004_to_sw017.py::test_cancelled_flag_survives_simulated_crash_recovery` (PASSED); `tests/test_execution_v013.py::test_sw070_accepted_cancel_wins_final_outcome[completion]` (PASSED).

## SW-006
Data path resolved per call; input had only a Unix default. Native default now follows LOCALAPPDATA, and configuration must belong to an owned directory.
Observed tests: `tests/test_runtime_v013.py::test_platform_private_default` (PASSED); `tests/test_sw006_config.py::test_settings_json_is_found_in_default_data_dir` (PASSED).

## SW-007
Linux freeze did not pin the Windows-only colorama dependency. Independent advisory lookup found a pytest dev advisory. See the before/after scanner logs; no vendored wheels in source ZIP.
Observed tests: `tests/test_install_uninstall.py::test_offline_lifecycle_import_reinstall_launch_rollback_remove` (PASSED).

## SW-008
Numeric range/type and cross-field validation exists. Inputs now validated when an embedder supplies Settings directly as well as when loaded from disk.
Observed tests: `tests/test_sw006_config.py::test_invalid_settings_are_rejected_with_actionable_errors[overrides0]` (PASSED); `tests/test_runtime_v013.py::test_embedding_checks_settings_before_any_write` (PASSED).

## SW-009
Old installer modified a venv and could overwrite a preexisting unit. Current installer performs no service writes; side-by-side upgrade and explicit import replace in-place mutation.
Observed tests: `tests/test_install_uninstall.py::test_offline_lifecycle_import_reinstall_launch_rollback_remove` (PASSED); `tests/test_install_uninstall.py::test_unmanaged_venv_is_not_adopted_or_removed[install]` (PASSED).

## SW-010
Shell launcher located the release via script location; old tests hardcoded /tmp. Current PowerShell launcher is tested from outside the release.
Observed tests: `tests/test_install_uninstall.py::test_offline_lifecycle_import_reinstall_launch_rollback_remove` (PASSED).

## SW-011
Port is resolved by application configuration, inherited by launchers. Live scratch server uses a non-default port.
Observed tests: `tests/test_sw006_config.py::test_samwise_port_env_is_honoured` (PASSED); `tests/test_sw006_config.py::test_run_sh_references_samwise_port_not_port` (PASSED).

## SW-012
Worker loop limits inflight tasks per worker, not globally across all processes.
Observed tests: `tests/test_sw004_to_sw017.py::test_concurrency_cap_limits_simultaneous_executions` (PASSED).

## SW-013
Session allocation previously inserted and pruned in separate transactions; a failed eviction left a new row over the bound. Allocation and eviction now commit together, with an explicit rollback test. This bounds rows, not request rate.
Observed tests: `tests/test_session_transactions.py::test_sw013_allocation_and_cap_eviction_rollback_together` (PASSED); `tests/test_sw004_to_sw017.py::test_session_table_is_capped` (PASSED).

## SW-014
Transaction context rejects a nested writer transaction instead of implicitly committing.
Observed tests: `tests/test_sw004_to_sw017.py::test_nested_transaction_raises` (PASSED).

## SW-015
Redirect helper validates job IDs; this is a route-specific guard, not a general URL sanitizer.
Observed tests: `tests/test_sw004_to_sw017.py::test_job_lookup_rejects_non_identifier` (PASSED); `tests/test_sw004_to_sw017.py::test_job_lookup_accepts_valid_id` (PASSED).

## SW-016
A solved challenge replay is separately identified; acceptance of an arbitrary replay nonce needed the later SW-031 guard.
Observed tests: `tests/test_sw004_to_sw017.py::test_challenge_replay_is_flagged_in_evidence` (PASSED).

## SW-017
Terminal updates guarded state and owner but not all attempt paths; now use the captured attempt, see SW-066/067.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw017_stale_finish_cannot_overwrite_reowned_job` (PASSED); `tests/test_execution_v013.py::test_sw066_stale_same_owner_failure_preserves_next_attempt` (PASSED).

## SW-018
Retry path did not guard the actual attempt in its write; source-level recurrence confirmed by SW-066.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw018_stale_failure_handling_cannot_requeue_foreign_job` (PASSED); `tests/test_execution_v013.py::test_sw066_stale_same_owner_failure_preserves_next_attempt` (PASSED).

## SW-019
Approval job/request writes shared a transaction but eligibility was checked earlier. Real SQL ABORT test verifies rollback after reopening a separate connection.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw019_approval_release_is_transactional` (PASSED); `tests/test_native_queue.py::test_sqlite_abort_rolls_back_approval_on_disk` (PASSED).

## SW-020
Two autocommit updates did not make one cancellation decision. Revisited by SW-070.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw020_cancel_is_atomic_and_honest` (PASSED); `tests/test_execution_v013.py::test_sw070_accepted_cancel_wins_final_outcome[completion]` (PASSED).

## SW-021
Checkpoint rejected a foreign owner in one branch only. SW-067 tests state, attempt, missing and stale lease.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw021_checkpoint_detects_lost_lease` (PASSED); `tests/test_execution_v013.py::test_sw067_checkpoint_requires_exact_live_running_attempt[attempts=attempts+1]` (PASSED).

## SW-022
Fresh fingerprint calculation existed but was outside the decision transaction. Covered again at SW-071.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw022_approval_recalculates_payload_fingerprint` (PASSED); `tests/test_execution_v013.py::test_sw071_decision_uses_final_locked_snapshot[expiry-approve]` (PASSED).

## SW-023
Ollama option keys and numeric ranges are bounded by the adapter. Protocol fixtures only; no real inference.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw023_generation_options_are_bounded` (PASSED).

## SW-024
Evidence insertion failures are visible; logging wrappers previously could double count. Counter receipt and health fault tests exercise the current path.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw024_evidence_failures_are_visible` (PASSED); `tests/test_runtime_v013.py::test_evidence_failure_is_counted_once` (PASSED).

## SW-025
API telemetry uses non-refreshing session lookup. HTML rendering and laboratory probes do write telemetry/session state; documentation distinguishes this.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw025_get_side_effects_documented_and_session_preserving` (PASSED).

## SW-026
Job-event insertion faults increment a diagnostic counter; counters are process-local, not a durable audit mirror.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw026_job_event_failures_are_visible` (PASSED).

## SW-027
Job and approval-request insertion share a transaction; orphan sweeping rechecks eligibility. An injected insert error covers rollback.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw027_no_orphaned_pending_jobs_on_request_failure` (PASSED).

## SW-028
Conditional updates check affected-row counts before counting outcomes. The exhausted-budget branch needed the stronger SW-068 eligibility recheck.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw028_recovery_stats_match_reality` (PASSED); `tests/test_execution_v013.py::test_sw068_recovery_preserves_live_exhausted_own_attempt` (PASSED).

## SW-029
Fingerprint includes effective timeout and source surface, not physical identity. Decision and legacy-key behavior have separate tests.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw029_timeout_is_part_of_the_fingerprint` (PASSED); `tests/test_execution_v013.py::test_legacy_key_requires_proven_request_equivalence` (PASSED).

## SW-030
Withdrawn as instructed. No repair or test pass attributed to this ID.

## SW-031
Challenge replay verifies the stored nonce, including on an already-solved row.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw031_wrong_nonce_replay_is_refused` (PASSED).

## SW-032
JSON rejects non-finite numeric constants in API, form and settings paths. A JSON syntax check alone cannot validate all numeric fields.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw032_nonfinite_json_rejected_everywhere` (PASSED).

## SW-033
Integer-valued settings distinguish integral from fractional inputs.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw033_fractional_integers_rejected` (PASSED).

## SW-034
Challenge resolution serializes the action and guards status. A correct challenge is evidence of a round trip, not client identity.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw034_solve_update_is_status_guarded` (PASSED).

## SW-035
Standalone SQL is autocommitted; explicit transactions retain commit/rollback ownership. Migration fault tests are independent of this primitive.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw035_execute_never_commits_outer_transaction` (PASSED); `tests/test_execution_v013.py::test_migration_fault_rolls_back_schema_and_data` (PASSED).

## SW-036
Health discovery validates JSON shape/version before reporting healthy; tests use fixture transports, not a live Ollama.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw036_malformed_health_is_controlled` (PASSED).

## SW-037
Model discovery rejects malformed top-level/model entries; fixtures only.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw037_malformed_model_discovery_is_controlled` (PASSED).

## SW-038
Disabled adapter capability state is checked against implementation; no outbound request should occur while disabled.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw038_disabled_adapter_advertises_nothing` (PASSED); `tests/test_runtime_v013.py::test_adapter_configuration_and_disabled_transport` (PASSED).

## SW-039
Clearing evidence requires a human PIN, CSRF and explicit confirmation. No human identity proof beyond possession.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw039_evidence_clear_requires_pin` (PASSED).

## SW-040
Revocation requires PIN; the old permissions route exposed bearer session IDs. New revocation handle is not the cookie.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw040_session_revoke_requires_pin` (PASSED); `tests/test_runtime_v013.py::test_revocation_handle_is_not_bearer` (PASSED).

## SW-041
Origin checked explicitly against local configured origins. A real Chromium form required an adjusted Referrer-Policy; null Origin is not trusted.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw041_malformed_origin_is_403_not_500` (PASSED); `tests/test_security.py::test_untrusted_origin_rejected_on_post` (PASSED).

## SW-042
Prior uninstall ownership check was incomplete; SW-065 replaces marker-or-database with validation of exact application data.
Observed tests: `tests/test_install_uninstall.py::test_db_name_and_exact_confirmation_do_not_authorize_purge` (PASSED); `tests/test_install_uninstall.py::test_hardlinked_data_entry_and_copied_marker_do_not_authorize_purge` (PASSED).

## SW-043
Old HTML denials could create two decision records; an invalid PIN was attributed to “human”. Measured before repair in decision-before.log. Possession is not personal identity.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw043_admin_actions_are_attributed_honestly` (PASSED); `tests/test_decision_audit.py::test_one_decision_produces_one_outcome_record` (PASSED); `tests/test_decision_audit.py::test_failed_pin_is_not_attributed_to_a_human` (PASSED).

## SW-044
Audit insertion errors are counted and exposed, not guaranteed durable. Health is explicitly degraded on diagnostic failure.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw044_audit_failures_are_visible` (PASSED); `tests/test_runtime_v013.py::test_evidence_failure_is_counted_once` (PASSED).

## SW-045
Validation precedes removal; preflight refusal is non-destructive. An OS failure during deletion is not an atomic filesystem transaction.
Observed tests: `tests/test_install_uninstall.py::test_confirmation_and_unknown_files_precede_any_removal` (PASSED); `tests/test_install_uninstall.py::test_offline_lifecycle_import_reinstall_launch_rollback_remove` (PASSED).

## SW-046
Previous runtime check used getuid and chmod and did not establish application ownership. New private path/ACL and link checks used by runtime and installer.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw046_symlinked_data_dir_refused` (PASSED); `tests/test_runtime_v013.py::test_unmarked_tree_is_never_adopted[False]` (PASSED).

## SW-047
Settings JSON must be an object. Tests provision a private directory so the failure proves a JSON-shape check, not an earlier ownership refusal.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw047_invalid_settings_structures_rejected` (PASSED).

## SW-048
Strict boolean parser rejects unsupported text instead of silently turning it off.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw048_invalid_booleans_rejected` (PASSED).

## SW-049
Previous test helper retained an absolute developer wheelhouse fallback and passed a fixture function as a path. Explicit per-platform wheelhouse required for offline qualification.
Observed tests: `tests/test_install_uninstall.py::test_missing_offline_wheelhouse_has_no_side_effects` (PASSED); `tests/test_install_uninstall.py::test_offline_lifecycle_import_reinstall_launch_rollback_remove` (PASSED).

## SW-050
Literal string replacement was not systemd argument escaping. SW-072 narrows supported unit paths and validates both substitutions. Native Linux parser gate remains separate.
Observed tests: `tests/test_install_uninstall.py::test_unit_renderer_literal_paths_and_nonrecursive_substitution` (PASSED); `tests/test_install_uninstall.py::test_native_unit_syntax_without_installing_a_service` (SKIPPED).

## SW-051
User-owned directory alone did not authorize installer chmod/marker creation. See SW-064/073. No existing directory is adopted merely because it is empty.
Observed tests: `tests/test_install_uninstall.py::test_unowned_destination_blocks_install_before_venv_or_marker[empty]` (PASSED).

## SW-052
Adapter validates inference completion and response shape. Unit coverage does not demonstrate a real model or host adapter.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw052_inference_response_validation` (PASSED).

## SW-053
HTML conflicts are handled as 409 rather than an uncaught engine error.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw053_html_idempotency_conflict_is_409` (PASSED).

## SW-054
Original suite launched three processes but did not prove each won a claim. A spawn barrier now demonstrates two different simultaneous live owners in addition to the queue drain/no-duplicate test.
Observed tests: `tests/test_native_queue.py::test_two_live_spawn_workers_hold_distinct_claims` (PASSED); `tests/test_sw003_leases.py::test_three_processes_execute_queue_without_duplicates` (PASSED).

## SW-055
Registered test marker and fresh strict collection are checked separately; no old saved test ID list drives final runs.
See strict collection log plus all three ordered node-ID counts.

## SW-056
Echo/transform preserve accepted whitespace; browser qualification also checks a padded Unicode echo.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw056_whitespace_is_preserved_exactly` (PASSED).

## SW-057
Task payload validators reject unrecognized keys rather than silently dropping them.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw057_unknown_payload_fields_are_rejected` (PASSED).

## SW-058
Graceful stop test seeds active work and asserts explicit release. Live Windows foreground shutdown separately observed in lifecycle-windows.log.
Observed tests: `tests/test_sw003_leases.py::test_graceful_stop_releases_leases` (PASSED).

## SW-059
JSON message endpoints preserve accepted text. Original HTML helper still stripped edges; HTML fixtures and a browser test cover this additional path.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw059_json_message_exact_fidelity` (PASSED); `tests/test_runtime_v013.py::test_exact_form_message[/lab/form-post-message]` (PASSED).

## SW-060
Oversized HTML input is rejected rather than truncated. Browser-form line ending conventions still apply; service preserves received values.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw060_oversized_html_input_rejected_not_truncated` (PASSED).

## SW-061
Diagnostic character/UTF-8 byte counters checked on multilingual inputs; browser JSON test also checks encoded length.
Observed tests: `tests/test_sw017_to_sw061.py::test_sw061_unicode_counts_are_correct` (PASSED); `tests/test_runtime_v013.py::test_exact_form_message[/lab/form-post-message]` (PASSED).

## SW-062
Original manifest: 0/165 paths existed from the declared root, 165/165 matched the differently named source root. Final verifier checks exact extracted file set plus every digest.
Observed tests: `tests/test_release_layout.py::test_sw062_manifest_must_verify_from_extraction_root` (PASSED); `tests/test_release_layout.py::test_manifest_rejects_modified_and_unlisted_files` (PASSED).

## SW-063
Installer hardcoded 0.1.1; package reported 0.1.2. Current wrappers use version.py; the installer test deliberately changes that module in a disposable copy.
Observed tests: `tests/test_install_uninstall.py::test_version_read_from_canonical_module_even_if_changed` (PASSED); `tests/test_version.py::test_api_version_matches` (PASSED); `tests/test_version.py::test_html_footer_version_matches` (PASSED).

## SW-064
Original installer could mark/chmod preexisting trees. Current runtime and deployment share private directory and marker validation; foreign venv is refused.
Observed tests: `tests/test_install_uninstall.py::test_unowned_destination_blocks_install_before_venv_or_marker[empty]` (PASSED); `tests/test_install_uninstall.py::test_unmanaged_venv_is_not_adopted_or_removed[install]` (PASSED).

## SW-065
Mere samwise.db filename was accepted for purge. Current purge requires receipt, exact path confirmation and only recognized plain files.
Observed tests: `tests/test_install_uninstall.py::test_db_name_and_exact_confirmation_do_not_authorize_purge` (PASSED); `tests/test_install_uninstall.py::test_hardlinked_data_entry_and_copied_marker_do_not_authorize_purge` (PASSED).

## SW-066
Retry SQL lacked attempt fencing. Every active finish/retry requires the captured attempt as well as the live owner and state.
Observed tests: `tests/test_execution_v013.py::test_sw066_stale_same_owner_failure_preserves_next_attempt` (PASSED).

## SW-067
A stale execution could continue in a different state or attempt. Checkpoints require running state, exact owner/attempt and live lease; loss stops execution without authoring a terminal result.
Observed tests: `tests/test_execution_v013.py::test_sw067_checkpoint_requires_exact_live_running_attempt[attempts=attempts+1]` (PASSED).

## SW-068
Exhausted recovery did not recheck lease expiration at its write. Guarded recovery rechecks ownership, attempt and eligibility in the database, including after a peer commits renewal.
Observed tests: `tests/test_execution_v013.py::test_sw068_recovery_preserves_live_exhausted_own_attempt` (PASSED).

## SW-069
Heartbeat could renew expired or obsolete attempts. Renewal is restricted to live tracked attempts and scheduled below the lease duration.
Observed tests: `tests/test_execution_v013.py::test_sw069_sweeper_does_not_resurrect_expired_untracked_row` (PASSED).

## SW-070
Cancellation spanned separate writes and terminal outcomes could discard accepted intent. Cancellation, approval closure and outcome inspection use a writer transaction.
Observed tests: `tests/test_execution_v013.py::test_sw070_accepted_cancel_wins_final_outcome[completion]` (PASSED).

## SW-071
Decision validated payload and expiry outside the final writer transaction. The new path re-reads both rows and rechecks expiry at the decision write; refusal rolls back both.
Observed tests: `tests/test_execution_v013.py::test_sw071_decision_uses_final_locked_snapshot[expiry-approve]` (PASSED).

## SW-072
Literal substitution was not sufficient for systemd syntax. Explicit bounded unit path syntax; unsupported inputs refused and percent specifiers escaped. Windows renderer tests do not qualify Ubuntu service operation.
Observed tests: `tests/test_install_uninstall.py::test_unit_renderer_literal_paths_and_nonrecursive_substitution` (PASSED); `tests/test_install_uninstall.py::test_native_unit_syntax_without_installing_a_service` (SKIPPED).

## SW-073
Old installer touched its venv before validating data. Shared preflight now runs before creating the environment or invoking pip.
Observed tests: `tests/test_install_uninstall.py::test_unowned_destination_blocks_install_before_venv_or_marker[empty]` (PASSED); `tests/test_install_uninstall.py::test_missing_offline_wheelhouse_has_no_side_effects` (PASSED).

## SW-074
Packaged `install.sh` and `uninstall.sh` had CRLF line endings (confirmed by byte inspection of the published v0.1.3 archive: 6/6 and 5/5 lines), so Linux Bash read `pipefail\r`. Operator-reported Linux outcome for v0.1.3: 282 passed, 3 failed, 1 skipped; not re-executed here. Git Bash on Windows accepts the bytes, so the original suite passed on Windows (285 passed, 1 skipped). Repair: LF scripts, `.gitattributes`, a manifest-independent CR check in `tools/verify_release.py`, byte-level release tests, a real Bash parse/execute test, and rejection tests that assert the intended reason instead of any nonzero exit. See `RELEASE-0.1.4.md`.
Observed tests: `tests/test_release_layout.py::test_sw074_release_shell_bytes` (PASSED); `tests/test_release_layout.py::test_sw074_reject_even_correctly_checksummed_crlf_script[nested/setup.sh]` (PASSED); `tests/test_release_layout.py::test_sw074_gitattributes_assigns_platform_conventions` (PASSED); `tests/test_install_uninstall.py::test_sw074_bash_entrypoints_parse_and_execute` (PASSED on Windows Git Bash; cannot detect CR there). Negative control: `qualification/sw074-negative-control.log`.

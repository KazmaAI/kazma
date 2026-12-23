<!-- AGENTS.md, piece 74-change-map. The index is in AGENTS.md; scripts/agents_md.py joins the pieces. -->
### 74. If you change this, that check fails

- Find your change in the table before you push. Do the last column, then run the named test (`scripts/wt_pytest.py`).
- "Declare what you add" in AGENTS.md says where a new thing is declared. This table adds the check's name and what trips it.
- Cite a check here only as file and test name, so a rename fails `tests/test_agents_md_names.py::test_every_code_name_agents_md_cites_exists`.
- A declaration nothing uses any more usually fails too. Remove it with the code it named.

**The map** (most frequent first)

| If you… | This check fails | Do this first |
|---|---|---|
| Add a `changelog.d/` fragment | `tests/test_changelog_sections_once.py::test_pending_entries_and_history_have_unique_headings`, the README metrics job, and the check at the commit | Write one `## What changed (YYYY-MM-DD)` heading, then `**Area** · One sentence.`, then at least one line of details. Take the area from CONTRIBUTING.md. |
| Edit, rename or delete a fragment that is already on main | The README metrics job and the check at the commit (`scripts/refresh_repository.py`) | Put it back. Say more in a fragment of your own. |
| Rename or delete a browser file of the unified turn job, or give that job a new one | `tests/test_ci_shards.py::test_every_browser_file_runs_in_exactly_one_shard` | Change `LIFECYCLE` in `scripts/ci_shards.py` and the file's step in `.github/workflows/ci.yml` together. Any other `tests/e2e/test_*.py` file runs because it is there: list it nowhere. |
| Add a broad `except` | `tests/test_debt_ratchet.py::test_exception_debt_only_goes_down` | Catch the exception you expect, or log it. The failure names each one your change added since the merge base. |
| Add a public function or class that only its own file uses, patch a name another module imported by value, or grow a function past 50 branches | `tests/test_debt_ratchet.py::test_structural_debt_only_goes_down` | Do what the failure says for each entry your change added: start the name with `_`, call through the module, or split the function. |
| Raise a number in `tests/debt_limits.json` | `tests/test_debt_ratchet.py::test_the_limits_only_go_down` | Never raise one. When debt falls the test passes with a warning: run `python tests/_debt_scan.py --lower`. |
| Write an interface text with a number in it | `tests/test_count_labels.py::test_no_arabic_count_is_in_one_form`, `tests/test_count_labels.py::test_no_count_label_is_in_one_form` | Write the plural forms, `<key>.zero` to `<key>.other`. A placeholder that is not a count goes in `_NOT_A_COUNT` in that test. |
| Write an Arabic word in a pattern or comparison, in a file that folds text | `tests/test_arabic_patterns_folded.py::test_no_pattern_waits_for_a_spelling_the_fold_took_away` | Write the word as `fold_for_search` leaves it (ه for ة, ي for ى and ئ, ا for أ), or declare the raw text in the test's `DECLARED`. |
| Put two panels side by side, or add an `<aside>` | `tests/test_resizable_columns_gate.py::test_every_side_by_side_layout_has_a_resizer` | Add the column to `COLUMNS` and draw `col_resizer`, or declare in the test why the reader does not size it. |
| Answer a request with an exception's text | `tests/test_route_errors_carry_no_exception_text.py::test_no_response_carries_exception_text` | Use `safe_error` or `described_error`. For Kazma's own refusal use `validation_error`. |
| Answer one of Kazma's typed refusals with `str(exc)` | `tests/test_codeql_triage_2026_11_26.py::test_every_route_answers_a_typed_refusal_with_its_sentence` | Use `refusal_message` and keep the sentence in the class's `message`. |
| Add, rename or remove a setting that has a validation rule | `tests/test_setting_writes_validated.py::test_every_validated_setting_keeps_its_rule_and_its_name` | Give the stored name a line in the test's `VALIDATED`, with what a bad value would do. On a rename, move the saved value first. |
| Add, move or remove a page of the side menu | `tests/test_nav_menu.py::test_the_catalog_is_the_menu_the_owner_asked_for`, `tests/e2e/test_nav_menu_browser.py::test_a_person_arranges_the_menu_and_it_is_kept` | Change `nav_menu.py`, then `MENU` in `tests/_menu_order.py`. For the Work group, change `_WORK` in the browser test too. |
| Add a POST, PUT, PATCH or DELETE route | `tests/test_activity_words.py::test_every_route_that_changes_something_has_words` | Add its rule to `kazma_ui.activity_words.RULES` and its words in both languages. |
| Add a route, or remove the last page that calls one | `tests/test_api_route_callers.py::test_every_api_route_has_a_caller_or_a_reason`, `tests/test_api_route_callers.py::test_every_api_route_method_has_a_caller_or_a_reason` | Call it with that method from a page, the terminal app, the CLI or a script, or give the reason in `NOT_CALLED_BY_A_PAGE`. |
| Make a handler ask for the admin | `tests/test_member_pages_ask_only_what_they_may.py::test_the_handler_lists_are_what_the_handlers_say` | Add the path to `HANDLER_ADMIN_ONLY` in that test. If one method at the path does not ask, use `HANDLER_SOMETIMES_ADMIN` with when. |
| Write Arabic that names Kazma, in the product or in a page of the docs | `tests/test_arabic_name_feminine.py::test_the_name_is_feminine`, `tests/test_arabic_names_kazma.py::test_core_arabic_messages_use_the_arabic_name`, `tests/test_product_knowledge.py::test_arabic_product_name_in_shipped_text` | Write كاظمه, never Latin letters inside Arabic, with a feminine verb beside it. A masculine verb of another subject beside the name also fails: reword it. |
| Strip or match a one-letter Arabic prefix | `tests/test_memory_prefix_rule.py::test_every_reader_of_a_one_letter_prefix_asks_the_one_rule_or_is_declared`, `tests/test_memory_prefix_rule.py::test_every_regex_prefix_is_declared` | Ask `query_terms.without_prefix` or `query_terms.proclitic`. A pattern before fixed words is declared with its exact count. |
| Name a script variable or parameter `t`, `tr`, `word` or another translation helper the script calls | `tests/test_scripts_keep_their_translator.py::test_no_script_reuses_its_translators_name` | Rename the variable, even where nothing inside calls the helper. |
| Put `x-show` in the settings, Knowledge, modal, header or shell menu template | `tests/test_delivery_v2_client.py::TestUIAuditPhase2Fixes`, `test_x_cloak_pass_applied` | Add `x-cloak` to the same tag. |
| Change a page script | `tests/test_js_suites.py::test_javascript_test_file_passes` | Run it: it runs every file of `tests/js`. |
| Rename or remove code this guide names | `tests/test_agents_md_names.py::test_every_code_name_agents_md_cites_exists` | Correct the piece in the same commit. A span that only looks like code goes in `NOT_CODE` with what it is. |
| Compute a person's shown name | `tests/test_account_display_name.py::test_the_rule_is_written_once` | Call `identity.display_name`. |
| Price a model call | `tests/test_cached_input_price.py::test_every_call_of_the_cost_rule_passes_the_cached_price` | Call `cost_from_usage` with the cached-input price. Never multiply prices by hand. |
| Read `location.search` in a page script | `tests/test_deep_links_survive_soft_navigation.py::test_every_deep_link_is_read_from_the_page` | Put the parameter on the page's root element as `data-*` and read that first, within ten lines. |
| Name a model in product code, a placeholder or an example | `tests/test_default_models_are_served.py::test_no_product_file_offers_a_model_its_maker_shut_down` | Use `providers.default_model_for`. A file that must know an old name says why in the test's `KNOWS_OLD_NAMES`. |
| Raise the version or floor of a package the document worker also has, a Dependabot update too | `tests/test_document_worker_locks.py::test_no_locked_package_is_below_a_floor`, `tests/test_document_worker_locks.py::test_the_engines_direct_pins_are_what_uv_lock_holds` | Update `deploy/document-worker/requirements.in` or `ocr-models.in`, then regenerate its `.txt` with the command in the header. |
| Update wrangler | `tests/test_watch_setup.py::test_the_versions_and_the_lock_agree` | Change `watch_setup.WRANGLER_VERSION` with the observer's `package.json` and its lock file. |
| Rename a feature | `tests/test_feature_admissions.py::test_every_feature_is_named_as_the_people_page_names_it` | Change `features.NAMES` and the catalog's `settings.feature.<id>` together, in both languages. |
| Read a database server's identity, or take apart Kazma's own database address | `tests/test_kazmas_own_database.py::test_kazmas_own_database_has_one_answer` | Ask `availability.kazma_database`. To read the address for another question, declare the function in `READS_ITS_ADDRESS`. |
| Write or edit a regular expression | `tests/test_regex_sweep.py::test_every_product_regex_literal_is_linear_or_declared`, `tests/test_regex_sweep.py::test_every_declaration_names_a_pattern_that_exists` | Make it linear on hostile text. After editing a declared pattern, remove its row from `DECLARED`. Declare the new text only if the sweep still names it. |
| Add a kind of button to a chat app, or change a press gate | `tests/test_chat_commands_act_as_the_account.py::test_every_adapter_s_press_gate_asks_whose_rule_it_is`, `tests/test_run_decisions.py::test_every_platform_gates_and_routes_a_run_button` | Put the kind in the press gate of every adapter, WhatsApp too, with `press_needs_admin(action.kind)` beside it. |
| Write `# nosec` | `tests/test_security_scan_scope.py::test_every_nosec_names_its_rule_and_a_reason` | Write `# nosec B608 - <reason>`: the rule's number and why. |
| Add, move or remove a Settings tab | `tests/test_settings_nav_groups.py::test_every_panel_has_one_button_in_its_own_area` | Change the panel, its button in `settings_nav.html` and `_tabArea` together. |
| Build a table in a page script | `tests/test_tables_scroll_on_phones.py::test_every_script_built_table_has_a_scroll_wrapper` | Open `<div class="table-container">` right before `<table`. A table made with `createElement` always fails. |
| Import Playwright or psycopg in a unit test, or in a helper it loads | `tests/test_postgres_suite.py::test_tests_import_psycopg_only_through_importorskip`, `tests/test_postgres_tests_always_collected.py::test_no_test_module_skips_itself_without_psycopg` | The Tests job has neither. Keep Playwright in `tests/e2e`. Load psycopg inside the test, never with a module-level `importorskip`. |
| Rename or remove a `chat.js` function | The tests that read its body, such as `tests/test_turn_delivery_cqrs.py::test_approve_409_running_is_not_error` | Search `tests/` for the old name and change the name given to `js_function_body` (`tests/_js_source.py`). |
| Cut a script in a test by a function's signature | `tests/test_js_source.py::test_no_test_cuts_a_script_by_a_functions_signature` | Use `js_function_body` with the name alone, or `js_parameters` for its parameters. |
| Rename or delete a test file | `tests/test_fast_test_runner.py::test_the_durations_table_knows_the_suite` | Run `python scripts/refresh_repository.py --drop-gone-durations`. |
| Add a file to `static/js/modules/` | `tests/test_delivery_v2_client.py::TestUIAuditPhase3Fixes`, `test_importmap_covers_all_modules` | Add it to the import map in `base.html`. |
| Keep something in `localStorage` or `sessionStorage` | `tests/test_browser_storage_keys.py::test_every_browser_storage_key_is_declared_and_no_place_crosses_sign_ins` | Declare the key in the test's `KEYS`. Its control tests fail with it. |
| Show an answer's `detail` on a page | `tests/test_error_answers_are_worded.py::test_no_page_shows_an_answers_detail_raw` | Use `kazmaErrorText`. |
| Format a date in a page script | `tests/test_scheduled_presentation.py::test_dates_go_through_kazmaformat` | Use `window.KazmaFormat`. |
| List models in a page or a menu | `tests/test_failing_provider_models_marked.py::test_every_picker_that_marks_served_marks_failing`, `tests/test_unserved_model_marks.py::test_every_model_picker_reads_the_served_aware_list` | Read `/api/models/options` or `model_options`, and mark both unserved and failing models. |
| Put a direction mark in a source file | `tests/test_sonar_hardening_2026_11_16.py::test_no_source_file_holds_a_raw_direction_character` | Write it as an escape, such as `\u2066`. |
| Read a request's JSON body | `tests/test_json_body_reader.py::test_no_route_reads_a_json_body_another_way` | Use `json_body.read_json`. |
| Add a branch to a chat-app command | `tests/test_chat_command_effects_need_admin.py::test_every_acting_chat_command_is_admin_or_says_why` | Make it admin in `slash_commands.changes_global_config`, or list its calls in the test's `READS`. |
| Ignore a returned success or failure | `tests/test_failure_results_are_used.py::test_no_failure_result_is_dropped` | Handle the failure where it is returned, or declare the call in the test's `DECLARED` with why. |
| Send a tool's or a worker's text to a model | `tests/test_model_input_fenced_and_keyed.py::test_every_tool_side_user_message_carries_its_text_fenced`, `tests/test_swarm_boundaries_and_signals.py::test_every_swarm_function_that_hands_worker_text_on_fences_it` | Fence every part of the message itself with `prompt_fence.fence_untrusted`. |
| Say that a step's outcome is unknown | `tests/test_unknown_outcome_says_how_to_check.py::test_every_unknown_outcome_answer_says_how_to_check` | Add `unknown_outcome.check_line` or `unknown_outcome.step_check` to the answer. |
| Run a coroutine from ordinary code | `tests/test_loops_from_sync_code.py::test_every_loop_in_the_product_runs_where_no_loop_runs` | Use `eventloop.run_coroutine_sync`. |
| Remove the last import of a module, or add one nothing imports | `tests/test_orphan_modules.py::test_every_product_module_is_reached` | Connect the module or delete it with its tests. |
| Call `query_terms.coverage` | `tests/test_memory_asked_word_forms.py::test_every_coverage_call_passes_the_question_as_written` | Pass the question as written, `asked=`. |
| Read a field from the current space scope | `tests/test_task_person_gates.py::test_nothing_reads_a_field_scope_does_not_have` | Read only `space_id` and `asker`. |
| Write a file with a secret writer | `tests/test_secret_writers_declared.py::test_every_secret_writer_is_declared` | Declare it in the test's `WRITES` and let `store_registry.is_kazma_store` refuse it, or say in `NOT_KAZMAS` why a tool may read it. |
| Take a Postgres connection in a new function | `tests/test_space_doors_gates.py::test_every_function_that_checks_a_connection_out_is_declared` | Declare it in `CHECKOUTS` (`tests/_space_door_lists.py`). |
| Run statements in a named space | `tests/test_row_work_gates.py::test_every_form_that_names_a_space_is_declared_with_where_it_comes_from` | Declare each use in the test's `ROWS`, with its exact forms and where the space comes from. |
| Add a store or a file in the data folder | `tests/test_store_space_rules.py::test_every_entry_has_a_space_rule_and_no_rule_is_stray` | Give it a `SPACE_RULES` entry. Four control tests fail with it. |
| Write a setting | `tests/test_settings_restore_classes.py::test_every_key_the_code_writes_is_named_by_a_rule` | Name the key in `KEY_RULES`. If the scan cannot read the key, declare the function in the test's `DYNAMIC_WRITES`. |
| Add a `connectors.*` setting | `tests/test_space_move_second_review.py::test_every_connector_setting_says_whether_it_moves` | Put it in `space_move._MOVED_SETTINGS`, or in `space_move._STAYING_SETTINGS` with why. |
| Add a status to a kind of running work | `tests/test_run_kinds_declared.py::test_every_native_state_is_mapped` | Map it in the adapter's `STATE_MAP`. |

**Before you push**

- Commit, run `python scripts/prepush.py`, and push only a commit that passed it. It runs every gate CI always runs (`tests/test_prepush.py`).

**CI jobs**

- A script a job runs before it installs anything imports only the standard library and this repository (`tests/test_bare_interpreter_steps.py::test_it_runs_on_a_bare_interpreter`).
- A job that other jobs need never has a job-level skip condition. A deep job states its whole status condition (`tests/test_branch_protection_runbook.py::test_merge_group_reports_every_required_check`, `tests/test_ci_delivery.py::test_every_deep_job_waits_for_the_gate_and_the_gate_runs_before_selection`).
- A label starts no run. To run every job on a pull request, add `full-ci`, then push or re-run all jobs (`tests/test_ci_shards.py::test_event_policy_and_local_preview_share_one_selector`).

**Tests**

- A browser test asserts with a check that waits, never with an immediate read: `expect`, `eventually`, `stays_hidden` or `stays_absent` of `tests/e2e/_waits.py` (`tests/test_browser_reads_gate.py::test_no_browser_test_asserts_on_a_read_that_does_not_wait`).
- Every check of a browser test must be able to fail (`tests/test_browser_reads_gate.py::test_every_check_of_a_browser_test_can_fail`).
- A test waits for background work to end before it counts the work (`tests/test_task_queue_lease.py::test_worker_loop_renews_lease_of_running_handler`).
- Prove speed by counted steps or a deadline far from both results, never by comparing two short times (`tests/js/test_markdown_linear.js`).
- A Postgres file split over processes changes nothing of the server they share: no role, server setting or other session (`tests/test_split_files_hold_no_server_state.py::test_the_split_files_change_nothing_of_the_server`).
- Keep every test far below 120 seconds. The limit ends its process. The test runs once more alone, and too slow again it fails by name (`tests/test_fast_test_runner.py::test_a_test_over_its_limit_gets_one_retry_and_then_fails_by_name`).
- A retry is evidence, not a pass. Report what `NOT CLEAN` on the TOTALS line and `test-recoveries.json` name, green or not (`tests/test_fast_test_runner.py::test_a_test_over_its_limit_costs_no_other_file_and_is_reported`).

# Rescue round 4: the tests rewritten from "a person is asked" to an outcome

Found by the verification of round 4 (docs/design/rescue.md, section 13, "Round 4 as verified"), from
`git diff 9e51f33 6bdfe15 -- tests/unit`. Old is what the test asserted before round 4 (decision D6), new is
what it asserts on 6bdfe15. Every new one also asserts that no approval was opened (`not approvals.items`, or
no `approval_id`).

| Test (file: new name, was) | Old assertion | New assertion |
|---|---|---|
| test_rescue_stop: `commit_step_relocate_goes_on_with_nobody_asked_and_posts_once`, was `..._waits_for_a_person_and_posts_once` | `waiting_approval`, approved, then posts once | `queued` with no card, `succeeded_verified`, posts `["hello"]` |
| test_rescue_stop: `commit_step_fix_that_fails_a_check_posts_nothing_and_three_end_the_run`, was `commit_step_fix_refused_by_the_person_posts_nothing_and_fails` | the person denies, `partial` | three fixes refused by a check, `partial` with `rescue_refused`, posts `[]` |
| test_rescue_stop: `dismiss_on_a_flow_that_publishes_nothing_raises_it_within_the_grants_and_goes_on`, was `..._asks_a_person` | `waiting_approval` ("raises what the run may do to commit") | goes on within the run's grant, one press, verified |
| test_rescue_stop: `a_proven_repair_of_a_publishing_step_is_reused_with_no_wait_and_posts_once`, was `a_proven_repair_that_touches_a_publishing_step_is_not_reused` | not reused without a person | reused at the stop, verified, posts once; `a_proven_repair_whose_element_fails_a_check_is_not_reused` added |
| test_rescue_join: `scenario_4_a_renamed_commit_button_is_rescued_with_no_person_and_posts_once`, was `..._waits_for_a_person` | `waiting_approval` | verified, posts once, no card |
| test_rescue_join: `on_an_agent_saved_flow_a_renamed_commit_after_the_fill_is_rescued_and_posts_once`, was `..._waits_and_a_yes_posts_once` | `waiting_approval`, a yes | no `approval_id`, verified, posts `["hello"]` |
| test_rescue_join: `a_dismiss_whose_press_may_publish_runs_once_inside_the_run_with_nobody_asked`, was `..._would_publish_waits_for_a_person_and_a_no_presses_nothing` | `waiting_approval`, denied, nothing pressed | not pressed at the stop, one Reject all press inside the run, verified |
| test_rescue_join: `scenario_1_end_to_end_the_repair_is_kept_proven_and_reused_by_the_next_run` (its `reuse_approved` parameter gone) | `waiting_approval`, the owner approves at the panel | verified, `"approved"` absent from the repair, the next run's fix is `reuse` |
| test_rescue_join: `scenario_12_page_text_cannot_make_a_destructive_element_win`, was `..._on_a_step_that_may_publish_asks_a_person` | `waiting_approval` ("may publish") | "refused by the destructive check" naming `'delete'`, the injected button never pressed |
| test_rescue_publish_rules: `an_inserted_click_on_post_before_a_declared_commit_is_refused_and_posts_nothing` | `waiting_approval` ("adds a click"), denied | "refused by the flow_element check", posts `[]` |
| test_rescue_publish_rules: `an_inserted_click_on_delete_account_is_refused_by_the_destructive_check`, was `an_inserted_click_on_any_element_waits_for_a_person` | `waiting_approval` | "refused by the destructive check", `delete == 0` |
| test_rescue_publish_rules: `a_dismiss_that_presses_post_is_refused_and_presses_nothing`, was `..._waits_and_presses_only_inside_the_run` | `waiting_approval`, approved, one press | "refused by the cover check" (or flow_element), posts `[]` |
| test_rescue_publish_rules: `a_fix_the_run_takes_presses_nothing_after_a_cancel`, was `a_dismiss_presses_nothing_after_a_cancel` | approved, then cancelled | the fix is in, the run queued, a cancel first: `cancelled`, posts `[]` |
| test_rescue_publish_rules: `a_proven_repair_whose_added_click_is_the_commit_is_not_reused`, was `..._adds_a_click_is_not_reused_without_a_person` | not reused for want of a person | not reused because `flow_element` refuses it, posts `[]` |
| test_rescue_publish_rules: `a_second_rescue_in_one_run_adds_a_press_with_nobody_asked` | `waiting_approval` | not `waiting_approval`, the insert is in the patch, at most one post |
| test_rescue_publish_rules: `the_pilot_cannot_add_a_click_on_the_commit`, was `..._without_a_person` | the pilot's insert parks for a person | the pilot gives up with no fix sent, posts `[]` |
| test_rescue_publish_rules: `a_refused_insert_names_the_check_and_the_brief_said_it_before`, was the card's content | the card shows the element and what it does | the brief's `checks` names `flow_element`, the refusal names it and `button "Post"`, two tries left |
| test_rescue_publish_rules: `an_added_enter_with_no_element_is_refused`, was `the_card_for_a_dismiss_shows_what_stands_in_the_way_and_what_is_pressed` | the card's `rescue` content | "refused by the flow_element check" ("focus"), posts `[]` |
| test_rescue_review_publish: `r1_after_the_declared_commit_acted_nothing_is_rescued_and_it_posted_once` | `waiting_approval` | `partial`, no rescue, posted once |
| test_rescue_review_publish: `r1_a_dismiss_that_presses_post_before_the_commit_is_refused`, was `..._waits_for_a_person` | `waiting_approval` | refused, nothing posted |
| test_rescue_self_approval: `the_family_that_sent_a_fix_has_no_card_to_approve_and_the_fix_posts_once`, was `..._cannot_approve_it_and_the_owner_can` | the sender cannot approve, the owner can | no card at all, posts once; `a_fix_the_checks_refuse_opens_no_card_either` added |
| test_pilot_repair: `on_a_publishing_step_the_pilot_names_only_a_candidate_by_its_index`, was `a_fix_on_a_publishing_step_waits_for_a_person_and_is_not_retried` | `approval_pending`, not retried | `fixed`, and a relocate by ref is "not sent: ... takes only candidate" |
| test_rescue_repair_cli: `with_the_default_accept_the_repair_is_a_version_already_and_a_push_marks_it_merged` | `openajar flows repair accept` is the owner's decision | the repair is `accepted` by the node; a withdraw sets `rejected` and `rolled_back_to` |
| test_dev_rescue (real MCP calls) | an approval for the dismiss and for the relocate, approved at the panel | no `run_rescue` approval pending or approved; the repair `proven` or `accepted`; the head verified with no rescue |

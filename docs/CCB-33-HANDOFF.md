# CCB-33 handoff — 13 December 2026

The owner stopped this work at 15:00 AEDT. The goal and attended attempt loop are paused. The [automation checkpoint branch](https://github.com/adambtaylor/culture-cabinet-automation/tree/codex/ccb33-handoff-20261213) contains the code, including unfinished local edits. The automation repository is private. Authenticate to GitHub as a collaborator before opening it.

## What to deliver

Demonstrate one real, supervised CCB-33 ticket through the existing universal Culture Cabinet n8n workflow. Preserve one claim, one W5 author run, one draft PR, one independent R2 verdict written back to the same Plane issue, and a stop before remediation, merge, or Done. Keep the recurring scheduler and the wider queue closed. The approved sequence for this ticket starts W5 → R2. The later F3 and R1 steps are outside the demo.

## State at the stop

- The saved n8n draft is inactive. It has 180 nodes, no Code nodes, 240 connections, 18 existing credential bindings, and six Wait nodes. The same workflow was edited in place.
- The Code-node failure is resolved. The installed n8n 2.48.7 configuration excludes that node type, so the workflow uses built-in If, Set, and Stop-and-Error nodes.
- Native signed-in diagnostic executions 8410–8416 reached the real W5 intake HTTP request. The final attempt was **8416 at 15:00 AEDT**. It failed after 737 ms at “W5 read next durable reservation” because the receiver at `http://127.0.0.1:5681/v1/intake/next` refused the connection. No ticket claim, worker dispatch, draft PR, or Plane verdict was verified. The Mac operator confirmed the quarter-hour loop was stopped.
- The existing receiver’s last operational check found the predecessor masked and inactive. The corrected receiver’s isolated startup is still open. The stopped guest experiments and the continued live connection refusal are separate evidence.
- An editor run is native n8n mode `manual`, suitable for diagnostics. The proposed one-ticket route uses an authenticated production webhook in a reviewed version of the same workflow, with one webhook root and zero schedules. An isolated native n8n test confirmed a correct header creates one attributable open `webhook` execution and a wrong header creates none. The end-to-end one-ticket run remains outstanding.

## Connect from outside Codex

1. Sign into GitHub as an authorized collaborator. Check out the checkpoint branch.
   ```sh
   gh repo clone adambtaylor/culture-cabinet-automation
   cd culture-cabinet-automation
   git switch --track origin/codex/ccb33-handoff-20261213
   ```
   The product code lives in `adambtaylor/culture-cabinet`. Scheduler, receiver, installer, and publication changes live in the automation repo.
2. Connect to **Omarchy** using the existing `ssh omarchy` profile as the authorized desktop/service user. If the alias is missing, obtain the existing host address and access from the environment owner. Use that user’s systemd session. The receiver is loopback-only. Safe readbacks from Omarchy are:
   ```sh
   systemctl --user status culture-cabinet-n8n.service --no-pager
   systemctl --user status culture-cabinet-ticket-router.service --no-pager
   curl --max-time 5 http://127.0.0.1:5681/healthz
   ```
   A healthy closed receiver must return an attributable identity-bound response with admission closed. A refused connection reproduces the 15:00 boundary. The masked predecessor was an intentional rollback state. Use the supported installer and reviewed binding when later authorized to start a corrected receiver.
3. Connect to **n8n** in the owner’s signed-in browser. The existing Mac session used `http://localhost:57200`. On Omarchy the configured listener was `127.0.0.1:5678`. From another authorized workstation, reuse the existing tunnel or use `ssh -N -L 57200:127.0.0.1:5678 omarchy` after verifying that remote listener. Locate **Culture Cabinet asynchronous slot scheduler** and open Executions. The private handoff gives the exact editor and run. User-owned browser sign-in and MFA stay in the browser. For API reads use the registered `build-readback` bridge and purpose-bound Secret Service credential.
4. Connect to **Plane** using the owner’s existing signed-in Culture Cabinet workspace and search **CCB-33**. Confirm the issue and project against the protected receiver registration before any write. From Omarchy, the authorized API path uses the existing project-scoped Plane adapter, registered publication binding, and existing service-user key store. See `route/PROTECTED-HOST-BINDING.md`, `router/plane_scope.py`, `router/plane_start.py`, and `router/plane_selected_writer.py`. Ask the owner for the workspace link only if it is unavailable in the authorized session or registration. Never put credentials into chat, Markdown, shell arguments, or Git. Preserve the issue in a nonterminal state and use the registered exact-issue comment readback when the supervised path is approved.

## Resume in this order

1. Restore an identity-bound **closed receiver health result**. Finish the real Codex app-server startup probe in the guest using normal transport and the pinned binary. Then finish the scoped receiver test on the resulting environment. The prior isolated guest needed the correctly scoped synthetic receiver keyring item and the normal Codex binary. The last recorded real proxy probe ended with `CODEX_APPSERVER_CHANNEL_CLOSED`; another fixture stopped before installer or receiver entry.
2. Finish the **read-only inactive-draft attestation**. Compare the independently reviewed scheduler target and protected overlay with both the current and exact stored n8n version. Use the publication lock, permit only the reviewed name/type-based internal node-ID mapping, and validate all six separately pinned Wait pairs. Reread current unchanged before sealing. Pass the actual emitted receipt to the strict installer reader. Preserve the historical receipt for the previous version. See `route/n8n_publication_operator.py`, `route/test_n8n_inactive_draft_attestation.py` and `router_installer.py`.
3. Finish the **one-shot supervised caller** in a disposable normal-caller test. Prove correct W5 settlement → same-claim R2 intake and start after restart. Prove malformed request bodies produce zero release/authority changes before any lookup, and that a retained same-ticket reservation owned by another claim cannot be reoffered. Deliver the release twice concurrently and once after restart. Only the bound execution may use its claim. See `route/pilot_receiver_release.py`, `route/one_shot_webhook.py`, `route/intake_admission.py`, `route/journal.py`, and `route/test_supervised_verdict_binding.py`.
4. Prove the **first-verdict stop** across the real host injection. Persist supervised ownership before any port call. If authentication fails and the resolver later disappears, replay must hold. Persist any acknowledged Plane comment UUID and enforce it inside the locked acknowledgment transaction. Test both accepted and rejected verdicts plus BLOCKED, duplicate delivery, stale competing readback, and lost acknowledgment. Then verify one exact-issue comment and zero F3, R1, Done or merge effects. See `route/protected_receiver_runner.py`, `route/receiver_runtime.py`, `route/review_stage_advancer.py`, and `route/supervised_verdict.py`.
5. Obtain independent review of the assembled snapshot and the normal caller. Run a single changed, signed-in W5 diagnostic after receiver health and registration pass. Capture the actual execution ID, start timestamp, first node result, and any claim readback. Execute the one-ticket path only within its verified scope and current authorization. Reconcile an ambiguous result through readback before any repeat.

The snapshot integrates previously separate work in progress. It has a Git diff check. End-to-end tests were intentionally left for the next session. Treat any prior component test result as evidence for that original commit only.

## Exact runtime references

The [private operations handoff](https://github.com/adambtaylor/culture-cabinet-automation/blob/codex/ccb33-handoff-20261213/docs/CCB-33-HANDOFF.md) includes exact workflow, issue, saved-version and evidence identifiers. The product repository is public. The authorized operator’s GitHub and Omarchy access is required for the protected artifacts, and existing browser sign-in or service credentials are required for each service.

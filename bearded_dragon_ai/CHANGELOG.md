## 1.12.55 — Loose-ends sweep: shipped defaults scrubbed, stale wording corrected

Owner pick 2026-10-27 (audit item #4), under the owner's public-defaults rule stated the same day: a fresh install must show NONE of the owner's information — shipped defaults are blank/generic, and what a user enters is saved on their own Home Assistant only. This build enforces the shipped-defaults side. Defaults only affect fresh installs: existing installs keep their saved settings untouched (the Supervisor never rewrites a saved options file on update), so nobody's working camera setup changes.

What was scrubbed:
1. The camera-address default. Both variants' config.yaml defaulted `snapshot_url` to the owner's LAN address, go2rtc port and camera name (`http://10.0.0.3:1984/api/frame.jpeg?src=spikecam`) in a public repo. It is now blank (`""`, schema unchanged) in bearded_dragon_ai/config.yaml and bearded_dragon_ai_gpu/config.yaml, and the same real address is gone from the in-code defaults that back it: app/config.py DEFAULTS in both variants, app/http_jpeg_source.py's DEFAULT_SNAPSHOT_URL in both variants (now `""`; nothing falls back to it as a source), and the example URL inside config.py's snapshot_url error message (now a clearly marked `camera-host.example` placeholder). A full scan of both add-ons' config options, app default values and docs for private/LAN IPs, owner hostnames/names, personal URLs, usernames, MQTT hosts and entity ids found no other shipped default carrying the owner's information — camera_entity, live_stream_url, mqtt_*, notify_service and the Kaggle username already shipped blank. Behaviour with a blank URL was checked and is unchanged and plain: selecting http_jpeg mode with no snapshot_url refuses with a ConfigError ("snapshot_url is required when source_mode is 'http_jpeg' …"), the worker reports "no snapshot URL set" as a camera failure, and nothing falls back to another camera/source or crashes.
2. Honest wording. Both variants' config descriptions no longer claim "Local only, no cloud, no subscriptions." They now say detection and monitoring run locally, the optional Learn feature (off by default) sends the user's answered lesson photos to Kaggle for training only when enabled, models are downloaded from GitHub releases, and there are no subscriptions. (README.md was checked and never carried the blanket claim; this add-on ships no translations files.)
3. Three stale in-code claims from the audit, corrected in both variants: app/webui.py's header no longer claims "exactly THREE" POST routes (there are roughly three dozen now; the header names the route families and says the do_POST dispatch is the authoritative list, stating no count); the Dockerfile footer no longer claims "no server of any kind — outbound only" (the panel's HTTP server exists; it is reachable only through Home Assistant's authenticated Ingress proxy, there are no published host ports, and every other connection is outbound); requirements.txt no longer claims kaggle is absent from the armv7 set or that armv7 is an unsupported arch (kaggle IS in requirements-armv7.txt since v1.12.9, and armv7 IS a declared arch running the NCNN engine).

Tests: new TestShippedDefaultsAreGeneric in tests/test_packaging.py (mirrored in the GPU variant's copy) scans BOTH config.yaml files' option defaults for private-range IPs, non-example URL hosts and owner identifiers, and pins snapshot_url blank in both config.yaml files, both config.py DEFAULTS and both DEFAULT_SNAPSHOT_URL constants, so the liability cannot creep back silently. The tests that pinned the old real-address default were updated to the new blank default; a new test pins that http_jpeg with no URL at all is refused; the RTSP-audio/http_jpeg config tests now pass their fixture URL explicitly instead of relying on the shipped default.

GPU variant note: bearded_dragon_ai_gpu received the same defaults scrub and wording corrections ONLY — its version is deliberately NOT bumped (it stays at 1.12.52, the other line's lagging variant), so nobody wonders why its version did not move with this entry.

Unchanged: detection, model, thresholds, Teach, Zones, Learn/Kaggle behaviour, MQTT, panel routes. No new config options. Not verified here: a real fresh Supervisor install showing the blank field, or a real http_jpeg refusal on the owner's HA.

## 1.12.54 — Dataset bootstrap in the app: no PC seeding or migration steps

Owner assignment 2026-10-27 ~00:16 NDT ("you're going to do the work. The other AI [is] not"), with the trigger refined by the owner ~00:18: "That's when you put in your login" — the dataset setup happens when the Kaggle login goes in. Until now the Learn cycle refused a missing dataset ("seed the dataset first (PC route)") and refused an old-format dataset (dragon + heating_lamp) until it was migrated with the PC tool in tools/bootstrap_migration. Both PC steps are gone: the add-on bootstraps its own cumulative Kaggle dataset.

What was built (base v1.12.53, 3a399245):
1. One bootstrap, two triggers (app/kaggle_cycle.py `ensure_dataset_ready`). It downloads the current dataset and acts on what it finds: current class registry (bearded_dragon, rock, stick, basket, cinder_block, dish) → nothing to do. Old registry (bearded_dragon, heating_lamp) → migrated in the app: class-1 heating_lamp label lines stripped, dragon lines untouched (class 0 in both registries), exactly as the PC migration tool defines; a picture left with no labels is left out of the migrated tree entirely — never kept as an empty-label negative, because a lamp-only annotation cannot prove nothing taught is in the frame (the emptied pictures stay in the previous dataset version; nothing is deleted on Kaggle). No dataset at all → created from the app and seeded with the packaged lessons. A dataset that exists but holds no pictures and no readable data.yaml — the empty shell an interrupted create can leave behind — is recognised and seeded on the next run instead of being mistaken for a usable dataset. A class list that is neither registry, or an old-format tree with an unexpected class id or malformed label, is refused plainly: nothing is trained on and nothing is guessed.
2. Privacy still set at creation, still fail-closed. The CLI creates the dataset private (no -u flag, the standing rule), and the new dataset's is_private is verified through the existing check before the run relies on it; if privacy cannot be verified, the run refuses ("the new dataset could not be verified private — refusing to use it until its privacy can be confirmed") and trains nothing.
3. Sign-in trigger (app/webui.py). A successful Kaggle sign-in in the panel runs the same bootstrap right then (background thread; the real CLI runner; the just-typed key, exactly like Test login) and records the outcome in learn state, shown in the panel Learn section in plain words ("Training dataset created from the app and seeded with your packaged lessons — no PC step needed." / "Training dataset migrated to the current classes from the app (N heating-lamp labels removed, M lamp-only pictures left out)." / "Training dataset is ready"). Sign-in itself never fails because the bootstrap failed: the login still succeeds and the failure is recorded with its reason ("Dataset check failed — … Your sign-in still worked; the check runs again at the next retrain."). If no lessons are packaged yet, the record says the dataset will be created automatically once lessons are packaged. The lessons package is staged only when the dataset actually needs seeding — a current or old-format dataset never touches the lessons watermark.
4. Cycle backstop (app/kaggle_cycle.py `sync_cumulative_dataset` / `run_train_cycle`). Every retrain cycle — manual or nightly — runs the same bootstrap first, so sign-ins made before this version, and any sign-in-time attempt that failed or was cut short by the restart a sign-in triggers, are picked up by the next cycle. The cycle's own version step uploads the migrated tree together with the new lessons. When a run did create or migrate the dataset, the cycle result, the last-cycle record, and the nightly morning record (app/main.py) name it in plain words ("Seeded the training dataset from the app — no PC step needed" / "Migrated the training dataset to the current classes from the app (…)").
5. Detector load failure fixed at the root (app/detector.py; owner decision 2026-10-27 ~01:08 NDT: "Fix that test first, then push"). Constructing the ONNX detector from a model file the runtime cannot load — corrupt, truncated, or not an ONNX file at all — raised the runtime's raw load error (InvalidProtobuf) straight out of make_detector instead of degrading; only a missing file or a missing onnxruntime fell back. Session creation is now wrapped exactly like the import and the provider probe already were: a load failure becomes DetectorUnavailable, so make_detector degrades to the honest motion fallback and records the reason in the provenance — a corrupt model on a live install now behaves like a missing one. This resolves the long-standing environment-dependent suite error at the root: tests.test_review_coverage's test_no_onnxruntime_is_motion_never_gpu assumed the ambient environment had no onnxruntime and errored wherever it was installed; the test now simulates the runtime's absence (sys.modules block) with its assertions unchanged, and a new regression test covers a garbage-bytes model file degrading to motion with the real runtime installed. The NCNN path was checked and has no identical hole: its load failures are return codes, already converted to DetectorUnavailable.

Safety rules, unchanged: the promotion gate is untouched (FAIL / NEEDS_HUMAN_REVIEW never installs; non-regression thresholds as before); Kaggle key only in Supervisor options, temp kaggle.json (0600) at run time, scrubbed from output, never in state, records, or logs; never train on unanswered/uncertain frames; "yes" lessons queue for re-boxing and never count; training uses old + new data together, Kaggle GPU only; nightly gating (learn_enabled / sign-in / learn_auto_promote) untouched; no new config options. Publish path untouched; the only detection-path change is item 5 above. The GPU variant (bearded_dragon_ai_gpu) is not changed by this build.

Not verified here: real Supervisor install, a real sign-in or cycle against the owner's live Kaggle account and dataset (all Kaggle behaviour above is exercised through the test suite's fake CLI only), real Felisha panel view of the new Learn-section dataset line.

## 1.12.53 — Kaggle nightly Learn, fully automatic: Auto-promote wired up, nightly runner, dated morning record

Owner go-ahead 2026-10-26 ~23:08 NDT ("Okay you can build it and push it"). Concept approved 2026-10-26 ~22:40: nightly Learn is FULLY AUTOMATIC — send lessons to Kaggle every night, train, gate, and if the candidate cleanly passes the gate, INSTALL it automatically, no morning Approve ask. The gate still applies: FAIL or NEEDS_HUMAN_REVIEW never installs, the running model stays, and the morning record says why.

What was built (base v1.12.52, fdf585e8):
1. Auto-promote switch, wired up (app/webui.py, app/main.py). The `learn_auto_promote` option existed in settings but no code ever read it. Now: a candidate that cleanly passes the gate installs itself through the panel's EXISTING approve path (`PanelState.learn_approve` — same checks, new versioned file `retrained-<run>.onnx`, old model kept, deferred restart to apply). FAIL or NEEDS_HUMAN_REVIEW never installs — the running model stays. Applies to any cycle completion (manual or nightly) while the switch is on. The owner flips it ON himself in Settings → AI toggles (new checkbox, same pattern as the Learning switch: own endpoint `/api/learn/auto-promote`, sign-in required to turn on, no name attribute so a Settings save can never carry it). OFF by default.
2. Nightly runner (app/main.py `Worker._learn_nightly_check`, once per scan loop after the trigger check). Once a day, only when learning is on, signed in, AND Auto-promote is on. Nights with no new lessons skip quietly — no GPU run — and record "skipped". Never starts a second cycle while one runs; a refused start clears the pending flag. Every failure is logged, never breaks detection.
3. Dated morning record (app/learn.py `record_nightly` / `nightly_text`). Last night's result — installed version, held, refused + reason, failed + reason, or skipped — shown in the panel Learn section (`#learn-nightly-text`, rendered by `loadLearn`) AND in both diagnostics reports (`learn_report` "Learn cycle" section, `learning_report` "Learning" section). Same dated words everywhere. A restart mid-cycle writes "failed — interrupted by restart" so the morning never shows a stale date.
4. Bug found by the new tests and fixed in this build: `learn_approve` wrote `promoted_model` (model path, SHA, classes, version) but `default_state()` lacked the key, so `load_state` dropped it on every reload — the promoted model vanished after a restart, and the nightly "installed" record could not name the version. `promoted_model` is now in `default_state()` and survives reloads (regression test added).

Safety rules, unchanged: never train on unanswered/uncertain frames; "yes" lessons queue for re-boxing and never count; train old + new together; gate needs per-class data or NEEDS_HUMAN_REVIEW; regression > 0.01 refuses; SHA mismatch refuses; training only on Kaggle GPU; auto-promote OFF by default. Kaggle key only in Supervisor options, never in learn state, diagnostics, reports, or logs. Unmigrated or missing dataset is refused plainly, never trained on. Until the private Kaggle dataset is seeded from the PC and the owner flips Auto-promote ON, nightly does nothing and the manual flow is unchanged.

Unchanged: detection thresholds, model, Teach, Zones, hub, audio, MQTT. No retraining, no model change in this build. Not verified here: real Supervisor install, real nightly run against a seeded Kaggle dataset, real Felisha panel view of the morning record.

## 1.12.52 — Scan-failed ProgrammingError fix: check-now no longer dies on the activity database

Owner live failure 2026-10-26 22:31 NDT, Teach tab, after the 1.12.51 audio bar push: latest frame 22:31:04 IR night, Spike clearly visible top centre, frame fresh 22:31:13, Waiting 0, Lessons 47 boxed — yet check-now said "The immediate scan failed — nothing was registered. Try again. (reason: scan_failed, detail: ProgrammingError)" (reason text also duplicated by the panel JS).

Root cause, reproduced in code before the fix: ActivityTracker is built in the worker thread, but check-now runs run_once() from the panel HTTP thread, and panel reports call today_snapshot()/timeline() from that thread too. sqlite3.connect() defaults to check_same_thread=True, so any tracker database use from the HTTP thread raised exactly "SQLite objects created in a thread can only be used in that same thread" — a ProgrammingError — and check-now caught it as scan_failed, even though Spike was visible. Timed scans run in the worker thread, so they did not hit it; check-now did, every time it touched the activity database.

Fix (both builds):
1. ActivityTracker now opens its database with check_same_thread=False and every public database-touching method (observe, today_snapshot, timeline, hourly_summary, daily_trend, record_event, confirm_event, log_feeding, list_feeding_log, export_all, backup_db, baseline, close) runs under one RLock, so timed cycles, check-now cycles and panel reads serialize on the same connection instead of raising. Internal observe -> _rollover calls nest under the same RLock.
2. Panel JS no longer appends "(reason: X)" when the message already carries a reason, so a scan_failed message is shown once, with its exception detail, never duplicated. Messages without a reason still get one appended.

Unchanged: detection thresholds, model, Learn/Kaggle, Teach, Zones, hub, audio, MQTT. No retraining, no model change. Not verified here: real Supervisor install, real Felisha check-now tap with Spike visible.

## 1.12.51 — Audio bar fix: bar/graph that actually moves, in silent too

Owner complaint 2026-10-26 22:29 NDT, Live 1.12.50 on Felisha: "You got rid of the bar in the audio that show sound" — silent state showed only text + "RMS 0.0002", NO noise bar, NO noise graph. Owner clarification: "Yeah I want the graphic but it needs to be working. It wasn't working when you had it there."

Two root causes, both in renderAudio():
1. The bar/graph were built ONLY in the listening branch, and the silent branch cleared the history — so in silent state the bar vanished exactly when sound went quiet. That was not a deliberate removal in 1.12.48/1.12.50, it was the branch structure from 1.12.39.
2. The old linear scale round(rms*100) was flat for real near-silence: 0.004 -> 0%, 0.0002 -> 0%, and RMS shown to 2 decimals hid 0.001-0.004 as 0.00 — so even a present bar never moved.

Fix (both builds, Audio & handling only):
1. Bar + graph now render in BOTH listening and silent states. Silent keeps its history, so it shows a flat near-zero bar and a graph that keeps ticking (each silent tick appends a flat bar), not no bar. Only audio-off / no-track / error stay plain text with no bar, saying why plainly.
2. Display scale is now square-root (audioNoisePct), monotonic and honest, with RMS still shown unrounded to 4 decimals beside it: 0.0002 -> 1%, 0.0030 -> 5%, 0.005 -> 7%, 0.08 -> 28%, 0.09 -> 30%, 0.5 -> 71%, 1.0 -> 100%. The graph uses the same scale (min-height 2px already in CSS, so a 1% bar is still visible).
3. Spike threshold 0.08 is now a visible marker on the bar (left 28% on the sqrt scale) plus the text "Spike threshold RMS 0.0800 at the marker" — the threshold is a reference, not the bar max hiding everything below it.

Unchanged: spike threshold itself (0.08, not lowered), silent floor (0.005), no recording (samples measured and discarded), detection, Learn/Kaggle, Teach, Zones, hub, MQTT, CPU tile/logger (non-CPU work only — CPU work stopped per owner 22:27). Not verified here: real Supervisor install, real Felisha cage noise moving the bar.

## 1.12.50 — Audio round 2: near-silent floor, unrounded RMS, verifiable audio

Owner directive: audio broken, doesn't hear anything, original task 2026-10-26 20:45 NDT. Live evidence on 1.12.48 (bundle 21:48 NDT): status "listening" + RMS 0.00 after a full minute, no handling, even though the 1.12.48 silent rule should have flipped it after 30 s.

Root cause found in code (re-verified on the 1.12.49 tree): the silent rule only counted a window when RMS was exactly 0.0, but the panel showed RMS to 2 decimals — a real 0.001-0.004 displayed as 0.00 yet reset the silent counter forever, so near-silent chunks never reached 60 windows, never flipped to silent, and never reached the 0.08 spike threshold either. The bar was also flat for those values (round(0.004*100) = 0%).

1. Near-silent floor: a window counts as silent when RMS < 0.005, not only exactly 0.0. 0.005 covers the whole displayed-0.00 range and is 16x below the 0.08 spike threshold, so it can never create a handling spike by itself. 30 s (60 windows) of near-silence while chunks keep arriving -> "silent", distinct from no_track (no_audio) and ffmpeg error (error), never claiming the mic is muted. A non-silent window (>= 0.005) resets the counter and returns silent -> listening; the bar then shows at least 1% (round(0.005*100)).
2. Unrounded RMS: panel Last noise level and full report now show RMS to 4 decimals, so the owner can see tiny (0.0030) vs truly zero (0.0000). Silent wording updated to "RMS below 0.005".
3. Spike threshold NOT lowered: kept at 0.08, test-pinned. No live evidence shows a real cage noise peaking below 0.08, and lowering it to 0.01 would false-trigger on noise floor. If live peaks stay below 0.01 after this, that is a mic-gain/track problem, not a threshold problem — the new diagnostics fields are how that is proved next.
4. Diagnostics verifiability: full report and diagnostics report now show audio windows measured, audio ffmpeg alive (yes/no), and last RMS to 4 decimals, plumbed from the audio sources through PanelState (both HTTP-JPEG audio-only listener and shared direct-RTSP source share the same LoudnessMeter, so the floor applies to both).

Unchanged: detection thresholds, Learn/Kaggle, Teach, Zones, hub, MQTT, model files, no recording (samples still measured and discarded). Not verified here: real Supervisor install, real Felisha cage noise, real post-install diagnostics bundle.

## 1.12.49 — Teach both-ways: AI asks you AND you tell it

Owner directive 2026-10-26 21:00-21:01 NDT, Teach section ONLY (not Live, not Zones).

1. AI asks you (unchanged): uncertain frames still show "Is this Spike?" with Yes / No / "He's there — draw the box", waiting list, lessons counts. Nothing about the ask flow changed.
2. You tell it (new): a "You tell the AI" block in the same Teach section, with a "Draw around Spike on the latest live frame" button. It freezes the latest live frame (liveframe.jpg, same freeze as the live ask), you drag a rectangle around Spike, tap Save the box, and it files a boxed bearded_dragon lesson exactly like a boxed ask answer: frozen frame picture, YOLO label class 0 from the frozen Teach registry, verdicts.jsonl index, Lessons you've given count, watermarked for Learn like every other boxed lesson. It does not train a model by itself, does not start a Learn cycle, and does not change the running model. This is Spike (bearded_dragon) only — not a lamp, not an object.
3. Labelmap-independent filing: if the panel says class names unavailable, the manual lesson still files as bearded_dragon — the class comes from the frozen Teach registry (class 0), not from the panel labelmap display. No new server endpoint was needed: the existing /answer source=live verdict=boxed path already files that way; this version adds only the Teach entry point that was missing when no question was waiting.
4. Check-now moved (owner correction 21:51, same version, before push): the Spike check-now button + message were in the WRONG spot (Live tab). They are now in Teach, directly under Is this Spike (the ask spot), before the persistent manual draw -- Teach persistent manual draw + AI-asks + check-now all live together in Teach, no duplicate in Live. Same ids, same JS binding, same /api/check-now endpoint, same function: immediate scan, reason, presence register, no teach. Live tab keeps only the live view, audio, and hub.
5. Stale-message fix (cage-drag pattern, 1.12.40): the draw message now follows the CURRENT box on every paint — a valid drag says "Rectangle ready — tap Save the box." and clears any old too-small error, a too-small drag says "That rectangle is too small — drag a bigger one." A freeze failure also reports to the manual message, not just to an ask message that may not exist when no ask is waiting.

Unchanged: detection thresholds, Learn/Kaggle, Zones, hub, audio, MQTT, model files. Held, NOT merged here: the zones-shift-consistency tree (1.12.44-based Zones shift-message helper) — its change is in the Zones drawer, not Teach, but merging a 1.12.44-based tree wholesale would regress 1.12.45-1.12.48, so it stays held for a separate rebase. Not verified here: real Supervisor install, real Felisha manual Teach draw and lesson count.

## 1.12.48 — Live failure fix: check-now reason, audio silent, labelmap + v3 pin

Owner live failure 2026-10-26 20:47 NDT, Felisha, 1.12.47: Spike clearly visible in a dark IR night frame, yet check-now said only "The immediate scan failed — nothing was registered. Try again."; Audio said "Listening" with RMS 0.00 and a flat bar while the owner was at the cage; diagnostics said classes unavailable and a correct v3 file "does NOT match pinned download".

1. Check-now reason transparency: the panel now shows the actual reason beside the message (model_not_loaded / no_fresh_frame / below_threshold with score / scan_busy / scan_failed / worker_not_running), never the generic "failed — try again" alone. Scan_failed now carries the exception type name only (full detail stays server-side in the log, never a URL or secret in the panel). Why 1.12.47 came out generic: the screenshot wording is exactly the scan_failed exception path — PanelState and Worker returned that wording on any exception, and the panel never displayed the reason field. Which exception fired on Felisha is still unknown from screenshots alone; this version makes the next occurrence self-reporting. Also fixed: a frozen/no-fresh cycle can no longer report a stale dragon from the last inference as a fresh find — no_fresh_frame is now returned BEFORE the dragon branch (the old check sat after the found-branch).
2. Audio silent detection: if RMS stays exactly 0.00 for 30 s (60 half-second windows) while chunks keep arriving, status changes from "Listening" to plain "Audio is silent — the app is receiving silence (RMS 0.00), not live mic sound. Check the camera mic is on and the RTSP audio track is the mic track, not a silent track. This is not a missing track and not an ffmpeg error." — three distinct states, never conflated: silent samples vs no track (no_audio) vs ffmpeg error (error). It never claims the mic is muted — code cannot tell why a track is silent. A non-silent window brings "silent" back to "listening"; silent chunks never do. Root cause: the old reader flipped to "listening" on ANY chunk, even exact-zero silence, and the stale check only fired when NO chunks arrived — a silent RTSP track therefore stayed "listening" forever. Note: "RTSP ffmpeg respawns: 0" in diagnostics does NOT mean audio ffmpeg never spawned — that metric is the video source's reconnects, always 0 in HTTP-JPEG mode; the audio listener has its own counter, and "listening" in code requires at least one chunk to have arrived.
3. Labelmap + v3 pin: diagnostics compared only against the v1 pin, so a correct v3 file (SHA e5ec4b0b...) ALWAYS reported "does NOT match pinned download" / "AI model loaded: fail" — that was a diagnostics bug, not a wrong file. The pinned check now accepts the v1 pin OR the v3 pin, and shows the pin for the file on disk. Separately, the download-written labelmap bearded_dragon.txt beside the model was never tried by the detector or the panel (only stem.txt / labelmap.txt were) — it is now tried when labelmap_path is empty, so classes resolve when that file is on disk. If it is truly absent, the panel still says "unavailable" plainly; the fix then is re-download v3 (which writes the labelmap) or switch to v1. IR: the frame IS dark night IR, but Spike is visible to the eye in it — this fix does NOT blame IR darkness. A model trained on colour/day frames may score IR below the 0.45 threshold; that case now shows as below_threshold WITH its score, plainly, instead of generic failed. No retraining in this version; a remaining labelmap gap (whether the v3 ONNX carries names metadata, whether bearded_dragon.txt is on Felisha's disk) can only be settled by the post-install diagnostics this version makes readable.

Unchanged: detection thresholds, Learn/Kaggle, Teach, Zones, hub, MQTT, model files. Not verified here: real Supervisor install, real Felisha live check-now tap, real cage noise, real post-install diagnostics.

## 1.12.47 — Spike check-now + Add-on CPU tile (Main + Zones, one effort)

Owner directive 2026-10-26 ~20:02 NDT main chat "Keep going" — Main + Zones work together as one effort, not separate queues. Built on v1.12.46 (Zones object counts); Zones 1.12.45/1.12.46 are NOT re-pushed here and are not claimed as main work.

1. Spike check-now (Live): new button "Spike is in the cage now — check now". It runs one immediate scan on the current live frame through the normal scan cycle (fresh frame fetch, detector, presence publish, tracker, panel update, snapshot on a presence change) — not the next timed scan, not a stale snapshot. It reports Found Spike (box + confidence, presence registered) or Did not find Spike with only a reason the code can actually tell: model_not_loaded (motion-only mode cannot identify Spike, no scan run), no_fresh_frame (camera fetch failed / frozen feed), below_threshold (model ran, best dragon score below the presence threshold, or nothing reported), scan_busy, scan_failed, worker_not_running. Occlusion and light change are never claimed as reasons — the code cannot distinguish them from a below-threshold score. Check + report only: no lesson is filed, no Learn cycle starts, Teach/Learn flow is unchanged, the model never changes here. A timed cycle and a check-now cycle can never run concurrently (one cycle lock, check-now waits up to 60 s, then says scan_busy plainly).
2. Add-on CPU tile (Main, built/tested on 1.12.44, merged here, not invented): one tile "Add-on CPU" in the existing System tiles, after "PC CPU", from status system.process_cpu_percent (the 1.12.43 logger value, already in 1.12.46 status — no server change needed), rounded %, warn at >=90% like PC CPU, "not available" when null. No new panel section, no bar/graph, and NO change to the HA Info page — Supervisor owns that.

Unchanged: detection thresholds, Learn/Kaggle, Teach, Zones, hub, audio, MQTT. Not verified here: real Supervisor install, real phone panel through Ingress, real Felisha live check-now tap.

## 1.12.46 — Zones: how many objects are in each zone

Zones/Cage scope only, owner request 2026-10-26 ~19:39 NDT: "Can we have it showing there? How many items the object in zone have in them?"

In the Zones drawer, under the zone names, the panel now shows for each zone how many cage objects are in it, e.g. "Basking — 2 objects: Rock, Stick", plus "Cage objects total: N". Panel-only counting from status data already on the page — no new server endpoint, no zone or object change, no draft/flash-guard change. An object counts for a zone only if its box CENTRE is inside that zone (rect zones: box from the two corners; outline zones: point-in-polygon). A box straddling two zones counts once, in the zone its centre is in — never double-counted. Objects whose centre is in no zone are listed separately as "Not in a zone", so per-zone counts plus not-in-a-zone always add up to the total. Only the counts line refreshes on ticks; the picture and inputs are never rebuilt by it.

## 1.12.45 — Zones: no alerts for cage objects, AI learns where stuff is

Zones/Cage scope only, owner directive 2026-10-26 ~19:04 NDT: "We don't want alerts. Don't need alerts. I just want the AI to learn where stuff is so it can identify the stuff and then identify Spike so it learns."

1. Alert wording removed from cage-object / Zones messages, both builds: the old moved message ("moved to the box you drew and re-baselined there — it will stop alerting on the new place") is now "moved to the box you drew — learned where it is now"; same-place and re-baseline-all messages now say the AI has learned the place and will still show the object as moved if it really moves later, never "will still alert". Docstrings/comments updated the same way.
2. No alert behaviour to switch off: cage objects never had an MQTT/HA alert entity and never sent a notification on moved/re-baseline — statuses (In place / Moved / Not seen) are learning state only, unchanged. No alert suppression toggle and no alert setting was built, per the directive — the language is simply gone, learning stays.
3. Out of scope, untouched: diagnostics alert-dedup for activity/Spike presence (main scope, not cage objects), detection, Learn/Kaggle, live hero, MQTT, Teach, hub, audio, CPU logger.

Pushed separately as v1.12.45 on owner directive 2026-10-26 ~19:15 NDT ("Push whatever's ready then"), overriding the Step A / Step B hold: only the ready work in this tree is pushed. CPU panel tile and Spike check-now (Step A, main scope) are NOT in this push and are not claimed here.

## 1.12.44 — Zones: Update picture actually changes + persists + AI reference, object-move auto on Re-baseline, no false new place

Zones scope only, built sequentially on one tree on v1.12.43 (CPU logger, main) and pushed on owner directive 2026-10-26 ~18:23 NDT ("After it's green together push it. Don't ask me").

1. Zones drawer Update picture fix (2026-10-26 17:56 live case): tapping Update picture said "Picture updated — Picture from 2026-10-26, 5:56:14 p.m." while the drawer still showed the 2026-10-24 17:49 snapshot, because the next tick rebuilt the drawer from zones_canvas — which in HTTP-JPEG mode is always the newest snapshot — while the message (outside the rebuilt drawer) stayed. Now: (a) the live still is SAVED to disk (zones_picture.jpg + zones_picture.json, beside the cage file) and status() reports it as the zones canvas "manual" until the next Update picture, so a tick AND a reload still show the new picture; (b) the client pins the picture in-page (zonesLivePinned) so the tick cannot swap it back; (c) a snapshot update clears the saved manual picture, or the next tick would swap back to it; (d) if the still cannot be saved, the message plainly says "Picture has NOT changed" — never a new label on an old picture.
2. AI reference moves with the picture: after the shift check runs against the OLD reference (so a proposal can still be offered), Update picture anchors the AI scene reference to the new picture. Old zones/boxes do NOT move by themselves — Confirm is still required for any shift — but future checks compare against the new picture, not the old (e.g. 15:50) reference. A snapshot update does not anchor (it is not the current live frame); its message keeps saying Save zones to anchor.
3. Object-move auto on explicit Re-baseline (single + all): the AI searches the latest frame for the object's own template FIRST. With strict auto gates (score >= 0.85, margin >= 0.10, STARTING POINTS, synthetic only) at a different box, it moves the box itself there AND re-baselines it there — no owner drag, no separate re-baseline — with an Undo AI move button restoring the old box + baseline. Tick-triggered detection stays proposal + Confirm (existing Phase 2): a box must not move silently while the owner is not looking; an explicit Re-baseline tap is the consent to let the AI find it.
4. No false new place (Basket of supply correction, 2026-10-26 18:13): the old single-rebaseline message said "new place" even when the box never moved at all. Now a box that stayed put is re-remembered AT ITS SAME PLACE — "box did not move, it will still alert if it really moves later" — never "new place". A moved/not-seen object whose template search finds it at the SAME box is listed as still in the same place, not moved. If light changed, the message plainly says "Light changed — cannot tell if it moved, baseline preserved, not re-remembered as moved", and the true baseline is left untouched. An object the AI cannot find confidently is left at its old box and not re-baselined there (that would hide the move); a manual drag is only the fallback for that object.

Unchanged: detection, Learn/Kaggle, live hero, MQTT, Teach, hub, audio, CPU logger (1.12.43, untouched). Thresholds are starting points from synthetic tests, not tuned on real cage frames.

## 1.12.43 — CPU logger in the add-on log (main-chat scope)

Owner directive 2026-10-26 ~17:55 NDT: put a CPU logger in the app now. The HA Info page showed the add-on at 68.9% CPU, but the add-on log itself logged no CPU number at all, so a spike like that could not be diagnosed from the log.

1. New app/cpu_logger.py, standard library only, no psutil, no new dependency: reads the add-on process CPU from /proc/self/stat (utime + stime), normalised to host capacity (process seconds / wall seconds / cores, so it reads the same way HA's Info page does — one busy core on Felisha's 2-core box logs ~50%, and the core count is in the line).
2. Log cadence, throttled on purpose: one line at startup ("CPU logger started..."), at most one periodic line every 60 seconds ("CPU: 68.9% (add-on process, 2 cores)"), plus one line per spike crossing at/above 80% ("CPU spike: ..."). Never logged every scan cycle (10 s, or 2 s in HTTP-JPEG mode) — a logger that spams the log is worse than none.
3. Latest value surfaced in status(): system.process_cpu_percent, beside the existing host PC CPU number in the same System data — no new panel section, no new buttons, no bar/graph.
4. Wiring: Worker.run_forever starts the logger and ticks it once per cycle (one cheap /proc read; the logger throttles writes itself); Worker._panel_state hands the latest value to PanelState.update().

Unchanged: detection, source mode, video, audio, Zones, Teach/Learn, hub, MQTT. Nothing here acts on the number — no throttling, no pausing, no control. This is logging only, to diagnose CPU spikes; it is NOT a fix for high CPU. The existing host CPU sampler (app/sysstats.py, /proc/stat) is untouched — host PC CPU and add-on process CPU are different numbers, and both are now visible.

## 1.12.42 — Zones: Save-zones token retry, new-picture knowing, camera-shift scale/reshaping, object-move Phase 2, enlarged Back bar

Zones scope only, pushed on owner approval 2026-10-26 17:04 NDT ("Push it it done"), merged sequentially from two tested trees on v1.12.41, no feature dropped.

1. Save zones token retry: after a restart/update the panel token rotates; Save zones and camera-shift posts now refresh the token once and retry once instead of failing with "invalid form token". Draft is not cleared on failure.
2. New-picture knowing: Update picture on a genuinely new picture records it server-side without overwriting the scene reference; Save zones anchors the reference to the new picture; Check if camera moved proposes against the old reference.
3. Camera-shift scale + per-object refit: pan first, then closer/further scale candidates; reshaped boxes only as dashed proposals, Confirm-gated, never silent. Tilt/rotation still fails plainly.
4. Object-move Phase 2: per-object template search, 2-scan agreement, dashed "may have moved here" proposal with Confirm moved box / Not right; zones never touched; camera-shift proposals take precedence. Objects saved before this version need one re-baseline to gain a template. This is template following, not a trained object model — a merged dragon+object model is still a separate main/Kaggle job needing Teach lessons.
5. Enlarged-view Back bar: "Back — close enlarged picture" inside the enlarged Zones and Cage views, draft preserved.

Unchanged: detection, Learn/Kaggle, live hero, MQTT, Teach, hub, audio. Thresholds are starting points from synthetic tests, not tuned on real cage frames.

## 1.12.41 — Combined Zones update: camera-shift auto-move, Zones simplification, full-size drawing, Zones lamp cleanup

Zones scope only, built sequentially on one tree and pushed together on owner approval 2026-10-26 ~15:10 NDT ("push those projects when they're done").

1. Camera-shift auto-move, Phase 1 (camera pan only): scene reference, FFT phase-correlation shift estimate with Spike masking and day/IR, peak/residual gates, trigger-only proposals (dashed shifted zones/boxes), Confirm moved view, Not right — keep old, Undo last auto-move, Check if camera moved. Nothing moves until Confirm. Object-move Phase 2 NOT built.
2. Zones simplification (Zones part only): simple flow up front — tap a zone, drag a rectangle, Save zones; drag a cage box, name it, Save object — with advanced (Outline mode, Add a mark, Check objects, Re-baseline all) tucked behind a Show advanced toggle. No Zones/Cage function removed; Teach/Learn/hub/audio untouched.
3. Full-size drawing picture (Zones drawer + Cage only, NOT Teach): drawing pictures use full-width, natural-aspect display (width 100%, height auto, object-fit contain — no cover crop, no inset shrinking for drawing), with an Enlarge picture toggle to a full-screen drawing view. Thumbnails stay thumbnails for browsing only, never for drawing.
4. Lamp, Zones part only: lamp mentions/examples removed from Zones code (app/cage_objects.py docstring). This is a panel-text cleanup only — see the plain remainder below.

PLAIN LAMP REMAINDER: true lamp removal from Learn training cannot be done in Zones scope. Learn is main scope, the running v1/v3 models are still 2-class (bearded_dragon + heating_lamp) with lamp detections filtered at detection time, and true removal needs a retrained dragon-only model. Do NOT read this version as "lamp removed from training" — only Zones panel mentions are gone.

## 1.12.40 — Hub paragraph shortened, cage drag stale message, Zones drawer Update picture

Three already-built Zones fixes, pushed together on owner approval
2026-10-26 ~14:32 NDT ("Push the other changes first"), before any
auto-move work. No auto-move in this version. Rebased onto v1.12.39
(Live noise bar, main chat) — that version's noise bar is untouched
here, and this version was bumped to 1.12.40 because 1.12.39 was
already taken on GitHub when this push was prepared.

1. Diagnostics hub paragraph (Live front page): shortened to the
   owner-approved wording "Debugging and logs for this app — download
   or copy them all here. Tap Run all checks first, so the bundle is
   current." The long paragraph with the literal \u2192 arrow text is
   gone. Hub stays on the front page; hub function, bundle, and
   buttons unchanged.
2. Cage drag stale message: a first too-small tap no longer stays on
   show after a second, valid drag. pointerdown clears
   cageobjectsmsg, a successful pointerup sets "Rectangle ready —
   name it and tap Save object.", Cancel clears the message.
   Threshold unchanged at 0.01; Save itself was not blocked by the
   stale text. Owner screenshot 2026-10-26 13:52: large Rock
   rectangle drawn, name typed, yet "too small" still showing.
3. Zones drawer Update picture: rewritten updateZonesPicture()
   probes liveframe.jpg first, regardless of zones_canvas.source
   (which falls back to snapshot in HTTP-JPEG mode, where there is
   no live source object). Snapshot fallback only if genuinely newer
   than the picture on show; otherwise plain "Picture has NOT
   changed", no rebuild, no relabelling, draft and camera-moved
   warning preserved. Owner report 2026-10-26 ~14:11: tapping Update
   picture on Oct 26 left the picture on the Oct 24 snapshot.

Unchanged: dragon detection, Learn/Kaggle, live hero, MQTT,
cage baselines, zones themselves (no auto-move/rename/delete).

## 1.12.39 — Live noise bar in Audio & handling only

One bar + one small graph, right under the "Listening — measuring
how loud the room is." line in the Audio & handling card, before
the no-recording paragraph. No bar on the Live hero, no bar on
any snapshot/JPEG picture, no bar in Zones/Teach/Cage.

- Bar: horizontal fill from the existing status audio last_rms
  (0..~1, clamped), updated on the panel tick.
- Graph: last 20 tick values (~60 seconds), plain div bars, no
  library, no canvas.
- States in plain words: audio off — "Audio listening is off —
  bar shows nothing until audio is on."; no audio track — "The
  stream has no audio track, so no live noise can be heard.";
  error — plain error. No bar in any of those states.
- Nothing else changed: no source-mode, video, detection,
  RTSP/JPEG, audio-capture, or threshold change. No audio is
  played, recorded, stored, or sent anywhere — the bar only
  displays the loudness number the app already measures.
- The bar only moves when audio is actually listening on a
  source with an audio track (audio on + the RTSP audio track;
  in HTTP-JPEG mode that is the separate RTSP audio listener
  from 1.12.37). With audio off, or no audio track, it shows
  the plain message and no moving bar.

## 1.12.38 — Teach + Learn, simplified: one Send button, the rest in Advanced

User directive 2026-10-26: not so complicated, user friendly, no dozen
buttons up front. Nothing was removed — only hidden, in the Teach/Learn
section only. Zones drawer and Diagnostics hub are untouched (other
chats' scope).

Front, by default, in Teach -> Learn:
- One clear action: "Send to Kaggle to teach" — one tap that calls
  the existing Prepare endpoint, then the existing Start endpoint,
  in that order, with a plain progress message. It installs nothing
  and approves nothing.
- Signed-in status ("Signed in as <username>" / "Not signed in"),
  learning status text, and the message line.
- One "Advanced" toggle, collapsed by default.

Behind Advanced (collapsed by default, still fully working):
- Kaggle sign-in form, Test login, Log out (wipes key)
- Separate Prepare package and Start retrain buttons
- Approve new model, Reject candidate, Roll back model — a trained
  candidate still requires explicit Approve before it installs; there
  is no silent auto-promote and no silent auto-install.
- Explanatory paragraphs and the Diagnostics hub link (the hub
  itself is unchanged).

Teach front path is unchanged: picture, draw a box, pick what it
is, Save — "Teach a cage object", no Yes/No on object asks.
Unchanged: dragon detection, dragon-only filter, frozen registry,
multi-box filing, incomplete-label guard, gate by name, promotion
class-set check, live hero, cage flash fix, hub code, Zones code.
All old panel ids and server endpoints still work when Advanced
is opened.

## 1.12.37 — Cage Update picture actually changes + RTSP audio for the AI in JPEG and live

Two owner-approved fixes together, both builds.

Cage Update picture (owner report, live on Felisha, 1.12.36): tapping
Cage "Update picture" said "Cage picture updated" but the picture did
not change to the moved-camera view, while Live showed the correct
view. Root cause: the cage tap checked only api/status has_frame (a
scan frame exists, not a new one), then reloaded frame.jpg (the
detector's last scan frame, not the live view) under a new timestamp
and always printed success. Fix, JS only: updateCagePicture() probes
liveframe.jpg first (no-store) and swaps to a fresh live still when it
serves; only if no live frame serves does it fall back to frame.jpg,
and only when api/status frame_at actually changed since the picture
on show; otherwise it says plainly "Cage picture has not changed" with
the old time — no false success in any failure path. Once the picture
on show is a live still, a later tap with no live frame refuses to
swap back to scan. Only img.src and the message change: the cage
section, name input and draft are never rebuilt by this tap or by a
tick, so the 1.12.33 flash problem does not return. Still a still:
no live.mjpg, no tick refresh, no auto-move of any zone or object.

RTSP audio for the AI (owner: "so ai can hear it", JPEG + live):
audio_enabled was forbidden unless source_mode was direct_rtsp, so in
HTTP-JPEG mode the AI heard nothing even though the camera has an
RTSP audio track. Now audio is allowed in direct_rtsp and http_jpeg
(HA camera mode still rejected — camera_proxy is video only). In
HTTP-JPEG mode video stays on go2rtc JPEG polls and audio runs in
parallel as a separate audio-only RTSP listener (new
app/rtsp_audio_source.py: ffmpeg, single thread, -map 0:a:0 -vn,
16 kHz mono, no video decode), feeding the same loudness/handling
path as direct RTSP — both modes now go through one shared helper,
no second divergent live-feed path. AI hears only: loudness is
measured and discarded, no audio recorded, stored, played back or
uploaded. A loud noise + Spike's presence changing and staying
changed logs a possible handling, direction put_in (not seen ->
seen) or taken_out (seen -> not seen), wording always "Possible
handling ... Sound alone cannot prove a handling happened" — never
a certainty; noise alone never makes a handling. Audio failure
never gates presence: no_audio/error says so plainly and
video/detection keep working. Audio runs only while the audio
toggle is ON, so no extra ffmpeg when it is off.

Tests: new test_cage_update_picture_fix.py (7 tests per build) and
test_rtsp_audio_jpeg.py (20 tests per build), plus full suites on
the exact push tree. Not verified here: real Supervisor install,
real phone panel through Ingress, real moved-camera Cage-vs-Live
angle, or a real put-in handling event on Felisha.

## 1.12.36 — Zones: manual "Update picture" after moving the camera

The Zones picture is a still, built once per page load and never
auto-refreshed by the tick — that is why a daytime picture could
still sit in Zones at night. Now the owner taps "Update picture"
in Zones (and in Cage objects) and the drawer re-renders on the
newest picture at that moment, with its time shown, so a daytime
picture is visibly replaced by the night one. Still a still: no
live stream in Zones, no auto-refresh on tick, no change to the
live view elsewhere.

Tap Update picture, then fix the alignment the new picture
reveals — updating alone does NOT move anything: a plain warning
stays up until the owner taps Hide warning, saying old zones and
cage baselines were drawn on the old view and no longer line up.
Redraw each zone on the new picture and Save zones; for cage
objects drag a new box first if it is now in the wrong place
(re-baseline alone does not move a box), then tap "Re-baseline
all cage objects" (new, token-guarded endpoint
/api/cage-objects/rebaseline-all; per-object "This is where it is
now" unchanged). Re-baseline-all retakes every baseline from the
latest frame; boxes, ids, and names never change, nothing is
deleted or renamed. If no live frame serves, Update picture says
so plainly and leaves the old picture in place, labelled with its
old time — it never silently relabels a stale picture as new.
An in-progress Zones drawing is preserved across an update.

Zones canvas status now also carries frame_at + live_available
(live = latest frame time; snapshot = newest filename, its time
in the name, never dressed up with a newer frame time).
Detection, AI toggles, dragon-only filter, Learn, Live, Teach,
MQTT, and the object suggester are untouched.

Tests: CPU 876 ran OK 5 skipped, GPU 918 ran OK 5 skipped,
0 failures, panel JS node --check clean both builds.

## 1.12.35 — Teach cage objects, same way as Spike

Teach for cage objects mirrors Teach for Spike — picture, draw a
box, pick a class, file a lesson, same Learn package/train/gate/
approve/reject/rollback — but with a class picker and multi-box
filing, because one cage picture usually shows several taught
things at once.

Frozen class registry, in this order, never changed after the
first object label: 0 bearded_dragon, 1 rock, 2 stick, 3 basket,
4 cinder_block, 5 dish. heating_lamp is DROPPED from the merged
registry (the merged model is dragon + cage objects); the running
v1/v3 models still output lamp and are still filtered at
detection time, and are kept as rollback — nothing is deleted.

Owner-initiated only: from a cage-object card ("Teach this
object", saved box as the starting rectangle) or from any Teach
picture ("Teach an object on this picture"). The object ask
title is "Teach a cage object", never "Is this Spike?", and it
has NO Yes/No buttons — a "No" for one object cannot be
expressed in a YOLO label file. Object asks never auto-generate
from uncertainty: nothing detects objects yet.

Multi-box filing: one frozen frame, N label lines, class ids in
both the label file and the verdict line, per-class counts in
Teach/Learn reports. Old dragon-only lines read as class 0
(migration, not re-labelling). One frame = one multi-box lesson
(no duplicate stem filing as dragon then stick). On Save the
owner must draw every taught object they can see or confirm
none of the others are visible — this check is mandatory, not
a hint, because an unlabelled visible object would be taught
as background. A dragon box on an object lesson is recommended,
not required, when Spike is visible.

Existing Learn cycle, not a second one: per-class merge/trigger/
gate. The gate covers only the named populated-class set;
unpopulated classes are explicitly skipped and named in the
report, never treated as zero. Gate comparison is by class
name, not index (running v1/v3 outputs lamp at index 1, the
merged registry puts rock at index 1). The cumulative Kaggle
bootstrap dataset is guarded: a cycle refuses before any
upload if its data.yaml still lists the old heating_lamp
registry — it must be migrated (lamp lines stripped, new
dataset version on a copy) first, never silently re-read as
rock. Promotion stores the candidate class set with path/SHA/
run name and approve requires it to match the gate report;
a stale or class-less candidate is refused. An installed
merged model gets its own version/filename/SHA pin and its
own labelmap written beside it, so it never falls back to
the old 2-class labelmap at load.

Panel-only for objects in this version: no MQTT object
entities, consistent with cage objects panel-only. Dragon
detection, AI toggles, the dragon-only filter for the running
model, the live hero, and the Diagnostics & downloads hub are
untouched except where the registry/labelmap change requires.

NOT done in this version: no merged model is trained or
promoted yet — that needs owner-labelled pictures (gateable
minimum per object: at least 50 boxed, at least 10 days, at
least 10 in test; recommended for Stick first: 100-150, 15-20
days, with light/occlusion/moved-placement variation). Do NOT
read this version as objects being detected: detection still
comes only from the running model until a merged model is
trained, gated, approved, and installed.

Tests: new test_teach_objects.py in both builds (16 tests,
shipped JS extracted from _PAGE_HTML): frozen registry order,
merged labelmap, multi-box class ids, object-class
requirement, unknown-class rejection, old dragon-line
migration as class 0, per-class counts, populated-set gate,
gate-by-name (lamp never counted as rock), bootstrap guard,
merged-labelmap install, unknown-class install rejection,
object ask title, object ask has no Yes/No, class picker +
cage entry. Two pre-existing tests updated for the new
honest split (feedback summary gains boxed_per_class /
object_lessons; dragon-only test now asserts learn.py
registry drops lamp while model_download still pins lamp
for the running models).
## 1.12.34 — Diagnostics & downloads: ONE section, plus the four missing tools

Owner correction on 1.12.32: the hub was still several cards/sections
(Download diagnostics report, Download/Copy everything inside
Diagnostics, Learning progress > Download learning report, Learn >
Copy Learn report, Model, Logs). That was not what was asked for.
Live now has ONE "Diagnostics & downloads" section only: a short
plain-words description, Run all checks + Test camera connection
(the actions that make the bundle current), ONE pair — Download
everything + Copy everything — and one Download latest frame link
(evidence, not a report). No per-report download/copy buttons
remain in the hub, and no separate Full / Diagnostics / Learning /
Learn / Model / Logs download cards.

The ONE bundle (same assembler/text for Download and Copy) now
contains: Full report, Diagnostics, Learning progress, Learn, Crash
reports (names/time/size only, never contents), Live feed events,
Scan timing & decode, MQTT entities. Failed section = "could not
generate — <reason>", bundle marked partial, never silently
omitted. Stale diagnostics (>1 hour or no run) labelled stale with
run time. Size guard 512 KiB, refused not truncated. Redaction
unchanged: snapshot_url credentials redacted, live_stream_url
masked, Kaggle username + "key set: yes/no" only, MQTT username /
host:port + "password set: yes/no" only, form_token stripped, final
pass over the whole bundle.

Four tools the app did not have, added in the same section:
1. Live feed event log — an in-app ring, last 200 events
(hero/live/stills switches, frame create/load/error, RTSP
reconnects, ffmpeg respawns, parser starts/errors, with times),
from server transitions plus browser transitions posted to
POST /api/live-event (token-guarded). Never browser console only,
never per-frame. Included in the bundle as plain text.
2. Scan timing & decode check — per-scan inference time in ms
(None = last scan reused an identical frame, never a stale figure),
frame age, decode actually in use (VA-API/CPU, fallback, codec
gate), the decode setting, the startup GPU check where present,
render nodes visible to the container, RTSP respawns this run.
3. MQTT entity check — the entities this build's publisher
actually creates (discovery topics, per class, plus activity /
diagnostic sensors when activity is on), and the known orphans
(heating_lamp from before dragon-only, blank-node entities from
before the blank-camera fallback, entities under a previous camera
name). Honest limit, stated in the text: the panel cannot read the
broker's retained topics, so orphans are named, not broker-verified.
4. Download latest frame — one tap in the hub downloads the
current frame.jpg as evidence; 404 when no frame yet, never a
faked picture.

Not added, on purpose: no Supervisor log reader (panel cannot read
Supervisor logs — the bundle header points to Home Assistant >
Settings > Add-ons > Log tab), no continuous per-frame logging, no
second test model, no Teach actions, no zones drawing, no model
download in the hub. Old per-report endpoints stay server-side for
compatibility; only their BUTTONS were removed. Teach locations
remain pointers to the hub.
## 1.12.33 — Cage objects: picture no longer flashes in/out

Owner video 2026-10-26 ~03:33 NDT: Zones -> Cage objects, with a saved
object ("Stick"), the cage picture flashed in/out and the page jumped
every ~3s tick, and it stopped when the saved objects were removed.

Root cause: renderCageObjects() keyed its rebuild on
JSON.stringify(cage_objects), and public_view() includes last_checked,
which check_all() stamps on EVERY scan even when the status is
unchanged. So the key changed on every tick, host.innerHTML was
rebuilt wholesale, the cagewrap img was destroyed and recreated with
a fresh frame.jpg?t= timestamp, it loaded blank then expanded, the
page jumped, and the name input was recreated losing focus/cursor.
The cageDraft/cageDragging guard only protected a drag already drawn,
not typing a name before drawing or the state after a save cleared
the draft. The Zones drawer did not flash because its key excludes
timestamps.

Proper fix, not a height mask or tick throttle: (1) the cage key now
uses ONLY fields the list actually displays — id, name, box, status,
moved_to, has_baseline, plus the displayed suggestion fields — never
last_checked or status_at; and (2) the cage section is built ONCE,
as separate persistent containers for the object list, suggestions,
canvas, and name input, so a list/status change updates only the
list/suggestion text in place and NEVER recreates the cage picture
or the name input. The cage picture is therefore a stable drawing
frame (like the Zones frozen frame), created once per page load and
retried only while it has never loaded at all, never refreshed once
it has. The Zones-pending hint is its own small container and no
longer rebuilds the section either.

Unchanged: cage baseline logic, save/rebaseline/remove/suggest
handlers, cagePost()/recoverCageSave(), dragon detection, AI toggles,
dragon-only, MQTT, suggester behaviour, Diagnostics & downloads hub.

Tests: new test_cage_flash_fix.py in both builds (3 tests, shipped
JS extracted from _PAGE_HTML): a last_checked/status_at-only change
does not rebuild the host or replace the picture/input nodes; a real
status flip updates the status text without replacing picture/input;
typing in the name box survives a tick with node, value, and focus
intact. Plus full suites on the exact push tree. Fakes only, no
GPU/HA/camera/broker, no real Kaggle. Not verified here: real
Supervisor install, real phone/browser panel, or a saved object
sitting through several ticks on Felisha.

## 1.12.32 — Diagnostics & downloads hub (one place for all reports)

Live had two separate diagnostic areas (System > Copy full report, and
Diagnostics > Run all checks / Test camera connection / Download
diagnostics report), and Teach had two more (Download learning report,
Copy Learn report). They are now in ONE "Diagnostics & downloads" hub
on Live: one card per existing report/action, in order Full report,
Diagnostics, Learning progress, Learn. Each card calls its existing
endpoint/function — no report renderer was duplicated.

New: GET api/diagnostics-bundle (relative URL, Ingress-safe) assembles
ONE plain-text bundle from the existing generators in that fixed order,
with a plain-text header, generation timestamp, add-on version and
running model name/version only. Download everything and Copy
everything use the exact same assembler/text. A failed section is
marked "could not generate — <reason>" and the bundle marked partial,
never silently omitted. A bundle from an old diagnostics run is
labelled stale with its run time. Run all checks / Test camera remain
explicit owner taps, never auto-run on page load. Bundle size guard:
512 KiB — over that, the bundle is refused, not truncated.

Teach locations are pointers to the hub for one release; old endpoints
are NOT deleted in this build. Model download stays separate: the hub
carries only a pointer to Settings / Teach model choice and states the
running model honestly (v1 running while v3 is picked but not
downloaded is shown as v1 running). Logs card points to Home
Assistant > Settings > Add-ons > Bearded Dragon Detector > Log tab,
and lists local crash files by name, size and time only — never
contents.

Redaction (audit item 32): snapshot_url / http_jpeg_url credentials
redacted via the existing redact_url_credentials, live_stream_url
masked, Kaggle username + "key set: yes/no" only, MQTT username /
host:port + "password set: yes/no" only, form_token and any
token/password/secret/key values stripped, plus a final redaction
pass over the whole bundle. Planted-secrets tests prove none of those
appear in the bundle or in individual copies. Bundle download is a
single text/plain attachment with a Content-Disposition filename;
form_token is validated with hmac.compare_digest and never rotated.

## 1.12.31 — Zones: cage save actually recovers (Ingress absolute-path fix)

Owner screenshot 2026-10-26 02:43 NDT: Zones -> Cage objects, drew "Rock",
tapped Save object, panel showed only "Save failed — check the panel and
try again." That message was only the catch(e) path in saveCageObject:
fetch threw or r.json() threw, hiding the real reason and hiding a save
that had succeeded server-side.

Root cause: cage/object-suggest POSTs were the ONLY absolute "/api/..."
fetches in the panel. Every other panel fetch is relative ("api/status",
"settings", "answer"). Under HA Ingress the panel lives at
/api/hassio_ingress/<token>/, so an absolute "/api/..." resolves to HA
core, not the add-on — the reply is not the add-on's JSON, r.json()
throws, and the generic catch fires. A stale token alone cannot be the
generic catch (server answers 403 with JSON "invalid form token"), and
a missing frame cannot be it either (server answers 400 JSON
"No picture yet").

Fix, both builds:
- All four cage/object-suggest POSTs are now relative paths
  (api/cage-objects/save, /rebaseline, /remove, api/object-suggest/check).
- New cagePost() helper: JSON-safe parsing, real HTTP status on a
  non-JSON reply, one token-stale retry after refreshing FORM_TOKEN
  from api/status.
- New recoverCageSave() — the better way, same pattern settings and
  Zones saves already use in recoverSave(): on a lost reply, poll
  api/status (up to 24 s only while the panel itself is unreachable),
  refresh the token, check whether the object landed in
  status.cage_objects, report "Saved — ... is in the list now" if it
  did, retry once with the fresh token if the panel answers and it
  did not, then report the real reason fast (network vs non-JSON
  HTTP status vs server message). A saved-but-lost object is no
  longer hidden, and the rectangle is kept on failure so the owner
  does not have to re-draw it.
- Same JSON-safe handling for rebaseline/remove/object-suggest, and
  a Zones-pending name-clash hint (a Zones mark named Rock pending at
  the same time as a cage object named Rock is separate — save zones
  or Cancel it there, so you do not end up with two Rocks).
- The top black box in the screenshot is not app code: Zones and Cage
  drawers are separate panelboxes stacked vertically and do not
  overlap in the DOM.

Unchanged: cage baseline logic, dragon detection, AI toggles,
dragon-only, MQTT, object suggester behaviour.

Tests: new test_cage_save_fix.py in both builds (5 tests), plus full
suites on the exact push tree.


## 1.12.30 — Zones: on-demand object suggester (YOLOX-Nano, bowl only)

Separate Object AI update, as the owner directed (not in 1.12.29).
Zones -> Cage objects gains a "Check objects" button. Tapping it runs
a small YOLOX-Nano COCO model ONCE on the latest frame — never per
frame, never from the panel tick, never from update()/status(), and
at most once per 30 seconds (a second tap inside 30 s returns the
cached result).

- Suggestion only: it can only suggest dishes (COCO bowl, index 45)
  for a drawn object whose box contains a bowl detection centre.
  It never renames, moves, deletes or re-baselines a user-drawn
  object — the owner's drawn name stays authoritative.
- Rocks, basket, branch and cinder blocks have NO COCO class and
  are never suggested; they stay drawn-baseline only.
- Bowl detection is UNPROVEN on a real cage frame (a museum-bowl
  studio photo did not detect at >=0.30) — every suggestion is
  labelled "Suggestion only — not confirmed" until the owner
  tests it on a real cage frame.
- Critical preprocessing: this ONNX export expects raw 0-255 float
  input, NOT 0-1 — feeding /255 silently kills it. Preprocessing
  is pinned by test and never divides by 255.
- Model: YOLOX-Nano, Apache-2.0 (Megvii), 416x416, 0.91M params,
  1.08 GFLOPs, shipped as app/yolox_nano.onnx in both builds,
  SHA-256 c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d.
  Legacy load verified under onnxruntime 1.17.3 + numpy 1.26.4 on
  VM; real Felisha hardware test is still owed, and on armv7
  (no onnxruntime wheel) the button reports "not available"
  instead of breaking the panel.
- Dragon detection, cage baselines, Zones, AI toggles, dragon-only,
  Learn/Live/Teach and MQTT discovery are untouched. No new MQTT
  entity in this release.

Tests: new test_object_suggest.py in both builds (12 tests), plus
full suites on the exact push tree.


## 1.12.29 — Zones: cage objects (baseline memory, no object AI yet)

Owner request (2026-10-26): Zones should remember the objects in the cage, so if one gets moved the app knows it was moved / what the object is. Built on top of the existing Zones tab (basking/hide/feed rectangles + activity, untouched).

- Zones tab gains a "Cage objects" panelbox below the zones drawer, with its own drag-a-rectangle drawer on the latest frame.jpg. Drag a rectangle around something, name it, Save object. List shows each object: In place / Moved / Not seen / No baseline yet.
- How it remembers: each object stores its box + a baseline signature (patch mean colour minus whole-frame mean, so a uniform brightness change alone does not read as "moved"). On every new non-frozen frame the panel re-checks: Moved = box picture changed AND a similar patch found elsewhere (new place reported); Not seen = box changed, no similar patch found anywhere. A status only flips after 2 consecutive scans agree, so Spike walking past does not cry "moved".
- "This is where it is now": drag a rectangle where the object is now, tap that button — its box moves there and it takes a fresh baseline, so the alert stops. Remove forgets an object.
- Storage is its own file /share/animal_detector/cage_objects.json — never zones_json, never activity. Missing/malformed file loads as empty. Panel-only: no new MQTT/HA entity in this release (HA automations on "object moved" would need a new MQTT discovery entity — flagged as follow-up, deliberately left out so existing discovery is not disturbed).
- Honest limits, shown in the panel hint: the model only knows bearded_dragon (+ heating_lamp output, filtered out in 1.12.27). It does NOT AI-identify a water bowl, branch, etc. Identity = the owner's name + drawn box; "moved" = patch change + similar patch elsewhere, not re-identification. Works only because the camera is fixed in one position — move the camera and every baseline is wrong, re-mark. "Not seen" can also mean Spike is standing in front of it, it is covered, or the light changed a lot.
- Object AI (YOLO11n COCO etc.) is NOT in this push — that is a separate future update, as the owner directed.

Tests: new test_cage_objects.py in both builds (16 tests), plus full suites on the exact push tree.


## 1.12.28 — AI toggle switches in one Settings card (switches only)

Owner request (2026-10-26): AI setting toggles were scattered — Learning in Teach -> Learn, Activity tracking in Presence -> Behaviour history — "everything is not everywhere". Narrowed scope per owner correction: switches ONLY.

- New Settings card "AI toggles" holds the two AI on/off switches that used to live in other tabs: Learning on/off and Activity tracking on/off, with their old ids, old endpoints (/api/learn/toggle, /api/activity/toggle) and old Supervisor-options paths, so there is still one source of truth per switch. They have no name attribute, so a Settings save can never carry or clear them.
- Old spots now show a pointer ("now in Settings -> AI toggles") instead of a duplicate switch. Model choice (v1/v3 + Download), Kaggle sign-in, and Prepare/Start/Approve buttons were NOT moved and stay where they were. AI detection on/off is not a switch: it is derived from the model choice (None — motion only vs a model file), so there is no third switch to move.
- Status texts stay in their old spots; only the switches moved. Dragon-only (1.12.27) and 1.12.26 lamp-card filter preserved.
- Object AI (YOLO11n COCO etc.) is NOT in this push — that is a separate future update.

Tests: new test_ai_toggles.py in both builds, plus full suites on the exact push tree.


## 1.12.27 — Dragon-only: heating_lamp removed from detection, MQTT and panel

Owner (2026-10-26): "No to get the heating lamp stuff. It's the bearded dragon it's supposed to be" — after 1.12.26 removed only the Presence card, the owner wants the lamp gone entirely. The app is dragon-only now.

Removed now, both builds:
- Worker: lamp detections are dropped before the panel overlay, unsure candidate, presence loop, tracker, snapshots and Teach ask; Worker.classes drops heating_lamp, so status/presence/activity carry bearded_dragon only (motion fallback untouched).
- MQTT: MqttPublisher drops heating_lamp from its class list, so no lamp discovery config, state, last_seen or attributes entities are created — old lamp entities already in HA are orphans and should be removed by hand in HA's MQTT integration.
- Panel: "Looking for" / "Classes" lists show bearded_dragon only; the 1.12.26 Presence-card filter is kept as defence in depth.

NOT removed yet, honestly: the v1/v3 ONNX files still contain a lamp output class, and the labelmap still lists both classes — the detector refuses to load if the labelmap count does not match the model, and Learn's dataset/model classes (learn.py CLASSES) are unchanged for the same reason. Full removal needs a dragon-only retrained model (dataset stripped to one class, new data.yaml, gate + owner approval) — a follow-up Learn task, not this release. Until then lamp output is ignored in code, never published or shown.

Owner test: update to 1.12.27, Presence/detection shows bearded_dragon only, no lamp entities/cards/lines; HA MQTT orphans for heating_lamp removed by hand if they linger.

Tests: new test_dragon_only.py in both builds (5 tests), updated worker/panel tests to dragon-only expectations, plus full suites on the exact push tree.


## 1.12.26 — Heating-lamp presence card removed (panel only)

Owner request (2026-10-26): the Presence tab showed a heating_lamp card saying "Not seen" with a "Last seen" line, and the owner asked to get rid of it, clarifying "you have no way to put the settings in there so get rid of it" — i.e. no settings toggle for tracked classes, just remove the card.

Verified first: there is no user-facing tracked-classes setting to use instead ("No classes tracked" in reports is just the status classes list being empty, not a setting), and no such setting was added.

Fix, panel only, both builds: the Presence-tab card list now filters heating_lamp out before rendering, so only the bearded_dragon card remains — no heating_lamp "Not seen", no "Last seen" line for the lamp. heating_lamp stays a model class: detection, MQTT, presence logic, lamp-alone-never-asks, lessons and Learn are untouched, and the status feed still carries both classes (the filter lives only in the JS card renderer). Presence-change events history is untouched (history, not a card).

Owner test: update to 1.12.26, Presence tab shows the bearded_dragon card only, heating_lamp Not seen / Last seen gone, detection/lessons/Learn unchanged.

Tests: new test_presence_lamp_card.py in both builds (5 tests: card filter present, shipped filter expression run in node keeps only bearded_dragon, model still has heating_lamp, no tracked-classes setting added, status still emits both classes), plus full suites on the exact push tree.



## 1.12.26 — Heating-lamp presence card removed (panel only)

Owner request (2026-10-26): the Presence tab showed a heating_lamp card saying "Not seen" with a "Last seen" line, and the owner asked to get rid of it, clarifying "you have no way to put the settings in there so get rid of it" — i.e. no settings toggle for tracked classes, just remove the card.

Verified first: there is no user-facing tracked-classes setting to use instead ("No classes tracked" in reports is just the status classes list being empty, not a setting), and no such setting was added.

Fix, panel only, both builds: the Presence-tab card list now filters heating_lamp out before rendering, so only the bearded_dragon card remains — no heating_lamp "Not seen", no "Last seen" line for the lamp. heating_lamp stays a model class: detection, MQTT, presence logic, lamp-alone-never-asks, lessons and Learn are untouched, and the status feed still carries both classes (the filter lives only in the JS card renderer). Presence-change events history is untouched (history, not a card).

Owner test: update to 1.12.26, Presence tab shows the bearded_dragon card only, heating_lamp Not seen / Last seen gone, detection/lessons/Learn unchanged.

Tests: new test_presence_lamp_card.py in both builds (5 tests: card filter present, shipped filter expression run in node keeps only bearded_dragon, model still has heating_lamp, no tracked-classes setting added, status still emits both classes), plus full suites on the exact push tree.


## 1.12.25 — Learn cycle actually works + Learn bug report

The Learn/Kaggle cycle that sends learning pictures off to Kaggle could not complete a normal Prepare -> Start run, even with a seeded private dataset. Root cause (D, the first-cycle blocker): run_train_cycle overwrote learn state status to "training" BEFORE checking whether a panel-prepared package existed, so the prepared check (status == "prepared") was always False — every Prepare -> Start cycle re-merged, found zero new lessons because the watermark had already advanced, and failed "no new lessons to train on". The panel then showed only the generic "The last cycle failed — check the status and try again.", while the real reason sat in learn state last_error, which nothing rendered, and the worker discarded the cycle result, so a normal failure was silent in the log too.

Fixes, both builds:
- D: the prepared check is captured BEFORE status is overwritten to "training", so a staged package is actually used. Recovery for a package already clobbered by a pre-1.12.25 second Prepare (state merged=0 but staged files still on disk): the cycle counts the staged images instead of failing outright.
- B: a second Prepare no longer overwrites a good package with merged=0 — it keeps the previous package and says so ("No new lessons since the last package — keeping the previous package..."). A zero-lesson Prepare with no good package to keep refuses instead of pretending a 0-lesson package is ready.
- C: a restart mid-cycle no longer wedges the cycle forever: Worker startup clears a stale cycle (cycle_running + status training) to failed with last_error "interrupted by restart" and releases the lock, instead of every later Start refusing "already running". A half-known Kaggle state is never auto-resumed.
- A: diagnosability — the Teach -> Learn status line now appends the real last_error plus gate reasons when a cycle fails, and Worker._run_learn_cycle logs the terminal cycle result (status + safe reason, never a key).
- Learn bug report: a new "Copy Learn report" button in Teach -> Learn (same clipboard pattern as Live tab "Copy full report") copies a plain-text report safe to paste to Muse: Learn on/off, signed in as username only, Kaggle key set yes/no only (never the value, never a fragment, and the key's field name is not printed), cycle status, last_error + gate reasons when failed, package {merged, skipped, rebox_queue, days}, cycle {run_slug, attempt, step, dataset_version}, lesson counts (yes/no/boxed, waiting), dataset ref (username/animal-detector-dataset), running model version, add-on version, timestamp. A running cycle reports running + step, never a stale failed line; no Learn state yet is reported honestly, not with invented numbers.
- Audit of the rest of the cycle with an existing private dataset (verified 2026-10-26: Krisrice420/animal-detector-dataset, Private, Version 1, 37.37 MB, 1,392 files — DatasetMissing is ruled out, no PC seed work): saved-key handling (worker config holds the real key; panel only ever holds the masked marker), privacy verification (fail-closed, unchanged — a public/ambiguous dataset still aborts before any upload), version polling, kernel push/poll, output download, and gate were checked and needed no change; the v3 model download is separate (GitHub release asset, no Kaggle) and is untouched by this fix.
- Also corrected stale text: Approve with no candidate now says "start a retrain cycle first" instead of claiming training execution is still being built.

Owner test: update to 1.12.25, Teach -> Learn, Prepare ONCE, Start ONCE (do not tap Prepare again first). If it succeeds it proceeds to Kaggle training and asks approval before installing anything; if it fails, the Learn status line now shows the real reason — tap "Copy Learn report" and paste it to Muse instead of describing it from memory. A second Prepare after a good first Prepare must now say it is keeping the previous package, not "Package ready: 0 lessons".

Tests: new test_learn_cycle_fix.py in both builds (11 tests: prepared package used, clobbered package recovery, stale-cycle clear, cycle-result logging, second Prepare keeps package, zero-lesson Prepare refuses, status carries last_error, JS renders last_error, Learn report failed/running/never-run), plus full suites on the exact push tree.


## 1.12.24 — Teach live card in HTTP-JPEG mode

Owner screenshots 2026-10-26 12:51 NDT, Teach tab: "Live view isn't available right now" while Camera OK was green and detection was reading HTTP-JPEG frames fine; the owner then clarified the stopped feed was the Teach live card. Root cause: HTTP-JPEG mode has no live source object (live_source None, live False, live_mode "none") because it polls single frames and holds no stream. The main Live hero was adapted in 1.12.18 to show the latest polled frame.jpg labelled by frame time, but the Teach card was not: renderTeachLive mapped live_mode "none" to "nolive", which renders exactly that message. liveTarget also required s.live, so the 1.12.21 live AI ask never fired in HTTP-JPEG mode, and freeze_live_frame returned None (no live source), so a live draw would have failed.

Now, HTTP-JPEG mode only: the Teach card shows the latest polled frame.jpg, refreshed on the tick, labelled "Latest frame — HTTP-JPEG — <frame time>" with frame-paired boxes (stream=false). Never "LIVE", never live.mjpg, never "Live through RTSP stream". With no frame yet it shows "No frame yet — HTTP-JPEG polling" (no broken image) and rebuilds to the frame automatically on the first good frame. The live AI ask now fires on a frame-paired threshold-passing bearded_dragon detection on the latest polled frame (same one-ask-per-moment suppression, lamp alone never asks, unsure path unchanged), with ask meta "In the latest HTTP-JPEG frame". The draw freezes the latest polled frame via freeze_live_frame's HTTP-JPEG fallback, so the draw is on exactly the frame the ask was about; no frame means no faked picture, as before. RTSP / Home Assistant modes unchanged: live.mjpg stream, parser rescue, snapshots fallback, nolive only when truly no source. HTTP-JPEG tolerance (1.12.23), Learn toggle (1.12.20), live ask RTSP path (1.12.21), activity toggle (1.12.22) intact.

Tests: new test_teach_http_jpeg.py in both builds, plus full suites on the exact push tree.

## 1.12.23 — HTTP-JPEG transient tolerance (go2rtc 500s no longer flip the source)

Owner logs 2026-10-26: go2rtc's frame.jpeg returned HTTP 500 at 00:17:31, 00:19:58 and 00:27:04, and the detector flipped http_jpeg -> no frame each time, then back 2-4s later on the next good poll. The detector already handled those gaps correctly (no false absence published, recovery on the next poll), but the source flip-flop in the log, the panel source history, and the panel/diagnostics status was the flicker the owner saw.

Now, in http_jpeg mode only and only after at least one good frame, 1-2 consecutive failed polls (HTTP 500, timeout, connection error, invalid JPEG) are transient: the source stays http_jpeg, the panel/diagnostics status stays "Connected — receiving frames", the last good frame stays the displayed frame, presence stays as last published, and no "no frame" source-change entry is logged. At 3 consecutive failures (offline_threshold, the same threshold that already opened the camera-offline bout and notification, ~6s at the default 2s http_jpeg_scan_interval) the gap is declared: source flips to no frame, status to unavailable, exactly as before, and a sustained failure still publishes nothing and never falls back to RTSP or Home Assistant. Recovery is immediate on the first good frame after any gap, transient or declared. Before the first good frame there is no last frame to keep, so a failure is never transient. Frozen-feed logic (60s identical frames) is unchanged, and RTSP / Home Assistant modes are unchanged — their first failure still flips immediately. Panel ConnectionResetError noise is separate and untouched: webui.py already catches BrokenPipeError/ConnectionResetError from a viewer closing the panel page and ignores it; that path never reaches the camera fetch, so it was never a camera failure.

Tests: new test_http_jpeg_tolerant.py in both builds (single 500 does not flip, 2 still transient, 3rd declares unavailable, recovery on first good frame, first-ever failure not transient, helper is http_jpeg-only), plus full suites on the exact ready-to-push tree. Learn toggle (1.12.20), live ask (1.12.21) and activity toggle (1.12.22) are unchanged. NOT pushed: this tree is held locally at the owner's instruction — GitHub main stays 1.12.22 until approved.

## 1.12.22 — Activity tracking ON/OFF toggle in the Presence tab

The panel only ever *showed* activity tracking's result — "Activity tracking is off." in Today at a glance and in the full report — but the only way to flip it was the add-on's Configuration tab, because activity_enabled is one of the 12 Detection / Zones & behaviour / AI model options deliberately fenced out of the panel Settings form (an absent bool on a Settings save would otherwise clear it). Now the Presence tab's Behaviour history section has a visible "Activity tracking on" toggle, following the Learn toggle pattern (1.12.20): it posts ONLY activity_enabled to a new token-guarded /api/activity/toggle endpoint, saved through the same Supervisor options path (deferred restart), so it persists across restart and the status/diagnostics/full-report text updates immediately (off -> on, and back). Turning it on starts recording behaviour history going forward — it does not backfill the past, since main.py only creates the ActivityTracker when activity_enabled is true at startup. Turning it off stops recording (tracker never created, no activity traffic) while detection, presence, lessons, Learn, HTTP-JPEG, GPU decode_mode, and the hero/Teach parsers keep working exactly as before. The other 11 fenced options stay fenced, and a Settings save that does not carry activity_enabled still leaves it untouched.


## 1.12.21 — Live AI ask in Teach (no standalone draw button)

When the live AI spots Spike, the Teach ask spot now asks "Is this Spike?" about the live view right now — not only when the detector is unsure. A threshold-passing bearded_dragon detection asks "the AI thinks this is Spike — is that right?", and the old unsure-band live candidate still asks with its "not sure enough" caption. Buttons are That's Spike / No / He's there — draw the box (frozen liveframe.jpg, drag, Save, same filing as before). One ask per live moment: answering a live ask suppresses it until Spike leaves the live view and returns, so a continuing presence never re-asks every tick. A heating_lamp detection alone never asks "Is this Spike?". Uncertain-still and snapshot ask flows are untouched, and there is no standalone "Draw a box on the live view" button cluttering the Teach live card — drawing stays inside the AI ask, as the user corrected. Learn toggle (1.12.20) and snapshots (1.12.19) are unchanged.

## 1.12.20 — Learning ON/OFF toggle in the Learn section

The Learn section said "Signed in, but learning is off — turn it on separately", but there was no control in the panel to turn it on: learn_enabled was deliberately excluded from the Settings form (to avoid an absent bool clearing it on save), and the Learn form only carried username + API key. So a signed-in user could never enable learning from the panel, and Start retrain could never send anything. Now the Learn section itself has a visible "Learning on" toggle next to the status line. It flips learn_enabled through the same Supervisor options path as sign-in (deferred restart), so it persists across restart and the status text updates immediately. Turning it on does not start training by itself and does not auto-promote — it only enables the Learn cycle; Prepare / Start retrain / manual Approve still apply. Turning it off stops sending learning pictures, and Start retrain now refuses at once with a plain message instead of saying "started" and failing silently in the background thread. Also fixed the stale "training from the panel is still being built" text after Prepare: Start retrain exists (worker thread, Kaggle GPU) and is the next step. Other blockers unchanged and stated plainly: a first-ever cycle still needs a private Kaggle dataset seeded once (Kaggle user / animal-detector-dataset) — without it Start fails with "No private dataset exists yet"; manual Start bypasses the 100-new / 60-boxed / 20-day automatic trigger, but not the learning-ON + signed-in gate.

## 1.12.19 — Snapshots off the front page; taught snapshots leave the Teach queue

The Snapshots gallery is removed from the Live tab only, at the owner's request — it already lives in a training spot (Teach tab, teachsnaps, with Teach buttons), so the front page no longer duplicates it. The shared gallery renderer now feeds teachsnaps only, and snapshot saving (evidence files written after detection-state changes) is untouched.

Teach snapshots are now a to-teach queue, not an archive: a snapshot taught (Teach button -> outline/yes/no -> lesson saved, any verdict) leaves the Teach list on the next status tick and stays gone on reload, to make room for new motion snapshots, which keep arriving normally. Taught is derived from the lessons index (verdicts.jsonl source_frame basename), so pictures taught before this fix also disappear on next load if they match a lesson. The snapshot file itself stays on disk — only the gallery list excludes it. A lesson that cannot be matched (corrupt index line, missing source, renamed/deleted file) hides nothing, never on a guess. Because the camera is fixed, new pictures look almost identical to old ones — the timestamp under each picture (now bold, primary-colour) is what proves which is new; every picture left in the list is still to teach. Hero/live, Teach live rescue, HTTP-JPEG source, and GPU decode_mode are unchanged.

## 1.12.18 — HTTP-JPEG camera source (go2rtc frame.jpeg)

New explicit inference source `http_jpeg`: poll a configured HTTP/HTTPS JPEG URL every `http_jpeg_scan_interval` seconds (default 2s) and run inference on the returned JPEG — no RTSP/ffmpeg reader, no extra camera stream slot, lower steady CPU/RAM on old two-core hardware. Default `snapshot_url` is Spike's go2rtc endpoint `http://10.0.0.3:1984/api/frame.jpeg?src=spikecam` (editable, shown exactly in Settings/diagnostics/full report; only a credential inside a URL is redacted in log/error output). Requires HTTP 200 + valid JPEG; timeout/non-200/invalid JPEG reports the camera unavailable with no false absence; an identical image past `http_jpeg_frozen_seconds` (default 60s) is reported frozen, not fresh evidence, with immediate recovery on a changed image. Never falls back to RTSP or Home Assistant. `source_mode` stays explicit (default still `direct_rtsp` — existing installs are not silently switched); saved event snapshots remain separate evidence files.

## 1.12.17 (2026-10-25) — Teach live card rescue + frozen/slow live fix

- Teach live card (both builds): the v1.12.16 hero rescue is now
  applied to Teach too. A Teach <img> MJPEG error, or a silent
  0-width MJPEG past the 5s proof window, starts the Teach parser
  (same mjpegExtractFrames logic, live-rate blob frames, hint
  still "Live through RTSP stream") instead of flipping straight
  to Snapshots. Snapshots come only after the parser also fails,
  and the live picture is kept while the still warms, promoted
  only once it decodes. Teach livewrap has a 200px min-height
  floor, so a swap can never collapse the card.
- Frozen live (both builds): a parser stream that ended used to
  freeze the hero on its last frame forever, chip LIVE, status
  fresh -- the parser-owned branch returned without a staleness
  check. Now a parser frame stale past 10s restarts the parser
  (30s abort if running yet stale). A decoded-then-stalled plain
  <img> (no part times are visible to JS) gets a 60s safeguard:
  the parser is tried, promoting only on its first frame, so a
  healthy img is never removed for a failed parser.
- Slow live: the source is 2 fps by design (ffmpeg fps=2), so
  "live" is 2 fps, never 30 fps -- that is not a bug to chase
  in the panel. What the panel did add: blob only the newest
  frame of a buffered chunk (no blob churn on bursts), and run
  a parser only on its own tab (Live parser on Live, Teach
  parser on Teach) -- render() ticks every tab every 3s, so an
  ungated Teach parser would have doubled the hero parser.
  Aborting a parser for a tab switch sets no backoff, so
  returning to a tab retries at once.
- Teach draw-the-box unchanged: filing still freezes a
  liveframe.jpg frame with its freeze id; the rescue changes
  only what picture is shown, never what frame gets filed.
- No server stream change, no GPU/VA-API change (GPU decode
  switch from 1.12.16 intact), no MQTT/Learn/Kaggle change.

## 1.12.16 (2026-10-25) — live feed stays live

- Live-feed fix (both builds): hero never leaves the page — min-height
  floor + pinHeroHeight, every transition warms the next picture hidden
  and promotes it only once decoded, so no collapse / page jump on
  stills->live, live->stills, or stills refresh. Warm-swapped stream
  born-ended bug fixed (promoted stream is born live, not ended).
- Ingress MJPEG rescue: when a plain <img src=live.mjpg> cannot decode
  (Supervisor strips the multipart boundary from Content-Type), the
  page fetches the same live.mjpg body itself and parses JPEG frames
  (mjpegExtractFrames / runLiveParser) as a live blob img — live-rate
  video from live.mjpg, chip still ● LIVE, not scan-rate stills and
  not the snaps gallery. Stills (frame.jpg) remain only the fallback
  when s.live is false, chip Latest frame / Snapshots, as before.
- No chunked-framing revert, no server stream change, no Teach card
  change, no GPU/VA-API change in this build.

# Changelog

## 1.12.15 (2026-10-25) — audit fixes: blank-camera MQTT, README rename/docs, watchdog wording

- MQTT (audit H2, was still broken in 1.12.14): in default direct_rtsp mode
  camera_entity is blank, and MqttPublisher used to build node="" ->
  device_id "animal_detector_", topics "animal_detector//bearded_dragon/state"
  (empty topic level) and discovery "homeassistant/binary_sensor/
  _bearded_dragon/config", with a device name ending in a space. Now a
  blank/whitespace-only entity falls back to node "direct_rtsp":
  device_id "animal_detector_direct_rtsp", topics
  "animal_detector/direct_rtsp/<class>/state", device name
  "Bearded Dragon Detector (Direct RTSP)". A real entity id is
  unchanged. Note: an install that already created the broken
  entities will get new well-formed ones; remove the old orphans
  from HA's MQTT integration by hand.
- README (audit H3/H5, was still stale in 1.12.14): title, sidebar
  and install step renamed Animal Detector -> Bearded Dragon
  Detector; How it works now says detection reads the RTSP stream
  directly by default (HA camera is the alternative), not
  Home Assistant camera_proxy as the default, and not an RTSP
  live-view-only override; removed broken docs/ links
  (INSTALL_AND_LIVE_TEST.md, ACTIVITY_AND_DASHBOARD.md are not
  in this tree) and the stale "99 tests" count claim; security
  section now states the RTSP URL is held in direct mode and no
  camera credentials are held in HA camera mode.
- Rename (audit H5): Kaggle dataset title/README in
  app/kaggle_cycle.py renamed Animal Detector Dataset ->
  Bearded Dragon Detector Dataset, so test_no_animal_detector_
  display_name_left passes. The Kaggle dataset slug
  "animal-detector-dataset" is deliberately UNCHANGED — it is the
  dataset identifier the cycle syncs against, not a display name.
- Watchdog wording (audit H1, code already fixed in 1.12.10+):
  config.yaml already has watchdog /health and the panel already
  serves /health, but main.py and the README still claimed a
  crash "restarts itself" unconditionally. Both now say plainly:
  auto-restart only if Watchdog is switched on on the add-on's
  Info page AND the panel is on (panel_enabled, default on).
  If either is off, a crash stays stopped until started by hand.
- Honest limits: no real VA-API/Supervisor test in this push;
  GPU build gets the same three code fixes (see its changelog).


## 1.12.13 (UNRELEASED — live stays live, snaps stay separate)

Owner correction: the 1.12.12 stills fallback trades permanent
black for visible in-and-out cycling, and that breaks the Teach
workflow — the live view has to STAY a live view so a box can be
drawn on Spike in it. Live and snaps are separate views.

- Hero: a live stream that ends after delivering frames no
  longer retires to stills. Instead the hero warms up a
  replacement stream in the background (hidden) and swaps to it
  the moment its first frame decodes, while the old img stays
  visible with its last frame — no blank, no pill change, no
  stills interlude. Retires and the 60s stills park now apply
  only to empty deaths (a stream that ends before showing
  anything, or a replacement that never delivers) and to a
  source that stays dead past 90s — the cases where there is
  genuinely no live video to show.
- Honest limit: this makes the VIEW stay live; it does not by
  itself stop the underlying response from ending after
  seconds (that killer is still unproven — proxy, browser, or
  source). Between streams the picture briefly freezes on the
  last frame while the replacement warms up. If the proxy ends
  every stream before it shows anything, the stills park still
  applies as the last resort.

## 1.12.12 (UNRELEASED — fixes the proven hero recovery bug)

1.12.11 was a local-only experiment (stall fallback) that never
shipped and is superseded by this version; GitHub goes from
1.12.10 straight to 1.12.12.

- Hero: a live img whose stream ended cleanly while status still
  says live now retires to stills, and the next live tick
  re-creates the stream — instead of sitting frozen forever
  (the `liveImgEnded` flag was recorded but no branch ever acted
  on it, and a flapping source kept the dead img indefinitely).
  Guards: only ends arriving at least 2s after creation count
  (a `load` firing on the first part cannot retire a healthy
  stream), and three ended retires inside 60s park the hero on
  stills for 60s before the next live attempt (a proxy that ends
  every stream cannot flap live/stills every few seconds).
- Honest limit: this fixes stuck-black AFTER a clean stream end.
  It does not fix a stream that never decodes a single part
  (the unproven ingress-boundary hypothesis) — that case never
  fires `load`, so there is no end flag to act on. The
  investigation build (1.12.10-investigate) is still how that
  case gets proven or killed.

## 1.12.10 (2026-10-25) — Learn on its own (rebased onto 1.12.9)

The full Learn cycle is in this version — trigger, package,
train, gate, approve/rollback — built on top of 1.12.9 (the
other guy's live-stream fix), after he pushed 1.12.9 first.
No real Kaggle run has proven the cycle yet, so the first
cycle still has to be supervised with manual approval.

- Worker daily trigger check (`learn.daily_trigger_check`,
  called from the worker loop, never from detection): runs
  only when learning is enabled AND signed in (username +
  key in the worker's own config — the panel never holds the
  real key, so it cannot run this check), at most once per
  calendar day. On fire it only records "triggered" + the
  trigger counts in the learn state; the panel shows it.
- Teach tab cycle buttons (all form-token guarded):
  Prepare package (stages a local train/valid/test +
  data.yaml package from filed lessons via the existing
  merge rules — boxed + no only, yes goes to the re-box
  queue, unanswered/uncertain never counts — and advances
  the watermark), Approve new model (installs a trained
  candidate via SHA-verified new versioned file + Settings
  writer restart; refuses with no candidate), Reject
  candidate (installs nothing), Roll back model (restores
  the previous model via the Settings writer path).
- Watchdog (audit H1): config.yaml now defines
  `watchdog: "http://[HOST]:[PORT:8099]/health"` and the
  panel serves bare `GET /health` → `ok` (no state, no auth,
  nothing to leak). Supervisor probes the container IP +
  container port, so no host ports mapping is needed — but
  two conditions the owner must know: the Watchdog toggle
  on the add-on's Info page must be switched on (defining
  the URL alone does not turn it on), and the panel must
  stay on (with panel_enabled=false nothing listens on
  8099 and the probe would fail permanently). One limit
  stays: if a restart itself is refused, the add-on keeps
  running on old settings — watchdog only recovers a
  container that actually went down.
- Train cycle (the middle of Learn, built but NOT yet
  proven on a real Kaggle run — the first supervised cycle
  is still required before any auto-promote): a new
  `app/kaggle_cycle.py` orchestrator + `app/kaggle_train.py`
  script kernel + `app/evaluate.py` ONNX evaluator. The
  cycle syncs ONE cumulative private dataset (download
  current, overlay new lessons without overwriting a stem,
  re-validate, version — and it polls until the new version
  is live before pushing, because kernel metadata has no
  version field), pushes a script kernel (GPU, fresh slug
  per cycle, max 2 attempts — attempt 2 is a full retrain),
  polls to COMPLETE, downloads exactly best.onnx +
  run_summary.json, and verifies SHA, 32 MB cap, and the
  staged data.yaml hash before the gate. The gate compares
  kernel ONNX numbers against the running ONNX numbers on
  the SAME packaged test split (same spec, same threshold,
  same stems — both sides apply the same 200-image
  subsample cap), via the existing promotion gate: PASS or
  NEEDS_HUMAN_REVIEW lands in "awaiting approval" for the
  panel Approve button; REFUSE installs nothing. A "Start
  retrain" button in the Teach tab triggers the worker's
  background cycle (the panel never holds the real key, so
  it cannot run the cycle itself). If no private dataset
  exists yet, the cycle fails cleanly telling the owner to
  seed it from the PC route first — it never trains on
  lessons alone.
- Honest limits, still open: no real Kaggle GPU run has
  proven this cycle end to end (kernel mount timing, GPU
  quota, and evaluator agreement on real model outputs are
  all unverified until the first supervised run); the
  armv7 image build itself has not been run here either
  (the sdist pure-PyYAML build is proven by build logic,
  not by an armv7 build) — that build test is owed before
  the armv7 CLI is described as proven.
- armv7 (v1.12.9, correcting v1.12.8): kaggle==2.2.5 +
  PyYAML==6.0.3 pinned in requirements-armv7.txt — pip
  falls back to the PyYAML sdist and builds it pure-Python
  with no compiler, so the armv7 build does not fail on it.
  And Test login no longer dead-ends on a missing CLI: it
  falls back to a stdlib Kaggle status probe (a GET on a
  slug that cannot exist, Basic auth) where 401 means the
  key was rejected and any other code means accepted —
  a stronger check than the CLI list, which passes with a
  fake key. Caveat, stated in code: the valid-key half is
  inference from dummy-key 401s, not an observation with a
  real key — confirm once with a real key in the panel.

## 1.12.9

- Live stream fixed at the source: the live video now streams
  over Transfer-Encoding: chunked instead of the close-delimited
  form (Connection: close, ends at EOF). Chunked is the standard
  HTTP/1.1 streaming format — each multipart part goes out as one
  chunk, and a clean end is the terminating 0-chunk. The
  close-delimited form was the only response-visible change since
  the video streamed steadily in the panel (the stream code was
  identical from v1.11.0 through v1.12.1), and the prime suspect
  for live.mjpg never displaying through Ingress on 1.12.5 while
  the server provably served it. Keep-alive stays on, so after a
  clean end the connection is still usable for the next request.
  The v1.12.5 keepalive (re-send the last frame through gaps)
  and the 30-second send timeout are unchanged, and the v1.12.7
  hero fallback is unchanged: a live failure still falls back to
  the newest still at once.
- Clean stream end lands the hero on the newest still, never
  frozen: a browser fires `load` (not `error`) when a chunked
  response completes cleanly, and v1.12.5's "the img fires
  onerror when the stream ends" was only ever server-verified.
  The live img now has an onload handler — if the status already
  says the source is not live, it falls back to the newest still
  at once, exactly like a failed load; if the status still says
  live, it only records the end (tearing the img down there
  would spin a reload loop if a browser fires load per part).
  Backstop: a live img whose source has stayed dead past 90
  seconds (past any single reconnect gap, backoff cap 60s)
  retires to the newest still on the next tick. During that
  window the hero shows the newest frame with the pill saying
  the feed is stale/unreachable — honest, not a fake live feed.
  A clean end only happens on terminal source failure (or panel
  shutdown), which does not self-recover, so no resumed frames
  are missed. The Teach live card is unchanged (its stream
  benefits from chunked delivery; its own clean-end handling is
  a follow-up, not this build).
- Ingress behaviour itself cannot be verified from here (no
  Home Assistant/Supervisor on the build machine) — the owner's
  live test is the final proof. If the video streams steady
  after this update, the close-delimited form was the problem;
  if it still fails, the cause is elsewhere (Ingress config /
  phone browser) and needs observation from his side.
- Panel + stream server only — no detection change, no new
  option, no settings removed or renamed.

## 1.12.8 (2026-10-25)

Kaggle CLI inside the add-on image, so the panel's Test login
can actually run instead of reporting "Kaggle CLI not found
in this image" (the v1.12.6 gap: sign-in saved fine, but the
test had no CLI to run).

- `kaggle==2.2.5` added to requirements.txt and
  requirements-legacy-cpu.txt (pure-Python wheel, Python
  >= 3.11 — verified install + `kaggle datasets list` run).
- Snapshots gallery in the Teach tab too (owner request):
  the same motion snapshots as Live, with the same Teach
  buttons, rendered into the Teach tab right after Teach
  the AI — so a snapshot can be taught on without going
  back to Live. The Live gallery stays where it was.
- Deliberately NOT in requirements-armv7.txt: one transitive
  dependency (PyYAML) ships no armv7l wheel and no
  pure-Python wheel, so pip on armv7 would need a compiler
  this image does not carry. armv7 keeps the CLI-not-found
  message until a different validation path exists there.
- Honest limit, unchanged from v1.12.6: the Test login check
  is a dataset listing, which Kaggle serves even with a
  credentials file present but unproven — it proves the CLI
  can reach Kaggle, it does not strongly prove the key
  itself. Paste the key exactly as it appears in
  kaggle.json. The weekly trigger loop, cycle/approval
  panel endpoints, and watchdog gap are still not in this
  version.
## 1.12.7

- Hero picture fixed: the hero ("Latest frame the detector saw")
  showed the browser's broken-image icon on 1.12.5 even while
  frames flowed (Camera OK, last frame 7 seconds old). The
  fallback only assigned the still's src when frame_at had
  changed since the last fallback — so the second live failure
  inside one 10-second scan cycle created an <img> with no src
  at all. Now a frame img always gets a src when it is created
  or has none; a live failure falls back to the still at once
  (instead of waiting for the next 3-second tick); and a still
  whose own frame.jpg load fails is re-fetched with a fresh
  cache-buster on the next tick. The v1.12.5 keep-through-gap
  rule is unchanged: a live img that has not itself failed still
  stays through a transient gap. Panel JS only — no detection
  change, no new option. /frame.jpg itself was sound (it serves
  the frame whenever the worker has one); the defect was purely
  in the hero fallback. The cause of the live.mjpg load failures
  themselves is not established from the code (no browser network
  log) — the hero no longer depends on the live load succeeding.
- Version skips to 1.12.7: 1.12.6 is the other AI's in-app Learn
  release (pushed to GitHub as head bfcbc6a1), and the held
  sampler build is also numbered 1.12.6 and never shipped — two
  builds must never land under one number. This fix bases on the
  v1.12.6 Learn tree (bfcbc6a1) so it does not revert Learn.

## 1.12.6 (2026-10-25)

In-app Kaggle login for "Learn on its own" (the add-on panel,
not a PC script, not a new Home Assistant login — the panel
is already behind Home Assistant Ingress login).

- New "Sign in to Kaggle" section in the Teach tab: Kaggle
  username + API key form, Test login, and Log out. Kaggle
  has no sign-in popup/OAuth for this API, so the username +
  key form IS the Kaggle login — the panel says so plainly.
  Test login checks exactly what was typed, saves nothing,
  trains nothing, uploads nothing. When connected the panel
  shows "Logged in as <username>" — the key is never shown
  back. Signing in alone does NOT turn learning on; learning
  stays opt-in and off until turned on separately.
- The key lives ONLY in Supervisor options
  (learn_kaggle_username str, learn_kaggle_api_key schema
  password, blank on save = keep). It is never in learn
  state, diagnostics, reports, exports, logs, or any panel
  response — only "set" / "not set" is ever shown. The panel
  warns in plain words: a Kaggle API key is account-wide,
  Kaggle offers no read-only/scoped key, anyone with Home
  Assistant admin access to this box could in principle use
  it, photos go only to the user's own private Kaggle
  dataset, and the key can be revoked on Kaggle at any time.
- Behind the login: new app/learn.py (trigger, lesson merge,
  promotion gate, SHA-pinned install with rollback, notify
  text), wired into config/schema/selfconfig and fenced in
  the panel so a Settings save can never clear a sign-in.
  Two fixes found while wiring: the Kaggle key is now in
  the panel secret-masking and report secret lists, and
  log out now explicitly clears the key (a blank password
  means "keep" in the options writer, so a blank log out
  would have kept it).
- Not yet in this version: the weekly trigger loop in the
  worker, the panel cycle/approval/rollback endpoints, and
  the Kaggle CLI inside the container image — without the
  CLI a cycle must refuse cleanly, never silently. The PC
  orchestrator in training/auto_retrain/ is not part of
  this release; it stays as a local advanced alternative.
## 1.12.5 (2026-10-25)

- Live stream stays up (owner: "We need it live stream" —
  no switch to refreshing stills). The panel picture
  (/live.mjpg through Ingress) dropped in and out, over and
  over, while the detector feed itself was steady. Three
  defects, all in the stream path:
  - The server went completely silent during any frame gap
    (RTSP reconnect: backoff up to 60s plus the connect
    wait), so an idle connection was free to be killed by a
    proxy or the phone browser. A gap longer than 2s now
    re-sends the last frame, so bytes keep flowing through
    any gap. The part is the newest real frame, never an
    invented one, and the page's own labels already say the
    feed is stale while it lasts.
  - The page tore its own live picture down on any tick
    where the stream flickered not-live (frames stale 10s
    into a gap) and rebuilt it when frames resumed — the
    stream was killed from the browser side on every
    transient gap. The hero and the Teach live card now keep
    their live picture through a transient gap; only the
    picture's own failure falls back to stills.
  - Ending the stream never actually ended it: HTTP/1.1
    keep-alive kept the connection open after the handler
    broke out, so the picture froze on its last frame
    forever instead of falling back. The stream now closes
    its connection when it ends (source truly failed, viewer
    gone, send timed out), so the page sees the end at once
    and its retry path runs.
  - A viewer that stops draining no longer wedges its
    handler thread forever: a 30s send timeout ends the
    stream like a closed one.
  Honest failure stays: a truly dead source still ends the
  stream at once and the page falls back to stills and says
  so. Still a real live MJPEG stream — no stills as the live
  view. The "error" failure flag itself was checked and is
  NOT a drop cause: it is only true when the source thread
  is dead (terminal), never transiently during a reconnect.

## 1.12.4 (2026-10-25)

- VA-API decode toggle (owner's add-on log: every restart spent
  10–20s on a VA-API attempt that could never work — the
  container cannot see the GPU — before falling back to CPU).
  A new switch in Settings (Camera & scanning), "Use VA-API
  hardware decode", OFF by default. OFF means CPU decode only:
  the VA-API probe is skipped entirely, no device is ever
  created, no failed attempt, no restart blackout. ON is the
  old behaviour: probe once, VA-API first, CPU on failure —
  for hosts whose container CAN see a GPU. The panel warns in
  plain words next to the switch: only turn it on if your Home
  Assistant host has a supported GPU (/dev/dri available); on
  older hardware without one, turning it on will break the
  camera feed (no picture) until you turn it off again.
  Decode only — detection behaviour does not change either way.

## 1.12.3 (2026-10-25)

One update, everything in it: the tab bar, the Live-view fix,
the pill fix, the auto-detect removal, the v1/v3 model switch,
and the tab cleanup. Version is 1.12.3, not 1.12.2, because
1.12.2 was pushed while the tree was still being edited — its
shipped webui.py matched neither the suite-tested version nor
the file on disk — so 1.12.3 is the settled release of all of
it, verified as one build (see below).

- Auto-detect is gone, entirely (owner: auto-detect "is f***ing
  everything up"). There are only two ways to find the camera
  now, and the owner finds it himself: Direct RTSP (he pastes
  the RTSP URL) and Home Assistant camera (he types the camera
  entity id). No auto-discovery, no probing, no candidate list,
  no fallback to another camera when the configured one fails
  (only the configured entity is ever tried). A config still
  set to auto-detect does NOT silently pick a camera: the
  add-on stays up, detection waits, and the panel says in plain
  words that auto-detect was removed and he must pick the camera
  himself (URL or entity id). The settings hint says the same.
  Audio detection is unchanged.
- AI model switch in Settings (owner: the v3 work goes in this
  same update). A slim "AI model" menu, v1 or v3. v1 is the
  default AND the fallback: if v3 is picked but its file is
  not downloaded yet, does not match its fingerprint, or the
  box is 32-bit ARM (v3 has no NCNN build), v1 runs instead and
  the panel says why. v3 is the newer 640px retrain (better on
  Spike's photo, lower overall accuracy) as its own versioned
  release asset — it is never written over v1.0.0. The Teach
  spot offers the download for whichever version is picked and
  missing. The download stays pinned and fingerprint-verified,
  one file per version.
- The front page is less congested (owner: "take those columns
  from the main page and put them up there"). Today at a glance,
  Events, Behaviour history and Feeding moved from the Live tab
  to the Presence tab — those are the sections that already had
  a matching tab. Audio & handling, Snapshots, System and
  Diagnostics have no tab, so they stay on Live with the live
  view (hero, latest frame, camera status). No new tabs, no
  section renamed or removed. The sections keep their ids, so
  the status tick still fills them the same way.
- Everything from 1.12.2 is in this release, unchanged: the tab
  bar (Live / Presence / Teach / Zones / Settings, only its own
  section under the bar, pill above it, active tab survives the
  refresh); Settings not on the front page (built on demand
  behind its tab); the Live-view self-heal (a failed live.mjpg
  load falls back to the newest still frame and retries the
  stream after 5 seconds, never a broken picture forever); the
  status pill showing the current frame state.

## 1.12.2 (2026-10-25)

- Panel tab bar (owner's screenshot of v1.12.0 on his phone):
  the top bar (Live / Presence / Teach / Zones / Settings) is
  a real tab bar now — tapping a tab shows ONLY that section,
  right under the bar. Navigation change only: every section
  and all its content is kept, no setting renamed or removed,
  no detection change. The camera status pill stays in the
  header above the bar, visible on every tab, and the active
  tab is highlighted and survives the 3-second status refresh
  (the choice is also remembered across a page reload). The
  bar sticks to the top while a long tab scrolls. No new
  dependencies, plain show/hide.
- Settings is NOT on the front page at all (owner's correction:
  "I don't want it to be on front page"). The front page is
  the viewing stuff only — Live, Presence, Teach, Zones. The
  served page has no settings section; the Settings view is
  built on demand the first time the Settings tab is tapped,
  and a tap pulls a fresh status tick so the menus (starting
  with Camera & scanning) fill in at once. Off its tab the
  view is hidden — never a section to scroll to.
- Live view heals itself (owner's log: the worker had frames
  from 14:32 but the Live tab showed no picture at 14:46).
  The hero img — and the Teach live card's img — were created
  once, so one failed live.mjpg load (a 503 from the
  connecting window, or any transient drop) left a broken
  picture forever while frames flowed. Now a failed load
  falls back to the newest still frame (hero) or the
  snapshots picture (Teach), and the stream is retried after
  5 seconds. No frame at all still says "Waiting for the
  first frame…" in plain words, never a blank that looks
  broken. Panel only — no detection change.
- Status pill shows the CURRENT frame state (owner's 14:32
  log: the pill said "Camera unreachable" while frames were
  starting to flow). The pill used to repeat the last
  detection cycle's verdict, and a cycle can be up to 60s
  old in backoff. Now a flowing live stream (the reader's
  own fresh window, checked on every status tick) or a fresh
  still frame (within the longest gap between cycles) reads
  "Camera OK" even when the last cycle failed; the pill only
  says unreachable when there is no live stream and no fresh
  frame. A frozen picture still reads "Frozen frame", and
  never tried yet still reads "Waiting". Hovering the pill
  shows the source and the last frame time. Panel status
  only — no detection change.
  Version is 1.12.2, not 1.12.1, because 1.12.1 (the
  three-mode schema fix) is already pushed and live — reusing
  its number would ship a different build under a version the
  owner may already have installed.

## 1.12.1 (2026-10-25)

- Fix: the shipped 1.12.0 config.yaml schema listed only two
  source modes (`direct_rtsp|home_assistant_camera`) while
  the code and the panel offered three — the Home Assistant
  Supervisor enforces the schema on save, so picking
  "Home Assistant camera (auto-detect)" in the panel passed
  the panel's own check and then got rejected by the
  Supervisor. The schema now lists all three modes
  (`direct_rtsp|home_assistant_camera|home_assistant_auto`).
  Nothing else changes — same source logic, same model, no
  new option. Regression test added: every `list(...)`
  schema entry in config.yaml must equal the code's choices
  exactly (the suite was green while the shipped schema and
  the code disagreed, because every check used SOURCE_MODES
  and none read the YAML list).

## 1.12.0 (2026-10-25)

- Explicit inference-source choice (outside review of 1.10.4
  on Felisha): a new setting `source_mode` (Settings, Camera
  & scanning, first in the menu) — `direct_rtsp` (default:
  the healthy go2rtc RTSP feed), `home_assistant_camera`
  (one exact camera), or `home_assistant_auto`
  (auto-detect). Auto-detect is its OWN mode, a mode the
  owner picks — not a blank entity field and not a magic
  word in camera mode. The owner picks one; there is no
  silent auto-pick between sources and no silent fallback
  either way. Default is direct_rtsp because the go2rtc
  feed is the healthy one and the HA entities are gone.
- Direct RTSP mode: the v1.11.0 RtspSource exactly as it is
  (one shared ffmpeg session; `live_stream_url` in Settings;
  blank URL = no source and detection waits; failure =
  reported + backoff, never falls back to HA).
- Home Assistant camera mode: the v1.10.4 HA frame chain is
  restored (app/hastream.py verbatim; `fetch_snapshot` +
  `open_camera_stream` back in app/ha_api.py; liveview.py
  stays deleted — superseded by RtspSource / HaCameraStream).
  One held-open MJPEG stream, then camera_proxy snapshots,
  with the v1.10.3 Tapo rules: a stale-but-held stream takes
  NO snapshot; a 5xx tries only the configured entity; other
  cameras are tried only on 404. A 404 on the configured
  entity is reported plainly as "camera not found in Home
  Assistant", not as a generic failure. The HA chain is dead
  code in RTSP mode and never runs there.
- HA auto-selection is an explicit mode, not a blank
  entity: only `home_assistant_auto` auto-detects; blank
  means "no camera configured" and detection waits. With
  auto mode and more than one HA camera, the add-on does
  NOT silently pick the first sorted entity id — the panel
  shows the candidates (Camera choice) and the owner must
  pick one. Picking a camera makes the config EXPLICIT:
  the save writes source_mode home_assistant_camera
  alongside the entity, so the next start watches that
  exact camera instead of re-detecting — and the pick is
  validated against the shown candidates on the server
  (the panel's Camera-choice form now goes through the
  same validated confirm_camera path the tests cover).
  Exactly one camera is selected and recorded; none found
  means detection waits with a clear message.
- Panel, full report and diagnostics name the active source
  and which camera/URL it is: RTSP shows the host only
  (never the full URL — it holds credentials), HA shows the
  entity id. The camera-choice state (candidates, "waiting
  for a camera choice") is shown in the panel and the report.
- Snapshot age retention is now enforced (review finding):
  `_save_snapshot` prunes by `retention_days_snapshots`
  (mtime, exactly-at-retention kept) and then by count.
- Model provenance is pinned and shown (review finding):
  the detector records engine, the real inference provider
  (probed with a REAL inference at load — a dummy frame
  through the session, so the reported provider is proven
  to execute; named in plain words in diagnostics and the
  report, "CPU (ONNX Runtime)" / "CPU (NCNN)", never a
  claimed GPU), the model SHA-256 and whether it is
  verified, the model version (v1.0.0 only when the file
  matches the pinned v1 download), the label-map path /
  SHA / version, and where the class names came from. The
  label map is versioned (the shipped map is v1 — a
  `# version: 1` header in the file the downloader writes).
  A label map whose class count does not match the model's
  output layer fails visibly at load (motion fallback, the
  reason recorded) — a shifted class order can no longer
  run silently. A configured SHA that does not match is a
  hard failure at load (motion fallback, recorded in the
  provenance and the panel). The training dataset revision
  and validation metrics are NOT recorded anywhere in this
  codebase — the report and provenance say "not recorded"
  instead of inventing them.
  Upgrade migration is explicit: a model configured with
  NO recorded SHA still runs — it is not silently degraded
  to motion — with its hash adopted and reported, and the
  diagnostics + report say to pin it in the add-on options.
- RTSP checklist closed (review finding): the shared source
  now tracks its reconnect count (surfaced in diagnostics —
  the Frames check says how many times the stream
  reconnected this run), and the URL/credentials never
  appear in logs, diagnostics, the full report, or the
  panel payload (the panel settings are masked to
  "set"/"not set" before they ever leave the worker; the
  panel shows the RTSP host only). Invalid (non-RTSP) URLs
  are rejected at config load; a blank URL is not a startup
  rejection — the add-on still starts so the owner can
  paste the URL in the panel, and detection waits.
- No-AVX CPU (review finding): Felisha's Core 2 Duo E7500
  has no AVX/AVX2 — the legacy-CPU runtime
  (requirements-legacy-cpu.txt, onnxruntime 1.17.3 + numpy
  1.26.4) is picked by the Dockerfile when the build host
  lacks AVX2 (QEMU-verified down to the SSE3 baseline), and
  the add-on now reports the host's AVX2 presence in
  diagnostics (the model check says "Legacy-CPU runtime"
  on a no-AVX2 host).
- /dev/dri removed from the manifest (second review): no
  device mapping in the generic config — a mandatory mapping
  breaks CPU-only hosts and defeats the CPU fallback. VA-API
  decode stays as it is (probed at runtime, CPU fallback);
  VA-API is an explicit option for a compatible host (add the
  devices mapping back on a host that has a GPU).
- GPU inference is NOT built (researched separately, see
  the GPU research report): no workable path on the R7 240
  (ONNX providers all need other hardware; the official
  ncnn wheel has no Vulkan). CPU inference stays the engine;
  VA-API decode stays as it is.
- Honest caveats: automated tests only — the go2rtc feed
  being healthy and the HA 404 are the reviewer's live
  observations, not this build's; VA-API and HA-mode
  behaviour are unproven live until a real run on Felisha.

## 1.11.0 (2026-10-25)

- RTSP-only (owner's call: "everything from the stream
  URL"): the add-on uses ONLY the live stream URL for the
  picture, detection, and audio. One shared ffmpeg session
  (app/rtsp_source.py) opens the camera's RTSP stream once
  and demuxes it into detection frames (MJPEG, 2 fps, 640
  wide), the panel live view, and the audio track — the
  camera pays one of its two stream slots. The Home
  Assistant MJPEG stream and camera_proxy snapshot paths
  are removed from the running worker (app/hastream.py,
  app/liveview.py, and requirements-live.txt are deleted;
  OpenCV is gone entirely), and `live_stream_url` is back
  in Settings (Camera & scanning, masked, blank = keep).
  An RTSP failure is reported and retried with backoff,
  never silently fallen back from; a blank URL means no
  source — the panel says so and detection waits. ffmpeg
  is installed in the Docker image. Honest caveats: an
  audio-only RTSP session is still an RTSP session, and
  whether the C200 counts one RTSP session as one stream
  slot is the design's assumption — if video 500s return
  while the add-on runs, the RTSP session is the first
  suspect; and a real stream has not been heard by this
  code yet — the audio path is verified by tests against
  generated media, not by a live camera.
- Noise / handling detection (owner's call: "listen for
  noise when she put him in and out of the cage"): the
  add-on hears the camera's microphone over the same RTSP
  stream and measures how loud the room is (short-window
  RMS against an adjustable threshold) — it never records
  or stores audio, it measures loudness and discards the
  samples. A loudness spike PLUS Spike's presence changing
  and staying changed around the same time is logged as a
  "possible handling" (put back in / taken out) — never a
  certainty, and the panel and reports say so plainly;
  a loudness spike with no presence change is logged as
  "heard a noise", not a handling. Handling events go into
  the activity timeline and the daily history, show in the
  panel (Audio & handling section: last noise level, last
  handling event with its time), and fire a "handling"
  notification event that can be switched on or off in
  Notifications — default ON, because knowing when it
  happens is the point of the feature. Listening itself
  defaults OFF (new `audio_enabled` setting) — hearing a
  room must be the owner's explicit switch — and
  `audio_threshold` (RMS 0.01–0.9, default 0.08) sets how
  loud counts. The audio path was verified by research:
  Home Assistant's camera_proxy / stream endpoints are
  MJPEG video only and hand an add-on no audio, and the
  Tapo integration exposes no audio samples — direct RTSP
  + ffmpeg is the only workable route, and it needs the
  camera-account login (a separate credential made in the
  Tapo app, not the TP-Link login) inside the RTSP URL.
  40 options (was 38). Honest caveat: sound alone cannot
  prove a handling — any loud room noise trips the
  loudness threshold, and only the presence change beside
  it makes the label "possible handling".
- Old-hardware performance (owner's call: "make the app
  run better on the older models"): the HA box is a
  2-core Core 2 Duo with no AVX and an AMD R7 240 GPU
  whose VA-API H.264 decode works on the host. ffmpeg
  now decodes on the GPU (-hwaccel vaapi) when the
  container can see it — config.yaml maps /dev/dri
  through, and the image installs the Mesa VA-API drivers
  — and falls back to CPU decode on its own when the GPU
  path fails (the failure is logged, the full report's
  Camera section says which decode is in use, and a
  failed VA-API attempt never retries in a loop). Either
  way the decode runs on one thread (-threads 1): 2 fps
  at 640 wide needs no more, and the other core stays
  free for detection + HA. The v1 model stays the
  default on this box (the v3 640px model is heavier).
  Honest caveat: VA-API cannot be proven here — no GPU
  and no live HA in the build environment — so the first
  run on Felisha is the real test: if the report says
  "Video decode: CPU (VA-API failed, fell back to CPU)",
  the /dev/dri mapping or the driver is not reaching the
  container. If this add-on ever moves to a host with no
  GPU, delete the devices block in config.yaml or the
  add-on will not start.
- Renamed (owner's call): "Animal Detector" is now
  "Bearded Dragon Detector" everywhere the owner sees it
  — add-on name, panel title, report titles, notification
  titles, MQTT device name. The slug
  (`bearded_dragon_ai`), the GitHub repo name, and every
  code identifier and option key are unchanged.
- Settings to the top (owner's call): the whole Settings
  section now sits at the top of the panel page, right
  after the header and jump row and before the live-view
  hero. Presentation only — the 5 menus are unchanged,
  and everything below keeps its order.
- Lessons list collapsed by default (owner's call): the
  "Lessons you've given" list no longer stretches the
  page — it shows a header row with the count, tap to
  expand or collapse. The lessons themselves are training
  data and are NOT deleted.
- NOT in this build — v3 model switch (owner's call:
  "Use v3"): blocked, no v3 .onnx file exists anywhere
  this build can reach — it lives only on the owner's
  Kaggle (account krisrice420, private notebook "Animal
  Detector Train"), no release asset, full SHA unrecorded
  (only `e5ec4b0b…aab`). The detector keeps the v1 pin
  (v1.0.0 asset, SHA 147e7f86…). Route when the file
  arrives: the owner downloads best.onnx +
  run_summary.json from the notebook's Output on Kaggle
  and uploads them here; the SHA is verified (must start
  e5ec4b0b), v3 is published as its own versioned release
  asset (never overwriting v1.0.0), and the v1+v3 toggle
  with a switch in Settings is a separate later update —
  it is not folded into this build.

## 1.10.4 (2026-10-25)

- Frigate removed entirely: the Home Assistant camera is
  now the only frame source. The add-on no longer ships
  `app/frigate.py`, the `camera_source` / `frigate_url` /
  `frigate_camera` options are gone (41 options -> 38), the
  panel no longer offers Frigate discovery or a Frigate
  connection test, and no report, status line, or log line
  mentions Frigate. A saved 1.10.3 config still loads — the
  three removed keys are dropped, never honoured. Detection
  keeps the v1.10.3 Tapo rules unchanged: one held-open MJPEG
  stream, then camera_proxy snapshots; a stale-but-held stream
  takes no snapshot; on a 5xx only the configured entity is
  tried; no retry into saturation. Honest caveat: the camera
  still has its 2-stream limit, so the Home Assistant path
  can still return 500s when other apps hold the camera's
  stream slots.
- Settings menus removed from the panel (owner's call): the
  "Detection", "Zones & behaviour", and "AI model" menus are
  gone (8 menus -> 5). Their 12 options stay in the add-on's
  options and the detector keeps using them — they are fenced
  the way the "Live view & panel" menu's options were fenced
  in v1.9.4 (never rendered, never cleared by a save), so no
  "Other" menu appears. The model chooser in "Teach the AI"
  and the Zones drawer are untouched.

## 1.10.3 (2026-10-25)

- Tapo session fix: the add-on was adding to the camera's
  own stream exhaustion. Two faults found by research and
  removed: (1) it took camera_proxy snapshots while the
  held-open stream session was still alive (a stale stream
  kept its hold and snapshots opened a second session on
  the same sub-stream — the Tapo integration author says to
  run snapshots when NOT looking at the stream); now a
  stale-but-held stream takes no snapshot at all, the cycle
  counts as a failure, the hold is kept so the stream can
  recover, and the stall detector still marks it failed
  soon enough for snapshots to take over. (2) on a 5xx the
  camera is saturated, so snapshots now try ONLY the
  configured entity — the other cameras are tried only
  when the configured one is missing (404); and the v1.9.3
  one-retry-on-5xx in fetch_snapshot is gone, because a
  retry only opens another doomed session into a full
  camera — the cycle backoff spaces the next attempt
  instead. Honest caveat: this removes the add-on's own
  excess load, but it cannot free slots the Tapo app or
  Home Assistant dashboard camera cards hold — those still
  count against the camera's 2-stream limit.

## 1.10.2 (2026-10-25)

- Camera source option (new setting `camera_source` in
  Camera & scanning, 41 options): "frigate" (default —
  Frigate only, exactly as before) or "frigate_or_ha"
  (Frigate first, Home Assistant camera as fallback). In
  the fallback mode a Frigate failure falls through to the
  old chain — one held-open Home Assistant MJPEG stream,
  then camera_proxy snapshots (configured entity first,
  then the other cameras Home Assistant knows about) —
  with the same backoff while failing instead of hammering
  a refusing camera, and the stream hold is released the
  moment Frigate answers again, freeing the Tapo stream
  slot. The panel, full report, learning report and
  diagnostics all say which mode is active and which path
  each frame actually came from — a frame the Home
  Assistant camera delivered is never dressed up as a
  Frigate one. Diagnostics treat a missing or unreachable
  Frigate as a warning in fallback mode (detection keeps
  running on the Home Assistant camera), still a failure
  in Frigate-only mode.
- Honest caveat: the Home Assistant path was flaky before
  and still can be — the Tapo camera only allows a few
  streams at once, so camera_proxy snapshots fail with
  500s while other apps are watching it. That limit is in
  the camera, not the add-on, and the fallback does not
  remove it.

## 1.10.1 (2026-10-25)

- UI redesign (presentation only, approved Stage 2 design):
  the panel now uses Home Assistant theme variables (page /
  card background, primary / secondary text, dividers, HA
  blue as the main accent) with light/dark following
  prefers-color-scheme, instead of the hard-coded dark
  palette, gradients and heavy shadows; flat cards, 12px
  corners, 1px divider borders, 15px semibold section
  titles, 14px base type, nothing below 12px. Same single
  page, same content, two moves: Settings to the bottom
  (after Zones) and Diagnostics / Behaviour history /
  Feeding after System; a slim jump row (Live, Presence,
  Teach, Zones, Settings) under the header; Frigate status
  is a proper status row (dot + words + last frame time +
  Retry button) under the live view; the art banner is a
  small rounded header image (72px) so the live view is
  what you see first; primary actions in HA blue, Teach Yes
  green, No amber-outline, Download / Copy report outlined;
  mobile is one column with tiles and snapshots 2 across,
  Teach rows stacked, zone controls wrapping at 44px
  minimum touch height, Settings Save full width. Detection
  boxes stay mint solid / amber dashed, and status keeps
  words, not just colour. Also fixed the 1.10.0 nesting
  slip: Diagnostics / Behaviour history / Feeding were
  nested inside the Learning progress card — each section
  is its own card now. Also fixed a pre-existing v1.10.0
  bug the redesign verification caught: the Diagnostics /
  Behaviour history / Feeding script functions were written
  with $(\"id\") — a backslash-quote outside any string —
  which is a JS syntax error that kills the whole panel
  script in a browser (no tick, no rendering, no settings
  form). The calls now use plain $(\"id\"), like every other
  $() call in the script; the panel script parses cleanly
  and a regression test pins it. Also fixed the empty
  version pill: .verpill's display:inline-flex overrode
  its hidden attribute, so it showed as an empty pill
  outline whenever the update check had not reported a
  version yet — .verpill[hidden] now hides it. No backend,
  API, Frigate, detection, entity, setting or default
  changed.
- Tests: panel tests updated to the new markup (HA card
  look, section order, jump row, Frigate row, mobile
  rules); full suite green, config check ALL PASS
  (version 1.10.1, options==schema 40).

## 1.10.0 (2026-10-25)

- Rebased onto Frigate-only 1.9.10 (was built on 1.9.9): Frigate
  remains the ONLY detection source — no snapshot/stream
  fallbacks were reintroduced. The v1.10.0 features were
  ported onto the 1.9.10 base: SpikeTracker cross-frame
  tracking (centroid + IoU, 30s grace), hourly behaviour
  buckets + timeline + 7-day trend, possible-feeding events
  (confidence capped 0.90, "possible" wording) with
  confirm/correct + manual feeding log, quiet hours, 1-hour
  alert dedup, inference reuse on byte-identical frames
  (real ONNX/NCNN detectors only), and Run-all-checks
  diagnostics + Test Frigate connection + downloadable
  diagnostics report. Frame-source history now tracks
  Frigate connection states, not source switches. Also
  fixed seven 1.9.10 bugs the rebase exposed: Worker called
  a missing _update_frigate_status() (every good Frigate
  fetch crashed); _camera_labels the attribute shadowed the
  method of the same name (auto-detect matching crashed);
  frigate.py used _FRESH_SECONDS without defining it
  (FrigateLive.ok() crashed); the panel had no
  set_frigate_rediscover() for main() to call at startup;
  the panel had no rediscover_frigate() and no POST
  /frigate/rediscover route (only retry_frigate() /
  /frigate/retry), so the retry button and its tests had
  nothing to call; the panel stored machine-value Frigate
  statuses while the worker sends plain words, so its
  status lines always read "Discovering Frigate"; and the
  worker never passed frigate_selection to the panel, so a
  multiple-cameras pick was never shown.
- Safety unchanged: notify-only (ha_api.py), no heater/light/
  UVB/thermostat/plug code, observations are never presented
  as a veterinary diagnosis.
- Tests: 542 tests OK (skipped=4), config check ALL PASS
  (version 1.10.0, options==schema 40, every option in
  DEFAULTS, validate_config passes and rejects bad values).

## 1.9.10 (2026-10-24)

- Changed: Frigate-only detection — Frigate is now the ONLY
  source of frames for AI detection. The Home Assistant
  snapshot and held-open MJPEG stream fallbacks are gone from
  the detection path entirely: when Frigate cannot serve a
  valid frame, the cycle counts as a camera failure, presence
  is not published from a missing frame, and detection waits
  and retries with bounded exponential backoff (10s, doubling
  every 3 consecutive failures to 20s, 40s, capped at 60s,
  reset on the next good frame) instead of
  silently switching to another camera. This replaces the
  1.9.9 behaviour, which fell back to the Home Assistant
  stream when Frigate was not found — so the panel just
  stayed on that stream and never said Frigate was missing.
- Added: camera matching in auto-detect — with several
  Frigate cameras, the add-on now matches the Frigate names
  against the enclosure camera's Home Assistant entity id
  and friendly name (exact match first, then a unique
  contains-match) and adopts exactly one credible match;
  several matches are still never guessed. A Frigate with
  no cameras is "Camera not found", not a fallback.
- Added: Frigate connection status, visible on the panel
  home as "Camera source: Frigate only — <status>", in the
  full and learning reports, and in status(): Discovering
  Frigate, Connecting to Frigate, Connected — receiving
  frames, Frigate unavailable — retrying, Camera not found,
  Multiple possible cameras — selection required, Invalid
  frame received, Authentication or permission error — plus
  the selected camera, last frame time, consecutive failed
  frames, and last error. The panel live view stays a
  separate picture (labelled "Live through Frigate" or
  "Live through Home Assistant") and never feeds detection.
- Added: a "Retry Frigate discovery" button on the panel
  home (POST /frigate/rediscover, token-guarded like the
  model download) that re-runs discovery now instead of
  waiting for the next automatic retry, and says what it
  found. Frigate errors are classified (unavailable /
  invalid frame / auth / not found) so the status names the
  problem, and identical repeated fetch failures log once
  per error instead of every scan.
- Tests: 503 tests OK (skipped=4), config check ALL PASS
  (version 1.9.10, options==schema 36, every option in
  DEFAULTS, validate_config passes).

## 1.9.9 (2026-10-24)

- Added: Frigate auto-detect — the add-on now finds Frigate
  itself instead of needing the camera's name typed in. At
  startup (and again, at most every 30 minutes, while nothing
  is adopted — so a Frigate installed later is picked up
  without a restart) it asks Frigate's /api/config on the
  known Frigate add-on addresses in order — standard, old-CPU
  (the variant the owner's host needs, no AVX), full-access,
  beta, full-access beta — and adopts the camera automatically
  when Frigate has exactly one. Several cameras: the list is
  recorded in the panel and the full report, and no camera is
  guessed — set frigate_camera to pick one. No Frigate
  answering: nothing changes, detection carries on through
  the held-open stream and snapshots exactly as before. An
  explicitly configured frigate_camera always wins and is
  never probed. A frigate_url with no camera is now valid
  (it is probed first); blank + blank probes the candidates.
- Changed: when Frigate is adopted, the panel live view comes
  from Frigate's latest.jpg (FrigateLive, polling about every
  2 seconds, viewer-gated like the Home Assistant stream)
  instead of the Home Assistant stream that keeps going in
  and out as the Tapo C200's stream slots are taken — so the
  video stops dropping. A camera adopted mid-run swaps the
  live view in safely (a viewer already streaming keeps the
  source it acquired; the RTSP override, when set, still
  wins). Adoption also frees the worker's held stream acquire,
  so a Tapo stream slot is given back. The panel and the full
  report say plainly what auto-detect found: the adopted
  camera, the several cameras needing a pick (names listed),
  or that no Frigate answered.
- Tests: 469 tests OK (skipped=4), config check ALL PASS
  (version 1.9.9, options==schema 36, every option in
  DEFAULTS, validate_config passes).

## 1.9.8 (2026-10-24)

- Fixed: the "Download learning report" button in the
  Learning progress section overlapped the readout text on
  a phone — the button is an <a> styled with .savebtn, and
  an anchor is display:inline, so its padding painted over
  the lines above it instead of pushing them apart (it
  covered "frames waiting for your answer: 14"). The
  button is now inline-block, and its row is a flex row so
  button and hint sit side by side and wrap cleanly on
  narrow screens.
- Tests: 435 tests OK (skipped=4), config check ALL PASS
  (version 1.9.8, options==schema 36, every option in
  DEFAULTS, validate_config passes).

## 1.9.7 (2026-10-24)

- Added: a "Learning progress" section in the panel, and a
  downloadable learning report (GET /api/learning-report) —
  the AI's feedback to Muse. It reads out whether the AI is
  actually detecting with its model right now (AI model on,
  with the model file and SHA, or motion only), what it is
  seeing and with what confidence, plus how its learning is
  going: lessons given (yes / no / boxed), frames still
  waiting for an answer, the newest lessons, and what it is
  getting wrong — the "no" verdicts, where it said Spike and
  was corrected. The report says plainly that lessons are
  training data for the next model and never change the
  running detector. Kris hands the download to Muse, and
  Muse uses it to help the AI learn.
- Tests: 434 tests OK (skipped=4), config check ALL PASS
  (version 1.9.7, options==schema 36, every option in
  DEFAULTS, validate_config passes).

## 1.9.6 (2026-10-24)

- Changed: the panel home wears the full Figma panel look.
  Header now reads "Animal Detector / Pet Life — Spike"
  with a version pill from the update check (shown only
  when the check has actually reported a version); the
  live-view hero carries chips built from the live
  detection — label, current zone, confidence — never
  example numbers; a new "Today at a glance" section
  shows Basking / Hide / Active / Resting from the real
  activity counters (the same snapshots the full report
  uses), with an honest "tracking is off / no data yet"
  line when there is nothing to show. Presence, Events,
  Snapshots, System, Settings, Teach and Zones all wear
  the same Figma gradient card with a 20px radius.
  Same fields, same saves, same logic — only the look
  changed, plus the activity counters now ride in
  status() as activity_today.
- Tests: new TestPanelFigmaLook (4 tests) written first,
  failed as expected, then passed.

## 1.9.5 (2026-10-24)

- Fixed: the Tapo camera stopped answering snapshots because
  it allows only 2 concurrent streams and every snapshot
  opens another session — the Tapo app, Frigate, and the
  add-on's own snapshot every 10 seconds were fighting
  over the slots, and Home Assistant's camera_proxy
  answered 500/502. Detection now takes its frames from
  Frigate FIRST when frigate_camera is set — Frigate
  already holds a stream open, so its latest.jpg costs
  the camera no new session at all. When Frigate is not
  set, or it fails, detection reads from ONE held-open
  MJPEG stream (HaCameraStream, already in the app for
  the live view — detection holds one permanent reference
  and panel viewers share it, never a second connection),
  and only then a camera_proxy snapshot.
- Added: two new settings in "Camera & scanning":
  frigate_url (blank = the Home Assistant add-on address
  http://ccab4aaf-frigate:5000) and frigate_camera (the
  camera's name in Frigate; blank = Frigate not used).
  A URL without a camera name is refused, as are URLs
  that are not http(s) and camera names with slashes,
  spaces, or "..".
- Added: while the camera keeps failing, the scan cycle
  backs off — 10s, then 20s, 30s, up to 60s — instead of
  hammering a camera that is refusing connections. A good
  frame resets it. The panel and the full report show
  which source the last good frame came from: stream,
  snapshot, or Frigate, and which camera entity it came
  from. Snapshot failover also tries the other cameras
  Home Assistant knows about before giving up.
- Tests: 422 tests OK (skipped=4), config check ALL PASS
  (version 1.9.5, options==schema 36, every option in
  DEFAULTS, validate_config passes and rejects bad Frigate
  values).

## 1.9.4 (2026-10-24)

- Changed: the settings menus wear the Figma panel look.
  Gradient cards with a 20px radius, an amber edge on the
  open menu, amber focus on fields, amber checkboxes, and
  an amber Save settings button. Same fields, same save —
  only the look changed.
- Removed: the "Live view & panel" settings menu, the
  owner's call. The live view already works without a URL
  to type, and the panel is the app itself, so neither is
  a setting to change from inside the panel. Both options
  still live in the add-on options and survive every save
  — the save handler skips them when absent, so an absent
  panel_enabled can never parse as False and switch the
  panel off. Eight menus now, 27 fields.

## 1.9.3 (2026-10-24)

- Fixed: a flaky camera proxy no longer kills a whole scan
  cycle on the first failure. fetch_snapshot retries once,
  two seconds later, on a 5xx answer (500/502/503/504) —
  the owner's camera recovered on its own twice in one
  evening while the proxy kept 500ing in between. A 404
  stays immediate: a missing camera does not appear in
  two seconds.
- Added: the panel now says WHY the camera is down, not
  just that it is. The worker keeps the last fetch error
  verbatim (e.g. "camera_proxy ... returned HTTP 500") and
  it shows in the panel status, in the full report (Camera
  section and Problems), and as a hover tooltip on the
  "Camera unreachable" badge. Cleared on the next good
  frame. No more pulling the add-on logs to tell a dead
  camera from a broken proxy path.

## 1.9.2 (2026-10-24)

- Added: Spike art inside the app. The panel now opens
  with the woodblock-style bearded dragon banner above
  the live view, served at GET /art/hero.jpg. The art
  lives in app/hero_art.py as base64 text, so it ships
  with the code and is there on a fresh install — no
  extra file to upload.

## 1.9.1 (2026-10-24)

- Fixed: removing a zone in the Zones drawer didn't stick.
  The save itself reached the Supervisor — Feed and Hide
  were already gone in the saved options — but the panel
  kept reporting its startup settings, so the next
  3-second refresh put the removed zone straight back on
  the picture, and tapping "Save zones" after that (as the
  hint told you to) re-saved it for real. The panel now
  refreshes its own settings from a save that succeeded,
  so a removal shows as gone at once, before the restart.
  The hint under the drawer now says removals save right
  away.

## 1.9.0 (2026-10-24)

- Added: Teach from the list: every waiting picture in one
  list — tap one, answer, next. The pictures the AI was
  unsure about are no longer just a thumbnail strip: in
  the Teach the AI section they are now a full list, newest
  first, each row with a bigger thumbnail, the time, and
  what the app thought — how sure the AI was, or "from
  motion" when the AI isn't on and movement set the picture
  aside. The list's count is the same "Frames to label"
  count shown in System (one count, one source). Tap a row
  and the same "Is this Spike?" ask opens on that picture
  with all three answers (Yes / No / draw the box); the
  answered row leaves the list and the counts update, no
  page reload. When nothing is waiting, the list says so.
- Added: teach from any snapshot. Every picture in the
  Snapshots gallery now has a "Teach" button that opens
  the same ask on that snapshot — before, only the latest
  snapshot could be asked about. The lesson is filed as a
  copy, marked in the lesson record as coming from that
  snapshot; the snapshot itself stays in the gallery.
- Added: "Lessons you've given" — a read-only list under
  the teach list showing the lessons you have already
  filed, newest first: the picture, your answer (Yes / No /
  Boxed), and when you gave it. When there are more than
  the latest 20 it says "Showing latest 20 of N lessons".
  There is no undo in this version — the list is there so
  you can see what you have taught. Answers are still
  training data only and never change the running
  detector, and the page's writes are unchanged: lessons
  still file through the same answer path as before.
- Added: "Copy full report" — a button under the System
  tiles that copies a plain-text report of the whole app
  (detector + model SHA-256 from disk, camera,
  presence/activity, zones, counts, all non-secret
  settings, PC health, MQTT, problems including crash
  report names) so you can paste it to your AI for a
  check. Passwords print "set" / "not set" only, never
  their values; nothing is posted anywhere.

## 1.8.0 (2026-10-24)

- Changed: Live view just works — no address to type; the
  app uses the camera it already watches through Home
  Assistant. Before, the panel's live video only worked if
  you pasted your camera's stream address into a setting.
  Now the live picture on the main page and in the Teach
  the AI spot comes through Home Assistant from the camera
  the app already checks, using the same sign-in the app
  already uses to fetch its check pictures — nothing new
  to set up, no new password, nothing new opened up. The
  stream only runs while someone is looking at the page;
  it isn't held open all day for nobody. If the camera's
  stream doesn't answer, the page doesn't fake a feed and
  doesn't go black: it shows the newest check pictures
  instead and says so ("Snapshots — the camera's stream
  didn't answer, showing the newest pictures instead"),
  and it offers the live stream again after a short wait
  in case the camera comes back. The detection box from
  1.7.1 is drawn on this live picture exactly as before —
  solid when the AI is sure, dashed when it's only maybe,
  with the "from the … check" note — and freezing a frame
  to teach from, or to draw zones on, uses the live
  stream's newest frame while it's running and the newest
  snapshot when it isn't, and the page keeps saying which.
- Changed: the `live_stream_url` setting is now optional —
  an advanced override for a smoother picture only. If you
  do set a stream address there, it is used instead, as
  before; leave it blank (most people should) and the live
  view works through Home Assistant as above.

## 1.7.1 (2026-10-24)

- Added: show the detection. When the AI spots your
  animal, the picture shows the box around it — solid
  when it's sure, dashed when it's only maybe — so you
  can see it detecting him, tail and all. The box is
  drawn on the panel's main picture and on the Teach
  the AI live view: a solid box with a "bearded_dragon
  · 87%"-style label and score for every detection the
  AI is sure of, and a dashed amber "maybe · 35%" box
  when it nearly saw him (only a tail, say) but isn't
  sure enough to count it. When it sees nothing, no box
  is drawn. A box is only ever drawn on the picture it
  was worked out from; on the live video the box comes
  with a "from the … check" note saying which scan it
  came from, because the app checks still pictures —
  it doesn't pretend to track him between checks.

## 1.7.0 (2026-10-24)

- Changed: the Zones section can now remove zones. Every
  zone on the picture has a "Remove this zone" button —
  removing the Basking, Hide or Feed zone unsets it (draw
  it again any time to bring it back), and removing one of
  your own marks deletes it. Before, a zone that was drawn
  could never be taken off the screen.
- Added: your own marks. "Add a mark" lets you name
  anything in the enclosure — Rock, Log, Supply tub, Water
  dish, whatever it actually is — and draw it, in its own
  colour, alongside the three zones. There is no limit on
  how many marks you can add. The Basking, Hide and Feed
  zones are still the ones the app tracks time in; your
  marks are labels on the picture, and the section says so.
- Added: outline drawing. As well as dragging a rectangle,
  you can now draw an outline: tap points around the thing
  itself, then tap the first point again (or "Finish
  outline") to close it — with Undo point and Cancel if a
  tap lands wrong. Zones and marks are drawn on the
  picture as filled outlines with their names, so what is
  marked is plain to see.
- Zones are now stored together (a new `zones_json`
  setting holds every zone and mark); the Basking, Hide
  and Feed values the app tracks time with are kept in
  step with what you draw, and a calibration you already
  have loads exactly as it was.

## 1.6.0 (2026-10-24)

- Fixed: buttons on the page dying after the app restarts.
  Every settings save restarts the app, and the page's
  security token died with the old start — a page left open
  across a save (or an update) showed "invalid form token"
  and its buttons stopped working. The page now picks up
  the current token from the status it already polls, so
  open pages keep working across restarts. (The token
  travels the same signed-in page channel as before; an old
  token is still refused.)
- Fixed: a settings save racing its own restart. The app
  now restarts a couple of seconds AFTER the save's answer
  has been sent, instead of immediately, so the answer can
  no longer be cut off mid-flight (which showed a raw
  "SyntaxError" message under the setting). If an answer is
  ever cut off anyway, the page waits for the app to come
  back and confirms "Saved — the app restarted to apply it"
  once it can see the new values — raw error text is never
  shown again.
- Fixed: after downloading Spike's model, the "What to look
  for" chooser just sat on "None" with no sign the model
  had arrived or what to do next. With a model present but
  none picked yet it now says "Model downloaded — pick it
  here and tap Save choice."
- Fixed: the ask card could caption a picture "the AI was
  …% sure" when the picture had actually been set aside by
  movement and the AI isn't on. It now captions those
  "Movement set this one aside — the AI isn't on yet", and
  answers on them still save as lessons for the next
  training, same as always.

- Changed: the Teach the AI section now opens with the live
  view. The live feed shows large at the top of the section,
  with the AI's current best candidate drawn on it as a box
  with a label and confidence chip when it has one (no
  candidate, no box — nothing is drawn up). If no live stream
  is set up, the card says so plainly ("Live view isn't set
  up — add the camera's stream address in the Live view &
  panel menu") and teaching from photos still works.
- Changed: the "Is this Spike?" ask now sits directly under
  the live picture and asks about what is in the live view
  right now when the AI is unsure about it. The pictures the
  AI was unsure about before are now a review strip under
  the live card ("Still to answer") — tap one to answer
  about that photo instead — and the latest snapshot gets
  an "Ask about this picture" button that opens the same
  ask on it.
- Added: a third answer — "He's there — draw the box".
  Choosing it freezes the picture (for a live question, the
  current live frame is frozen — nobody can draw on moving
  video) and lets you drag a rectangle around the animal,
  redraw until happy, and save. The picture is filed under
  `/share/animal_detector/feedback/boxed/` with a YOLO label
  file beside it holding the box, so it is a real training
  example; the answer is also recorded in `verdicts.jsonl`
  with the box. "No" answers now also drop an empty label
  file beside the filed picture, so negatives are
  training-ready too (image + empty label). All answers
  stay training data only — they never change the running
  detector.
- Added: a Zones section (its own section, not inside
  Settings) where the cage zones are drawn instead of typed
  as coordinates. It shows a frozen frame from the live
  view — or the newest snapshot when no live frame is
  available, and the section says which — with the basking,
  hide and feed zones outlined in labelled colours. Tap a
  zone's name, drag its new rectangle, repeat, then "Save
  zones". Saving rides the same settings save as everything
  else (only the three zone values are sent; every other
  setting is preserved). The numeric zone fields are gone
  from the Settings menus entirely — zones are drawn, not
  typed — while the stored values themselves are unchanged:
  a calibration you already have loads into the drawer
  exactly as it was and survives saving. With no picture
  yet, the section says so and offers no drawing.

## 1.5.4 (2026-10-24)

- Added: the Teach the AI spot can download Spike's model
  itself — one tap, fingerprint-checked; no file copying.
  When no model files are in `/share/animal_detector`, the
  spot shows a "Download Spike's model" button instead of
  asking you to copy files by hand. One tap downloads the
  pinned model from the project's own GitHub release (and
  only that file — no address to type, nothing else it can
  fetch), checks its SHA-256 fingerprint before anything
  lands, and writes the class-names file beside it; the
  chooser then offers the model straight away. A download
  that fails, is too big, or doesn't match the fingerprint
  keeps nothing and says so plainly.
- Added: the ask spot — when the AI isn't sure it saw your
  animal, the Teach the AI area shows the picture and asks
  "Is this Spike?"; your Yes/No answers are saved with the
  picture as lessons for the next training. Answers never
  change the running detector. The card (in the Teach the AI
  section at the bottom of the panel page) shows the newest
  picture the AI was unsure about, when it was taken and how
  sure the AI was, with "Yes — that's Spike" and "No" buttons;
  underneath it keeps count ("Waiting to ask: N · Lessons
  saved: X yes, Y no"). Answered pictures are filed under
  `/share/animal_detector/feedback/` (`yes/` and `no/`, with a
  `verdicts.jsonl` index) and removed from the waiting list,
  so each picture is asked about once. When there is nothing
  to ask, the card says so; when AI detection is off (motion
  only), it says the ask spot needs AI detection on. This is
  the panel's second token-guarded write (POST /answer, the
  same per-boot token as the settings form): a verdict writes
  only into the feedback folder and removes the answered
  picture from the uncertain folder — nothing else changes.
- Changed: the "Teach the AI" spot is now its own section at
  the bottom of the panel page (the owner's placement),
  holding the "What to look for" chooser and the ask spot —
  it is no longer a menu inside Settings, which is back to
  nine menus. The chooser is its own small form that saves
  only the model choice through the same settings save, and
  a Settings save no longer carries the model choice at all:
  neither form can clear the other's values.

## 1.5.3 (2026-10-24)

- Changed: the sidebar panel's Settings form is now grouped
  into collapsible menus (Camera & scanning, Detection, Zones
  & behaviour, Teach the AI, AI model, Snapshots & storage,
  Live view & panel, Connection (MQTT), Notifications,
  System) instead of one long list. It is still one form with
  one Save button, and nothing else changed — the save flow,
  validation, and settings themselves are exactly as in 1.5.2.
- Removed: the `temperature_entity` / `humidity_entity`
  settings and the temperature/humidity figures in the daily
  activity summaries are gone — the add-on no longer asks for
  enclosure temperature/humidity sensors or reads them. (The
  owner has no such sensors; the settings were dead weight.)
  Existing activity databases keep working unchanged — the
  old columns are simply left unused — and an options file
  saved by 1.5.2 that still lists the two settings loads fine;
  they are ignored.
- Added: a "Teach the AI" spot in the settings — its own menu,
  with a "What to look for" chooser. Instead of typing a file
  path, pick the model from a dropdown of the model files
  actually in `/share/animal_detector` (`.onnx` and
  `.ncnn.param` files, in that folder or one subfolder deep),
  or "None — motion only". If no model files are there, the
  menu says so plainly ("No model files in the app folder yet
  — the AI has nothing to look for") and the path field stays
  as a fallback. Under the chooser the menu shows, in plain
  words, whether AI detection is on (the app's real detector
  mode) and what the model looks for — the class names from
  its labelmap, or "class names unavailable" when that file
  can't be read. The `model_sha256` and `labelmap_path`
  fields stay in the AI model menu below as advanced fields,
  unchanged. Picking a file saves through the same settings
  save as everything else; the folder scan and labelmap read
  are display-only.

## 1.5.2 (2026-10-24)

- Added: the sidebar panel's System section now shows a live
  view of the PC's stats — CPU use, CPU temperature, memory use
  and load, plus GPU use where the host reports it. A reading
  the host does not expose shows as "not available"; nothing is
  estimated. The tiles flag red when the PC runs hot (80 °C+)
  or overloaded. These stats are DISPLAY ONLY: the app takes no
  action on the computer — no throttling, no pausing, nothing.
- Changed: the panel's Settings section is now an editable form
  for every add-on option — settings can be changed from the
  sidebar page instead of the Configuration tab. **This changes
  the panel's rule: it is no longer read-only.** The one thing
  it can change is this add-on's own settings: saving validates
  the values, writes them through the Supervisor API for this
  add-on only, and restarts the add-on so they apply (if the
  restart can't be requested, the page says "Saved — restart
  the app to apply"). The page is still reachable only inside
  Home Assistant's authenticated Ingress, the form is guarded
  by a per-boot token, and detection-only toward the home is
  unchanged — the panel still calls no Home Assistant service
  and controls nothing in the home. The two credential settings
  (MQTT password, live stream URL) are never shown: their
  fields start empty, the status view lists them only as
  "set" / "not set", and leaving a field blank on save keeps
  the saved value.
- Added: an update banner on the panel. When a newer version of
  the add-on is waiting, the top of the page says "Update
  available" and links to the add-on's page in Home Assistant
  to install it. The update itself is still done by Home
  Assistant — it does not allow an app to update itself.
- Fixed: startup no longer exits the first time the MQTT broker
  isn't available. After a host reboot the broker add-on can
  start slower than this one, and the old behaviour left the
  detector dead with "MQTT unavailable". Startup now waits,
  retrying the broker every 30 seconds for up to 10 minutes;
  only then does it exit with the same clear message.

## 1.5.1 (2026-10-24)

- Fixed: the 1.5.0 image crash-looped on older x86-64 PCs (CPUs
  without AVX2, the legacy-CPU install path). The live-view
  packages were installed in a separate step after the legacy
  set, and that second step upgraded numpy from the legacy
  set's pinned 1.26.4 to a 2.x build whose wheel needs
  x86-64-v2 — so the add-on died at startup with "NumPy was
  built with baseline optimizations: (X86_V2) but your machine
  doesn't support: (X86_V2)". The base set and the live-view
  set are now installed in a single pass, so the resolver keeps
  the pinned numpy and picks the compatible live-view build.
  No behaviour or settings change.

## 1.5.0 (2026-10-24)

- Added: a sidebar panel, "Animal Detector", served through Home
  Assistant Ingress while the add-on is running. It is read-only
  and shows the latest frame the detector fetched, presence per
  class with confidence and last-seen time, an Events list
  (appearances and disappearances, with the snapshot saved at the
  moment of the change), the saved snapshots gallery, and a
  System section: detector mode, scan interval, confidence
  threshold, camera failures today, snapshot count, and how many
  uncertain frames are waiting to be labelled.
- Added: a `panel_enabled` option (default on) that turns the
  sidebar panel off.
- Added: optional live camera view on the panel. Paste your
  camera's RTSP stream URL into the new `live_stream_url` option
  (stored masked in the configuration form) and the panel's frame
  view becomes smooth live video (MJPEG). The stream is view-only
  — detection still runs on frames fetched through Home Assistant
  and is unchanged. On armv7 there is no decoder wheel available,
  so the live view is unavailable there and the panel falls back
  to the latest-frame view.
- Security note: the panel is the one deliberate exception to
  this add-on's previous no-web-UI posture. It is reachable only
  through Home Assistant's authenticated Ingress — the viewer
  must already be logged in to Home Assistant — and no port is
  published on the host or the network. The page has no controls
  or actions and never calls a Home Assistant service; detection
  remains detection-only, and all other traffic (camera proxy
  frames in, MQTT presence out) is unchanged.

## 1.4.1

- Camera auto-detect: leave the Camera entity setting blank (or
  "auto") and the add-on finds the camera itself at startup. It asks
  Home Assistant for its cameras once; with one camera it watches
  it, with several it watches the first and logs the full list plus
  how to override, and with none it stops with a clear message
  instead of guessing. Typing an entity id in the setting still
  always wins, and existing installs keep the camera they already
  have set.
- The add-on now ships an icon and logo, shown in the App store and
  on the add-on page.

## 1.4.0

- 32-bit ARM (armv7) support: Home Assistant installs on armv7
  hardware now get a working build. ONNX Runtime publishes no
  32-bit ARM build, so the armv7 image runs the same trained model
  converted to NCNN format (release assets
  `bearded_dragon.ncnn.param` / `bearded_dragon.ncnn.bin`). The
  add-on detects the machine and selects the engine itself — there
  is nothing to configure. Measured equivalence on the project's
  70-image test set: every image agreed on presence, and confidence
  differed by at most 0.0012 (the reference photo: 0.6984 NCNN vs
  0.6979 ONNX).
- The documented PC minimum is now a tested one: any 64-bit x86
  CPU with SSE3 (in practice every 64-bit PC CPU from about 2005
  on). The legacy dependency set was verified under CPU-restricted
  emulation — the restriction proven by instruction traps — down
  to that floor; below SSE3 its numpy refuses to start, and
  nothing is claimed below the tested floor. One detection scan
  peaks at about 110 MB of memory.
- The README gains a "What it runs on" section, and the install
  guide's model step now branches by architecture.
- No change to detection behaviour on 64-bit machines: the ONNX
  path is unchanged.
- Also folds in the interim App Store visibility fix (already on
  main between 1.3.0 and this release): the invalid
  `watchdog: true` line removed, and the zone/event schema syntax
  corrected to Supervisor's `[float]` / `[str]` form, so the
  add-on validates under Supervisor's strict config schema.

## 1.3.0

- Fixed: activity daily summaries and the routine baseline now
  actually reach Home Assistant. The add-on published them to an
  attributes topic that no sensor was connected to; the basking
  minutes sensor now carries them as attributes, as the 1.2.0 notes
  promised.
- Camera notifications that were listed in the settings but never
  sent now work: with a notify service configured, `camera_offline`
  fires once after 3 failed frames in a row, and `camera_recovered`
  once when the camera comes back. A new opt-in `camera_stale` event
  covers a frozen camera (below).
- With activity tracking on, three camera-health sensors are
  published: camera status (ok / offline / stale), last successful
  frame time, and failed frames today. Frozen-frame detection: if
  the camera sends the identical image for 10 minutes, that time
  counts as unknown in the activity record (never as basking or
  absence) until a different frame arrives.
- Feeding zone: a third configurable zone (`feed_zone`) with its own
  daily minutes sensor, alongside basking and hide. A new zone
  calibration tool (`tools/zone_calibrator/index.html`) lets you
  draw the three zones on a snapshot from your camera and copy the
  exact settings values — no more estimating coordinates.
- Activity history export: daily summaries and session records are
  written as CSV files to `/share/animal_detector/exports/`, and the
  activity database is backed up to `/share/animal_detector/backups/`
  (newest 7 kept), at startup and at each day rollover.
- Cleanup from a full code audit: dead code and stale comments and
  documentation corrected (including the README, which did not
  mention activity tracking at all). Presence detection behaviour
  is unchanged.

## 1.2.0

- Optional activity tracking (`activity_enabled`, off by default —
  presence behaviour is unchanged until you turn it on). Using the
  detection box you already get every scan, the add-on now estimates
  how long the animal spends in the configured basking and hide
  zones, how often it visits the basking zone, and how much of the
  day it is active vs resting. These are zone-time estimates from a
  camera, not behaviour recognition: a "basking" total means the
  animal's position was inside the basking zone rectangle, nothing
  more.
- New MQTT sensors per animal when activity tracking is on: current
  zone, basking minutes today, basking visits today, hide minutes
  today, active minutes today, rest minutes today — plus the full
  daily snapshot (including the recent-routine baseline, once a week
  of history exists) as sensor attributes.
- Activity history is kept locally in a small database: closed
  zone sessions for `retention_days_observations` (default 14 days),
  daily summaries for `retention_days_summaries` (default 365 days).
  Time when the animal is not detected — or the camera is down —
  counts as unknown, never as basking, hiding, or absence.
- The `hiding_long` notification now actually fires: the animal in
  its hide zone, or not detected while the camera works, for longer
  than `hide_timeout_minutes`.
- Optional enclosure correlation: set `temperature_entity` and/or
  `humidity_entity` to existing Home Assistant sensors and their
  daily min/max/average is recorded alongside the activity summaries
  for comparison. Read-only — the add-on still never controls
  anything.
- Optional `activity_unusual` notification (add it to
  `notify_events` to use it): once at least 14 days of history
  exist, a day whose basking time by late afternoon is under half
  the usual full day is flagged as an unusual pattern worth a look.
  It is a pattern flag for you to review, never a health claim.

## 1.1.5

- Clearer MQTT startup failure: if the broker is configured but
  cannot be reached, the add-on now logs a plain
  `MQTT unavailable: cannot reach MQTT broker at <host>:<port>`
  error and stops — the same clean exit as a missing broker —
  instead of writing a crash report for an expected failure.
- Install guide corrected: the model setup steps now download the
  released model file (`bearded_dragon.onnx` from the project's
  GitHub release) instead of pointing at a local training folder,
  so an install done purely from GitHub has everything it needs.

## 1.1.4

- Older Intel PCs now work: Home Assistant builds the add-on on your
  own machine, so the build checks the CPU — an x86_64 processor
  without AVX2 (older Intel, e.g. pre-Haswell) automatically gets a
  compatible set of runtime libraries (onnxruntime 1.17.3 / numpy
  1.26.4) instead of the current ones, whose binaries cannot run on
  those CPUs. Machines with AVX2 and ARM machines are unchanged.

## 1.1.3

- Crash logs: a fatal crash now writes a timestamped report to
  `/share/animal_detector/logs/` before the add-on exits (newest 20
  kept). The Supervisor watchdog is enabled, so the add-on restarts
  by itself; on the next start the crash is surfaced in the log and,
  if a `notify_service` is set with the new `crash` notify event,
  sent as a Home Assistant notification (phone app, email — whatever
  notify service you point it at).

## 1.1.2

- `scan_interval` range widened: pick anything from 2 seconds to
  1 hour (3600 seconds). Default stays 10 seconds.

## 1.1.1

- `scan_interval` default back to 10 seconds (owner's choice). The
  2–300 second range stays, so near-live checks are still one setting
  away; publish-on-change, heartbeat and event snapshots from 1.1.0
  are unchanged.

## 1.1.0

- Near-live by default: `scan_interval` default is now 3 seconds
  (was 10), and the allowed range widened to 2–300 seconds.
- Presence is published on change, with a retained-state heartbeat
  refresh about once a minute — near-live scanning without flooding
  MQTT or Home Assistant's history.
- Snapshots: on every presence change the frame is saved as a photo
  to `/share/animal_detector/snapshots/` (newest 200 kept;
  `snapshot_on_event` / `max_snapshots` options — they existed in the
  options and are now wired in).

## 1.0.0

- Initial release: train-your-own animal detection for Home Assistant
  (full-frame detection via camera_proxy, MQTT discovery presence +
  last-seen sensors, outbound-only, detection only).

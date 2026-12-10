# Changelog

[Project overview](README.md) · [Development and validation](docs/development.md#validate-changes)

The [0.8.6 complete installer](https://github.com/notg0d/viso/releases/tag/v0.8.6) and [0.8.1 desktop-only ZIP](https://github.com/notg0d/viso/releases/tag/v0.8.1) are experimental pre-releases. Earlier release assets remain unchanged. Production code and shared docs stay on `main`; regression suites and benchmarks stay on `test`. Desktop and separately installed sign-in components can have different versions.

## 0.8.6 — frame-driven scans (experimental pre-release)

- Start desktop and sign-in recognition when a camera frame is ready. Keep ordered scan batches and a timeout for a stalled camera.
- Encode and decode desktop previews off the capture and command-reader threads. When preview work falls behind, keep only the newest pending preview.
- Export desktop timings for the first scan frame, blink prompt, prompt acknowledgment and result. Report the OpenCV thread count and the camera buffer-overrun count.
- Add a bounded `VISO_OPENCV_THREADS` override. Keep four threads by default, or fewer if fewer logical CPUs are available. OpenBLAS, model weights, match thresholds and fresh blink requirements are unchanged.
- Apply the complete installer to update the separate Windows sign-in service. Physical unlock and cold-boot latency remain unmeasured for this release.

## 0.8.5 — leaner recognition workers (experimental pre-release)

- Limit OpenBLAS to one thread in recognition workers. The pinned numpy wheels preallocate roughly 28 MB of buffers per logical core at import, while this workload's numpy math is 128-float embedding operations and image math runs on OpenCV/TFLite threads. Measured on an 8-core PC: sign-in standby commit drops from 507 MB to 282 MB and the desktop worker from 455 MB to 230 MB at model-ready, with unchanged inference latency. The default is set before numpy imports in the viso package and the sign-in worker; an explicit environment override is still honored.

## 0.8.4 — faster sign-in preparation (experimental pre-release)

- Keep one unused model-only worker between sign-ins, including while Windows is unlocked. Lock notifications alone arrive too late to hide cold imports.
- Preserve only a successfully initialized unused standby through suspend. Destroy active or loading workers, revoke existing pipes, and destroy every worker on shutdown. Automatic maintenance wake starts no replacement.
- Precompile packaged Python libraries with checked source hashes and relative code filenames. Keep isolated `-I -B` worker launches. Manifests cover caches; validation rejects unexpected paths, interpreter tags, unchecked hashes and missing source.
- Read each model once, verify those bytes, and initialize native inference on blank inputs during preloading. The camera stays off until a selected scan; profiles and blink evidence never cross attempts.
- Report cold model initialization immediately. Bound preparation to 30 seconds and avoid background model loads beside an active worker.
- Overlap model preparation with camera startup and exposure calibration after a selected verification request. Idle standby keeps the camera off. Recognition waits for both stages and discards startup frames before the fresh challenge.
- Revoke the affected session's verification worker and result pipe after logon, unlock, logoff or disconnect. Revision guards reject obsolete retention decisions.
- Preserve low-light exposure assistance, camera ownership, thresholds, fresh blink requirements, account records and power-generation checks. No dependency or model version changes.
- Apply the complete installer to update the separate sign-in service. Upgrades retain enrollment and account links. Hardware startup times vary; clean-machine, reboot, sleep and multi-user validation remain necessary.

## 0.8.3 — lighting assistance and startup reliability (experimental pre-release)

- Measured lighting feedback in desktop capture and Windows sign-in: low, overly bright, uneven or usable. Face measurements are distinguished from scene-only estimates. Feedback is advisory and never bypasses recognition or eye-detail checks.
- Separate, off-by-default desktop/sign-in exposure assistance. Supported DirectShow controls are read back, bounded to at most 15.6 ms and tuned only before capture starts; slow/overbright capture rolls back and requires a fresh scan if a blink challenge is active. Unsupported controls leave capture available. Normal shutdown restores original settings; process/driver crashes cannot guarantee restoration.
- Save a linked account’s camera/exposure options without replacing its enrollment or password. Old encrypted records and preferences default assistance to off; settings changes revoke in-flight verification.
- No new runtime dependencies, screen fill light, software image brightening, model changes or relaxed match/blink thresholds. Hardware low-light performance, cold boot and current-build Windows unlock remain unverified.
- Complete installer for desktop and Windows sign-in. Earlier release assets remain unchanged.

- Earlier startup work extended the boot cache to five minutes and retained 60-second leases for later locks/retries. The 0.8.4 retention policy supersedes these leases. The camera stays closed until a selected scan.
- Avoid background model prewarm competing with an already active worker during startup/session-notification races. Identity, blink, cancellation and one-shot worker isolation are unchanged. Physical cold-boot latency still needs measurement after deployment.
- Installer bundles public setup, security and developer guides, with upstream attribution. Personal research and validation reports are excluded.

## 0.8.2 — complete Windows installer (experimental pre-release)

- All-in-one Inno Setup executable includes the desktop, private Python/dependencies, pinned models/notices and Windows sign-in provider/service. No end-user source/Python/compiler setup.
- Protected manifest-verified staging, fixed Program Files destination, retained encrypted account links, directory-swap upgrade backup/recovery, shortcuts and Installed apps uninstall support. Password/PIN providers remain untouched; experimental sign-in requires explicit consent.
- Installed desktop uses per-Windows-user `%LOCALAPPDATA%\Viso` for enrollment/preferences and account-link import. Source/portable `.viso` locations remain unchanged. Setup does not enroll, collect a password, link an account or open the camera.
- Uninstall offers account-link retention, keeps desktop enrollment and retires locked payload files at reboot. Reinstall is blocked while Viso file deletion is pending. Build-only Inno Setup is not an application dependency. [Full installer guide](docs/installer.md).
- Fixed Inno 7's redirected 32-bit PowerShell launch: Setup/uninstall explicitly start native x64 Windows PowerShell and isolate helpers to built-in modules, preserving architecture/administrator gates.
- Embedded Viso's face-scan logo in desktop/window/taskbar and Setup resources, explicit shortcut icons and the high-DPI header; reproducible build-only ICO generation covers ten sizes from 16 to 256px.
- Published four assets from clean production commit `3f35b09`: Setup executable, SHA-256, provenance and pre-publication validation record. `v0.8.2` remains pinned to that build even as shared documentation is updated later; validation sources remain on `test` at `191ebfc`.
- Exact-build validation: 67 app/Setup icon checks, 51 installer checks, 20 actual non-installing Inno launch checks, 140 Python tests, 63 native raster/resource cases, 25 bundled service-to-Python checks and 129 bundled local documentation links/assets. Production desktop startup/state IPC/synthetic DPAPI and worker cleanup passed from a spaces/Unicode path.
- GitHub publication does not install anything or modify the existing v0.8.1 release. Final elevated embedded-executable verification, clean-machine install/upgrade/live rollback/uninstall/reboot and current-build physical authentication remain open gates.

### Camera compatibility and diagnostics

- Reviewed Windows Face Unlock's enrollment/ArcFace/MiniFASNet flow, scheduled-task lifecycle, pipe trust boundary and updater limitations.
- Serial startup fallback: negotiated DirectShow → default DirectShow → default Media Foundation, with actual-frame validation, release-before-reopen and one shared deadline. No streaming reconnect, parallel owners or blink-rule change.
- Backend/first-frame timing in Activity; explicit JSON export adds allowlisted runtime/camera metadata, without images/vectors, credentials, identifiers or raw diagnostic exceptions. Old-generation camera errors cannot cancel a newer session.
- No new recognition dependencies, automatic locking, upstream code copying or blink-rule changes. The v0.8.1 ZIP remains unchanged.
- Validation: 135 Python tests, native smoke with 63 raster/resource cases and diagnostic/stale-event assertions, provider lifecycle tests, 59 service/protocol checks, 11 deployment checks and 25 packaged shared-runtime checks. Physical fallback/multi-camera mapping remain unverified.

## Documentation and repository organization — 2026-11-11

- Screenshot-led README with a short native quick start and clearer simulator/sign-in distinction.
- Documentation index, onboarding, troubleshooting, security/privacy, development, script, and contribution guides.
- Earlier validation separated into `docs/history/`.
- Historical browser source, configuration, lockfile, and sampler tests isolated in `experiments/browser/`; the optional HTTP host now serves its nested `dist/`.
- Local Markdown link/anchor/asset checker. Native runtime paths, model/dependency versions, local data, and installed Windows components are unchanged.
- Validation passed 113 Python tests, four browser sampler tests, and the browser TypeScript/production build; local documentation links/assets were checked. Test/tool/browser files remain on `test` only; shared guides and validation records are included on `main`.

## Desktop 0.8.1 — 2026-11-11

### Runnable Windows package

- Extract-and-run Windows x64 ZIP with `Viso.exe`, private CPython, the pinned recognition dependency closure, verified models, redistribution notices, source/version metadata, and SHA-256 manifests.
- Isolated desktop worker startup selects the bundled runtime or the source checkout's `.venv`; ignores Python environment/path injection and creates no bytecode caches.
- Unicode-safe in-memory model loading, after extraction testing reproduced OpenCV's non-ASCII Windows path failure.
- Package excludes user enrollment/account credentials, tests/fixtures, browser assets, pip, unrelated installed packages, and development leftovers. Existing local data and installed Windows sign-in are not modified.
- Separate Windows sign-in installation is not included. Requires Windows 10/11 x64 and .NET Framework 4.8; the executable is unsigned. [Download and run](docs/releases.md).
- Release gate validates the extracted production executable/runtime outside the repository, including Unicode paths, isolated imports, inference, private IPC, both storage-mode startups, and worker cleanup. Regression coverage and release validation helpers remain on `test` only.

### Fixed

- Unlock-test ring crash when valid identity frame counts exceed the minimum before the elapsed-time gate completes.
- Visual progress is finite/coerced, animation uses coerced targets, and rendered intensity is bounded before cached-color lookup. Identity, threshold, timing, and blink rules are unchanged.

### Verified scope

The regression reproduced the exception before the fix; **111 Python tests** and **63 native raster/resource cases** passed afterward. Static/animated high-streak and circular UI captures were inspected. The production desktop is **0.8.1.0** and excludes rendering-test helpers. No physical-camera test was performed for this hotfix.

This is desktop-only. Installed sign-in remains **0.8.0**; no reinstall, re-enrollment, or relinking is required for the rendering fix.

## Desktop / sign-in 0.8.0 — 2026-11-11

### Added and changed

- Neutral calibration plus two eight-direction enrollment circuits: **17 averaged views**, at least **51 distinct open-eye observations**, diagonal coverage, and interpass recentering.
- Eight-sector ring fills blue on pass one and green on pass two, with static reduced-motion guidance.
- Cached float32 matching, with two **distinct pose groups** required for a multi-view override; existing five-view profiles remain compatible.
- Frozen ring resources, canceled unused IPC timers, stopped idle preview polling, and release of stopped camera buffers.
- Model-only standby workers expire after 60 seconds and retire on suspend, initialization failure, or disposal.
- Selected-tile rearming on interactive wake/display return, with pre-sleep credential/evidence revocation and no maintenance-wake/retry loop.

### Deployment and limits

Upgrades support retained encrypted account links and preserve other provider registrations. Component validation covers x64 registration and the private runtime; it does not establish LocalSystem camera behavior.

Physical circular enrollment, current-build authentication, long sleep/hibernate/Modern Standby, reboot, Microsoft-account, and multi-user behavior remain unverified. Re-enroll and explicitly **Link / update account** for the new circular snapshot. The gesture is not TrueDepth or a measured accuracy gain.

## Desktop / sign-in 0.7.1 — 2026-11-08

- Single-open DirectShow resolution negotiation avoided driver restarts; the local first-frame measurements improved from one **4.489 s** baseline to approximately **1.05 s** on the development camera.
- Fresh one-use credentials survive Windows' successful-verification tile refresh without extending their original expiry; deselection/teardown still revoke them.
- Earlier automatic local-account unlock was confirmed without pressing the arrow. This does not validate subsequent sign-in builds.

## Earlier native and browser development

- **0.7 native:** asynchronous status/model startup, raw camera recognition, model-only one-shot prewarm, shorter stable holds, and provider automatic-selection/callback improvements.
- **0.5 browser:** bounded chin-up eye geometry/calibration and pose-local blink references.
- **0.4 browser:** individual enrollment views, multi-angle matching, small-motion tracking/recovery, and final fresh confirmation.
- **0.3 browser:** buffered capture, faster detection/eye tracking, relative blink detection, and averaged neutral-calibrated enrollment holds.

The browser versions are historical experiments, not the current native frontend. [Browser package on `test`](https://github.com/notg0d/viso/blob/test/experiments/browser/README.md).

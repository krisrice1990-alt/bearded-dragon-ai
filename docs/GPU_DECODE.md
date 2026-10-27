# GPU build 1.12.14 (rebased onto 1.12.13) — see bearded_dragon_ai_gpu/CHANGELOG.md for the 1.12.14 entry.

# GPU video decode (VA-API) — which build to install

**Short version:** the GPU does video **decoding only**. It never runs
the detection model — detection stays on the CPU (ONNX), because the
host CPU has no AVX2 and the R7 240 is not a supported inference GPU.
The win is freeing the 2 CPU cores from decoding, not making the AI
itself run on the GPU. And the GPU build only helps on **H.264**
streams: the R7 240 has **no H.265/HEVC hardware decode**, so an
H.265 stream still decodes on CPU, by design.

## Two builds, one code base

| | CPU build (default) | GPU build |
|---|---|---|
| Folder / slug | `bearded_dragon_ai` / `bearded_dragon_ai` | `bearded_dragon_ai_gpu` / `bearded_dragon_ai_gpu` |
| Name in the store | Bearded Dragon Detector | Bearded Dragon Detector (GPU) |
| `devices` in manifest | none | `[/dev/dri:/dev/dri]` |
| `use_vaapi` default | OFF | ON |
| Who should install it | **Everyone, by default** — including hosts with no GPU | Only hosts with a GPU visible as `/dev/dri` |

1.12.14 GPU build: same 1.12.13 app code (Learn cycle, chunked
live stream, live-stays-live intact) plus the GPU runtime in
rtsp_source/main/webui in this build only. The CPU build is
unchanged at 1.12.13 — the GPU runtime is not in it, by design
for this push, so CPU users are untouched.

**Why two builds instead of a toggle?** Supervisor decides a
container's hardware access from the add-on manifest *before* the
container starts. The v1.12.4 `use_vaapi` toggle only controls the
probe inside an already-running container — it cannot put
`/dev/dri` into a container that was started without it. A panel
toggle therefore cannot fix this; the device mapping has to be
chosen at install time. A mandatory mapping in the single build
was already tried and removed: Docker will not start a container
at all if a mapped device does not exist, so it would break every
CPU-only host. Hence the second build, installed only where a GPU
exists, with the CPU build untouched as the default.

**What was NOT done, on purpose:** no `privileged` / `full_access`,
no `chmod` on `/dev/dri`, no hand-editing a manifest on the host
(wiped on the next update), no hardcoding `renderD128`, no forcing
VA-API for all users.

## What the runtime actually does (GPU build)

1. **Toggle OFF = CPU only, probe skipped entirely** — including
   the codec probe. This is the recovery switch in both builds:
   if the GPU build ever misbehaves, turning the toggle OFF in
   Settings gives plain CPU decode again, no reinstall needed.
   (v1.12.4 toggle semantics are unchanged; this patch builds
   on them.)
2. **Toggle ON:** enumerate `/dev/dri/renderD*` in numeric order
   (never assumes `renderD128`; `card*` entries are ignored),
   then probe: does ffmpeg list `vaapi` in `-hwaccels`, and does
   `vainfo` report a driver (e.g. `radeonsi`) and an H.264
   profile? If `vainfo` is absent, capability is *unknown*, not
   false — the attempt still runs, guarded by step 4. If
   `vainfo` runs and lists no H.264 profile, VA-API is not
   attempted.
3. **Codec gate:** the stream codec is probed with ffprobe
   (a failed probe means unknown, never fatal). H.264 → VA-API.
   H.265/HEVC → CPU deliberately, recorded as a codec decision,
   *not* as a failed VA-API attempt. Unknown codec → VA-API
   attempt with the fallback intact.
4. **Once-only CPU fallback:** if the VA-API attempt fails before
   the first frame, the feed restarts on CPU and keeps running.
   The old 10–20 second restart blackout was the VA-API attempt
   failing inside a container that could not see a GPU at all;
   in the GPU build the device is mapped, so that failure mode
   should be gone — and if it ever recurs, the fallback still
   protects the feed.
5. **ffmpeg is pinned** to the enumerated node with
   `-hwaccel_device`, so it cannot silently pick a different
   node than the one the probe checked.

## Settings and models carry over

Both builds read the same shared storage (`/share/animal_detector/`
— settings, model file, lessons, snapshots). Switching builds is
not a fresh install of your data: install the GPU build, and it
sees the same model, the same settings, the same lessons. The
one thing that does **not** carry over automatically is which
add-on entry is "the" add-on: the CPU and GPU entries are
separate add-ons in Supervisor's eyes, so only run one of them
at a time (see install steps in `FIX-NOTES.md`).

## Before installing on the legacy test PC — still needed

The host command output that proves the render node exists
*today* (a spec sheet is not a substitute):

```
ls -l /dev/dri
lspci -k
```

Run both in Home Assistant → Terminal (or SSH) and paste the
output. What we need to see: a `renderD*` node under `/dev/dri`,
and the R7 240 bound to `amdgpu` in the `lspci -k` output.
If there is no render node, install the CPU build and stay on
it — the GPU build may fail to start without `/dev/dri`.

Also still needed: the owner's explicit approval to push this
patch to the repository and to install it. Nothing here has
been pushed or installed yet.

## How to tell VA-API is actually in use (after install)

All of these, not just one:

- **Add-on log, on start:** `Video decode: VA-API (GPU) on
  /dev/dri/renderD128 driver=radeonsi codec=h264`
  (node/driver/codec will be whatever was actually picked).
- **No 10–20 second restart blackout:** the live view should
  show a frame within a couple of seconds of the add-on
  starting, instead of the old ~20 s wait.
- **Panel / diagnostics:** `Video decode: VA-API (GPU)
  [/dev/dri/renderD128 driver=radeonsi codec=h264]`, and the
  diagnostics fields `hwaccel: vaapi`, `vaapi_fallback: false`,
  `codec_gate_cpu: false`, with the chosen node/driver named.
- **If it says CPU instead:** check the same fields first —
  `vaapi_fallback: true` means the VA-API attempt failed
  (see the log line for why); `codec_gate_cpu: true` with
  `stream_codec: hevc` means the camera is sending H.265 and
  CPU is correct behaviour for this card — switch the camera
  to H.264 if you want VA-API; no render node at all means
  the device mapping did not take effect (see rollback).

## Rollback

- **Quick:** Settings → Camera & scanning → turn "Use VA-API
  hardware decode" OFF → save. The add-on restarts on CPU
  decode. Detection is unaffected either way.
- **Full:** stop and uninstall the GPU build, reinstall the
  CPU build (Bearded Dragon Detector, no "(GPU)"). Settings
  and the model in `/share` are kept; the CPU build is the
  same code, so nothing is lost by going back.

## Automatic GPU switch (v1.12.16, GPU build only)

decode_mode replaces the old use_vaapi bool. Default AUTO: at startup
the app runs the automatic GPU check and switches to GPU VA-API when a
usable render node + H.264 profile is found, otherwise to CPU
automatically — no manual build choice inside the app, no toggle flip,
no terminal. OFF = CPU only (probes skipped). ON = force VA-API, fall
back to CPU once on failure. Panel/diagnostics show the switch position
and why, e.g. "Decode: GPU (auto) — /dev/dri/renderD128, driver
radeonsi, H.264 VA-API yes" or "Decode: CPU (auto) — no GPU found,
switched automatically".

Install-time limit, unchanged: on a host with no /dev/dri at all, Docker
refuses this GPU build's devices mapping and the container never starts,
so the in-app switch cannot rescue it — install the CPU build instead
(one tap in the store). Decode only, not model inference; H.264 only,
H.265 -> CPU.

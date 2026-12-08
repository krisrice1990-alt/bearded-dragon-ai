# Local detection and optional Windows training

## Current deployment

- The Home Assistant add-on runs two camera-specific ONNX models at 960 pixels.
  It keeps serving the installed models with the training PC powered off.
- Teach provides camera-specific examples. Learn can update one camera when
  only that camera has reviewed examples, or evaluate candidates for both
  cameras independently when both have examples.
- Windows training currently uses Rundeck to start, monitor, and cancel
  the local training scripts. The public checkout does not yet include this
  complete workflow.

## Public install

Set the animal’s name under **Settings → Your pet**. The public add-on
can send separate lessons for its primary and secondary cameras to a paired
standalone Windows trainer. The trainer can also run prepared datasets directly
from Windows.
Neither option requires an existing trained model for the user's pet.

Keep camera addresses, credentials, webhooks, automations, photos, lesson
archives, and trained household checkpoints in local configuration and storage.

## Windows trainer

1. Run `Start Trainer.cmd` and choose CPU or NVIDIA CUDA.
2. For Learn from Home Assistant, leave the optional dataset folder blank.
   Choose the camera input sizes and model output folder, then keep the
   runner open. To change either setting later, choose **Edit trainer
   settings** in the launcher.
3. In the add-on's Settings, enter the trainer address and pairing token shown
   by the launcher. You can give the trainer a display name there.
4. To use a second view, enter its Home Assistant camera entity under
   **Settings → Camera & scanning**. In Teach, click **Capture secondary
   snapshot for Teach** and review the result in the snapshot gallery. Mark both
   boxed sightings and confirmed empty frames on each camera you want to train.
5. Click **Learn on Windows**. It sends original images and labels separately
   for each camera with eligible lessons. Provide examples from distinct review
   days so each camera can reserve training, validation, and test groups.
6. Check the trainer status for recent output. In Teach, select **Install
   primary model** or **Install secondary model** after reviewing the result.
   The add-on checks the model checksum and runs a sample inference before
   saving the model to the selected camera.
   The last successful Teach result stays available after restarting the
   Windows trainer with the same model output folder.

Use separate prepared YOLO datasets on Windows for manual two-camera runs.
The secondary camera can confirm a sighting when the primary view misses.
Its boxes stay out of the primary Live overlay. A failed secondary check
cannot turn a primary miss into a confirmed absence once its model is installed.
Run the trainer on a trusted LAN.

## Qualifying more GPU backends

| Backend | What the trainer needs |
| --- | --- |
| Intel graphics | A separate Windows x64 environment with matching PyTorch 2.9.1 and torchvision 0.24.1 Windows XPU wheels as a qualification starting point, supported Intel graphics and driver, a working `torch.xpu.is_available()` check, and explicit `xpu:0` device selection. The pinned Ultralytics 8.4.196 source recognizes XPU, including single-device training. |
| AMD graphics | A WSL2 Ubuntu worker with the matched Radeon driver and GPU from AMD's compatibility matrix. One qualification starting point is Ubuntu 24.04, ROCm 7.2.1, and AMD's matching PyTorch 2.9.1 wheels. The desktop launcher must translate dataset paths, stage the working copy in the Linux filesystem, and keep log and cancel handling attached to that worker. PyTorch exposes ROCm through the CUDA API, so check `torch.version.hip` to distinguish AMD from NVIDIA. |

The [PyTorch Intel compatibility guide](https://docs.pytorch.org/docs/stable/notes/get_start_xpu.html)
documents the supported Arc and Core Ultra systems. AMD's [native Windows
limitations](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/limitations/limitationsrad.html)
exclude ML training. Use AMD's [WSL compatibility matrix](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/compatibility/compatibilityrad/wsl/wsl_compatibility.html)
to qualify a ROCm configuration.

For each backend, require a GPU forward and backward pass, a short run using
both camera folders, held-out validation including GPU non-maximum suppression,
CPU ONNX export and inference, and
cancellation followed by a clean retry. Test the normal 960-pixel input as
well as the small fixture. Report unavailable GPU backends before starting a
job so the user can select CPU. The first GPU release should use a single GPU
per job.

## Release checks

- Start from a fresh Home Assistant setup with no trained detector. Collect
  and label lessons, train and import the first camera's model, then repeat
  for a second camera. Verify detection continues with the Windows PC offline.
- On the Windows training PC, run preflight and a two-camera training fixture
  with a fresh trainer environment. Verify both model exports and reports.
  Test log reconnection and cancellation when adding the Home Assistant link.
- Test primary-only, secondary-only, and both-camera Learn runs. Score each
  candidate against its own held-out footage. Keep an installed model if the
  candidate fails, and verify rollback for each camera independently.
- Check CPU and GPU deployment paths and scan the release contents for
  household configuration and private data.

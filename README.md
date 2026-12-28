<div align="center">

<img src="bearded_dragon_ai/logo.png" width="112" alt="Bearded Dragon Detector">

# Bearded Dragon Detector

### Train your own camera models and detect your pet locally in Home Assistant

[![Home Assistant App](https://img.shields.io/badge/HOME%20ASSISTANT-APP-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://www.home-assistant.io/apps/)
[![Latest release](https://img.shields.io/github/v/release/krisrice1990-alt/bearded-dragon-ai?style=for-the-badge&logo=github&logoColor=white&label=RELEASE&labelColor=555555&color=22C55E)](https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/krisrice1990-alt/bearded-dragon-ai/total?style=for-the-badge&logo=github&logoColor=white&label=DOWNLOADS&labelColor=555555&color=8A2BE2)](https://github.com/krisrice1990-alt/bearded-dragon-ai/releases)
[![Build](https://img.shields.io/github/actions/workflow/status/krisrice1990-alt/bearded-dragon-ai/ci.yml?branch=main&style=for-the-badge&label=BUILD&labelColor=555555)](https://github.com/krisrice1990-alt/bearded-dragon-ai/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/krisrice1990-alt/bearded-dragon-ai?style=for-the-badge&labelColor=555555)](LICENSE)

[![Download Windows Trainer](https://img.shields.io/badge/DOWNLOAD-WINDOWS%20TRAINER-0078D4?style=for-the-badge&logo=windows&logoColor=white&labelColor=555555)](https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.13.2/bearded-dragon-windows-trainer-v1.13.2.zip)
[![Support](https://img.shields.io/badge/support-PayPal-00457C?logo=paypal&logoColor=white)](https://paypal.me/ricearoni420)

</div>

Teach the detector using pictures from your own enclosure. Review snapshots in
Home Assistant, draw or adjust the animal's box, and mark empty frames. A paired
Windows PC trains a separate model for each camera and returns the results to
Home Assistant for installation.

Once installed, detection runs locally on the Home Assistant host. The training
PC is needed again when you want to train updated models. The detector publishes
presence through MQTT discovery for your dashboards and automations.

## Features

- Primary and secondary camera sources with separate trained models.
- RTSP, snapshot URL, and Home Assistant camera sources for the primary view.
- A Home Assistant camera entity for the secondary view.
- A sidebar panel with camera images, detection boxes, confidence, presence,
  events, snapshots, and settings.
- Teach review with boxed sightings and confirmed empty frames.
- Standalone Windows training with CPU or supported NVIDIA CUDA hardware.
- Separate model installation for each camera, with checksum and inference checks.
- Optional activity tracking and zones.
- Optional Kaggle training and a standalone command-line recognizer.

## Requirements

- Home Assistant OS or a Supervisor installation with Apps support.
- A reachable camera source and an authenticated MQTT broker.
- A Windows PC with 64-bit Python 3.12 and the Windows Python launcher for local
  training. The trainer installs its Python dependencies on first launch.
- Original camera photos with reviewed boxes and empty examples.

The Home Assistant app supports amd64, aarch64, and armv7 builds. Modern amd64
and aarch64 builds use ONNX Runtime. Legacy x86 CPUs use a separate dependency
set, and armv7 uses NCNN. The optional GPU app provides VA-API video decoding;
model inference runs on the CPU. See the [GPU guide](docs/GPU_DECODE.md).

## Install in Home Assistant

[![Add repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fkrisrice1990-alt%2Fbearded-dragon-ai)
[![Open the Bearded Dragon Detector app in Home Assistant](https://my.home-assistant.io/badges/supervisor_app.svg)](https://my.home-assistant.io/redirect/supervisor_app/?app=0a3f2bad_bearded_dragon_ai&repository_url=https%3A%2F%2Fgithub.com%2Fkrisrice1990-alt%2Fbearded-dragon-ai)
[![Open the Bearded Dragon Detector (GPU) app in Home Assistant](https://my.home-assistant.io/badges/supervisor_app.svg)](https://my.home-assistant.io/redirect/supervisor_app/?app=0a3f2bad_bearded_dragon_ai_gpu&repository_url=https%3A%2F%2Fgithub.com%2Fkrisrice1990-alt%2Fbearded-dragon-ai)

1. Select the **Add repository** button above and open your Home Assistant
   installation. Add the repository when it asks.
2. Select the **Open app** button for **Bearded Dragon Detector** (or the
   **(GPU)** button on a host with a GPU — install only one of them), then
   select **Install**. You can also find both under
   **Settings → Apps → Install app**. Older releases use
   **Settings → Add-ons → Add-on Store**.
3. Install the official **Mosquitto broker** app if you need an MQTT broker.
   In its **Configuration** tab, add a dedicated username and password under
   `logins`, save, and start the broker.
4. In the detector's **Configuration** tab, set `mqtt_host` to
   `core-mosquitto`, `mqtt_port` to `1883`, and enter the same credentials
   in `mqtt_username` and `mqtt_password`. An existing broker can be used
   with its own host, port, credentials, and TLS settings.
5. Save, start the detector, and select **Open Web UI**.
6. Under **Settings → Your pet**, enter your animal's name. Under
   **Settings → Camera & scanning**, choose the primary source and, if needed,
   enter the secondary camera's Home Assistant entity.

Manual repository URL

```text
https://github.com/krisrice1990-alt/bearded-dragon-ai
```

## Set up the Windows Trainer

[![Download Windows Trainer](https://img.shields.io/badge/DOWNLOAD-WINDOWS%20TRAINER-0078D4?style=for-the-badge&logo=windows&logoColor=white&labelColor=555555)](https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.13.2/bearded-dragon-windows-trainer-v1.13.2.zip)

1. Install 64-bit Python 3.12 with the Windows Python launcher, then extract
   the ZIP to a folder on your training PC.
2. Run `Start Trainer.cmd` and choose **CPU** or **NVIDIA CUDA**.
3. Enter the PC's LAN address. Leave the optional dataset folder blank to
   receive reviewed lessons from Home Assistant.
4. Choose each camera's input size and the model output folder. Keep the
   trainer running while Learn is in progress.
5. In the detector's **Settings → Windows trainer**, enter the address and
   pairing token displayed by the launcher, then save.

Home Assistant must be able to reach the trainer's TCP port `8792` on your LAN.
Allow that port through Windows Firewall for your trusted local network if the
trainer cannot be reached.

Choose **Edit trainer settings** in the launcher to change model sizes or the
output folder later. See the [training guide](docs/LOCAL_TRAINING.md) for prepared
datasets and additional hardware details.

## Teach, train, and install

1. Review your primary camera's saved snapshots in **Teach**. For a second view,
   use **Capture secondary snapshot for Teach**.
2. Draw or adjust a box around the animal when present. Select **No** for an
   empty frame.
3. Collect boxed and empty examples across at least three distinct review days
   for each camera. Each training, validation, and test group needs both types.
4. Select **Learn on Windows**. Eligible lessons are sent separately for each
   camera.
5. Review the output, then select **Install primary model** and
   **Install secondary model** for the models you want to apply.

The app checks each downloaded model's checksum and runs sample inference before
saving it to its camera slot. A model trained for one view should be installed
on that view. See the [labeling guide](dataset/LABELING_GUIDE.md) for preparing
useful examples.

## Presence and automations

MQTT discovery creates presence and last-seen entities. A camera or detector
failure can report unavailable, so check availability when building automations.
The detector provides observations. Configure any lighting, heating, or other
device actions in Home Assistant.

## Updates

Home Assistant offers app updates on the app's page. Saved app settings and models
in `/share` persist across normal updates. Updates replace the application code,
including any changes made only inside its container. Customized deployments
should review compatibility before updating.

Download the trainer package linked in the applicable release when updating the
Windows component. See the [changelog](bearded_dragon_ai/CHANGELOG.md).

## Standalone recognizer

The recognizer can process photos, folders, video, webcams, and streams outside
Home Assistant.

```sh
pip install onnxruntime==1.32.0 numpy==2.5.5 Pillow==13.0.0
python3 camera_recognizer.py --source photo.jpg
python3 camera_recognizer.py --source /path/to/snapshots/ --output-dir out/
python3 camera_recognizer.py --source video.mp4 --save-all
```

Use a trained model and matching label map for your camera. Annotated frames and
a `detections.json` log are written for review. The [dataset tools](dataset/)
and [training guide](docs/LOCAL_TRAINING.md) cover preparing your own model.

## Troubleshooting and support

- **Panel fails to open** — check the app log and verify the MQTT broker is
  running with the credentials configured in the detector.
- **Camera has no image** — verify the selected source is reachable from Home
  Assistant and use the panel's camera connection test.
- **Trainer cannot connect** — check its address, pairing token, Windows Firewall,
  and whether the runner is still open.
- **Learn asks for more examples** — review the boxed and empty examples available
  for each camera across the separate review days.
- **App crashed** — inspect the app log and crash reports under
  `/share/animal_detector/logs/`. Home Assistant's Watchdog can restart the app
  when enabled and the panel health endpoint is available.

[![Report an issue](https://img.shields.io/badge/GITHUB-REPORT%20AN%20ISSUE-181717?style=for-the-badge&logo=github&logoColor=white&labelColor=555555)](https://github.com/krisrice1990-alt/bearded-dragon-ai/issues/new/choose)

Include the app version, camera source type, relevant logs, and steps to reproduce
the problem. Remove passwords and tokens before posting.
[Community discussion](https://community.home-assistant.io/t/bearded-dragon-detector-train-your-own-animal-detector-app/1039049).

## Credits and license

Bootstrap training data came from the NTU bearded dragon dataset via Zenodo under
CC BY 4.0. The dataset is not redistributed here.

MIT — see [LICENSE](LICENSE).

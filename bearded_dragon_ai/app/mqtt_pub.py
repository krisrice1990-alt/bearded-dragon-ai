"""Publish detection presence to Home Assistant via MQTT discovery.

Pattern (same shape Frigate/DOCSIGHT use, and HA's own docs example):
- One retained discovery config per entity; HA's MQTT integration creates
  the entities automatically. Retain it, or entities vanish on HA restart.
- One HA *device* groups all entities for the camera.
- Availability comes from the MQTT Last-Will: the broker publishes
  "offline" if this add-on dies ungracefully, so a dead detector reads
  *unavailable* in HA — never a stale "animal absent".
- Entities per class: ``binary_sensor.<camera>_<class>_present`` plus
  ``sensor.<camera>_<class>_last_seen`` (timestamp).

Security: this module only ever connects OUT to the broker, and refuses
to connect without credentials — anonymous MQTT is a configuration
error, not a default. Broker settings come from the Supervisor's MQTT
service when available (no hand-typed password), config options otherwise.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)


class MqttError(Exception):
    """MQTT settings are missing/invalid, or the broker is unreachable."""


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def resolve_mqtt_settings(config: dict, ha_api=None) -> dict:
    """Broker settings, Supervisor service first, config options fallback.

    Raises MqttError unless host AND username AND password are all present
    (authenticated connections only).
    """
    settings = {
        "host": (config.get("mqtt_host") or "").strip(),
        "port": int(config.get("mqtt_port", 1883)),
        "username": (config.get("mqtt_username") or "").strip(),
        "password": config.get("mqtt_password") or "",
        "use_tls": bool(config.get("mqtt_use_tls", False)),
    }
    if ha_api is not None:
        try:
            info = ha_api.get_mqtt_service()
        except Exception as exc:  # lookup is best-effort; config may still work
            log.warning("Supervisor MQTT service lookup failed: %s", exc)
            info = None
        if info:
            data = info.get("data") if isinstance(info.get("data"), dict) else info
            settings.update(
                host=str(data.get("host") or settings["host"]),
                port=int(data.get("port") or settings["port"]),
                username=str(data.get("username") or settings["username"]),
                password=str(data.get("password") or settings["password"]),
                use_tls=bool(data.get("ssl", settings["use_tls"])),
            )
            log.info("MQTT broker settings from Supervisor service")
    if not settings["host"]:
        raise MqttError(
            "no MQTT broker configured (Supervisor service not found and "
            "mqtt_host is empty)"
        )
    if not settings["username"] or not settings["password"]:
        raise MqttError(
            "MQTT credentials missing: authenticated connections only — "
            "refusing to connect to the broker anonymously"
        )
    return settings


class MqttPublisher:
    """Discovery + presence state for one camera and its model classes."""

    def __init__(
        self,
        settings: dict,
        camera_entity: str,
        class_names,
        discovery_prefix: str = "homeassistant",
        client=None,
    ):
        self.settings = settings
        self.camera_entity = camera_entity
        self.node = slugify(camera_entity)
        self.device_id = f"animal_detector_{self.node}"
        self.class_names = list(class_names)
        self.prefix = discovery_prefix.strip("/")
        self.availability_topic = f"animal_detector/{self.node}/availability"
        self._client = client  # injectable for tests

    # -- topics / discovery payloads ------------------------------------
    def state_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/state"

    def last_seen_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/last_seen"

    def attributes_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/attributes"

    def _device_block(self) -> dict:
        return {
            "identifiers": [self.device_id],
            "name": f"Animal Detector {self.camera_entity}",
            "manufacturer": "Animal Detector",
            "model": "Generic camera animal detector",
        }

    def discovery_messages(self) -> list[tuple[str, str]]:
        """(topic, payload) pairs for every entity, retained."""
        msgs: list[tuple[str, str]] = []
        for cls in self.class_names:
            cslug = slugify(cls)
            sensor_cfg = {
                "name": f"{cls} present",
                "unique_id": f"{self.device_id}_{cslug}_present",
                "state_topic": self.state_topic(cls),
                "payload_on": "ON",
                "payload_off": "OFF",
                "device_class": "presence",
                "availability_topic": self.availability_topic,
                "json_attributes_topic": self.attributes_topic(cls),
                "device": self._device_block(),
            }
            msgs.append(
                (
                    f"{self.prefix}/binary_sensor/{self.node}_{cslug}/config",
                    json.dumps(sensor_cfg),
                )
            )
            seen_cfg = {
                "name": f"{cls} last seen",
                "unique_id": f"{self.device_id}_{cslug}_last_seen",
                "state_topic": self.last_seen_topic(cls),
                "device_class": "timestamp",
                "availability_topic": self.availability_topic,
                "device": self._device_block(),
            }
            msgs.append(
                (
                    f"{self.prefix}/sensor/{self.node}_{cslug}_last_seen/config",
                    json.dumps(seen_cfg),
                )
            )
        return msgs

    # -- connection ------------------------------------------------------
    def _build_client(self):
        import paho.mqtt.client as mqtt

        try:
            client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION1,
                client_id=self.device_id,
            )
        except (AttributeError, TypeError):
            client = mqtt.Client(client_id=self.device_id)
        return client

    def connect(self) -> None:
        if self._client is None:
            self._client = self._build_client()
        client = self._client
        client.username_pw_set(self.settings["username"], self.settings["password"])
        if self.settings.get("use_tls"):
            client.tls_set()  # system CA store, hostname verified
        client.will_set(self.availability_topic, payload="offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        host = self.settings["host"]
        port = int(self.settings["port"])
        try:
            client.connect(host, port, keepalive=60)
        except OSError as exc:
            # An unreachable broker is a configuration/environment
            # problem, not a crash: convert it to MqttError so main()
            # reports a plain "MQTT unavailable" instead of writing a
            # crash report for an expected failure.
            reason = (exc.strerror or str(exc)).lower()
            raise MqttError(
                f"cannot reach MQTT broker at {host}:{port} ({reason})"
            ) from exc
        client.loop_start()

    def _on_connect(self, client, userdata, flags, rc):
        if rc != 0:
            log.error("MQTT connect failed with code %s", rc)
            return
        log.info("MQTT connected to %s", self.settings["host"])
        client.publish(self.availability_topic, "online", qos=1, retain=True)
        for topic, payload in self.discovery_messages():
            client.publish(topic, payload, qos=1, retain=True)

    def disconnect(self) -> None:
        if self._client is None:
            return
        try:
            self._client.publish(
                self.availability_topic, "offline", qos=1, retain=True
            )
            self._client.loop_stop()
            self._client.disconnect()
        finally:
            self._client = None

    # -- state ------------------------------------------------------------
    def publish_presence(
        self,
        class_name: str,
        present: bool,
        confidence: float | None = None,
        last_seen_iso: str | None = None,
    ) -> None:
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.state_topic(class_name),
            "ON" if present else "OFF",
            qos=1,
            retain=True,
        )
        if last_seen_iso:
            self._client.publish(
                self.last_seen_topic(class_name), last_seen_iso, qos=1, retain=True
            )
        attrs = {}
        if confidence is not None:
            attrs["confidence"] = round(float(confidence), 3)
        if last_seen_iso:
            attrs["last_seen"] = last_seen_iso
        if attrs:
            self._client.publish(
                self.attributes_topic(class_name),
                json.dumps(attrs),
                qos=1,
                retain=True,
            )

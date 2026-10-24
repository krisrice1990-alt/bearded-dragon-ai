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


# Activity sensors published per class when activity tracking is
# enabled: (sensor key, unit_of_measurement or None). States come from
# ActivityTracker.today_snapshot() via publish_activity().
ACTIVITY_SENSORS = (
    ("current_zone", None),
    ("basking_minutes_today", "min"),
    ("basking_visits_today", None),
    ("hide_minutes_today", "min"),
    ("feed_minutes_today", "min"),
    ("active_minutes_today", "min"),
    ("rest_minutes_today", "min"),
)

# publish_activity() snapshot key for each ACTIVITY_SENSORS key.
_ACTIVITY_SNAPSHOT_KEYS = {
    "current_zone": "current_zone",
    "basking_minutes_today": "basking_minutes",
    "basking_visits_today": "basking_visits",
    "hide_minutes_today": "hide_minutes",
    "feed_minutes_today": "feed_minutes",
    "active_minutes_today": "active_minutes",
    "rest_minutes_today": "rest_minutes",
}

# Camera-health diagnostic sensors, one set per camera/device (not
# per class), published via publish_diagnostics() when activity
# tracking is enabled: (sensor key, device_class or None).
DIAGNOSTICS_SENSORS = (
    ("camera_status", None),
    ("last_frame_at", "timestamp"),
    ("camera_failures_today", None),
)

# Learning App sensors (docs/LEARNING_CONTRACT.md), one set per
# camera/device on the SAME device as presence: entity names are
# learning_<key> (learning_examples_total, learning_pending_uploads,
# learning_last_sync, learning_last_confirmed_activity); states are
# published by publish_learning_stats(). Their discovery configs are
# only emitted once the learning inbox is enabled
# (enable_learning_inbox), so a publisher that never opts in behaves
# exactly as before: (sensor key, device_class or None).
LEARNING_SENSORS = (
    ("examples_total", None),
    ("pending_uploads", None),
    ("last_sync", "timestamp"),
    ("last_confirmed_activity", None),
)


class MqttPublisher:
    """Discovery + presence state for one camera and its model classes."""

    def __init__(
        self,
        settings: dict,
        camera_entity: str,
        class_names,
        discovery_prefix: str = "homeassistant",
        client=None,
        activity_enabled: bool = False,
    ):
        self.settings = settings
        self.camera_entity = camera_entity
        self.node = slugify(camera_entity)
        self.device_id = f"animal_detector_{self.node}"
        self.class_names = list(class_names)
        self.prefix = discovery_prefix.strip("/")
        self.availability_topic = f"animal_detector/{self.node}/availability"
        self.activity_enabled = bool(activity_enabled)
        self._client = client  # injectable for tests
        # Learning App inbox (opt-in via enable_learning_inbox): the
        # handler callable(topic, payload_bytes), the newest app
        # status dict seen, and the last learning values published
        # (re-sent on reconnect by _on_connect).
        self._learning_handler = None
        self._last_learning_status: dict | None = None
        self._learning_published: dict[str, str] = {}

    # -- topics / discovery payloads ------------------------------------
    def state_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/state"

    def last_seen_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/last_seen"

    def attributes_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/attributes"

    def activity_state_topic(self, class_name: str, sensor_key: str) -> str:
        return (
            f"animal_detector/{self.node}/{slugify(class_name)}/{sensor_key}"
        )

    def activity_attributes_topic(self, class_name: str) -> str:
        return (
            f"animal_detector/{self.node}/{slugify(class_name)}"
            f"/activity_attributes"
        )

    def diagnostics_topic(self, sensor_key: str) -> str:
        return f"animal_detector/{self.node}/diagnostics/{sensor_key}"

    def learning_state_topic(self, sensor_key: str) -> str:
        return f"animal_detector/{self.node}/learning/{sensor_key}"

    def learning_inbox_topic(self) -> str:
        return f"animal_detector/{self.node}/learning/inbox"

    def learning_status_topic(self) -> str:
        return f"animal_detector/{self.node}/learning/status"

    def learning_topics(self) -> list[str]:
        """The two contract topics the learning inbox subscribes to."""
        return [self.learning_inbox_topic(), self.learning_status_topic()]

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
            if self.activity_enabled:
                for sensor_key, unit in ACTIVITY_SENSORS:
                    act_cfg = {
                        "name": f"{cls} {sensor_key.replace('_', ' ')}",
                        "unique_id": f"{self.device_id}_{cslug}_{sensor_key}",
                        "state_topic": self.activity_state_topic(
                            cls, sensor_key),
                        "availability_topic": self.availability_topic,
                        "device": self._device_block(),
                    }
                    if unit:
                        act_cfg["unit_of_measurement"] = unit
                    if sensor_key == "basking_minutes_today":
                        # The full snapshot (incl. baseline fields)
                        # rides as this sensor's attributes, as the
                        # docs promise; publish_activity() already
                        # emits that topic.
                        act_cfg["json_attributes_topic"] = (
                            self.activity_attributes_topic(cls))
                    msgs.append(
                        (
                            f"{self.prefix}/sensor/"
                            f"{self.node}_{cslug}_{sensor_key}/config",
                            json.dumps(act_cfg),
                        )
                    )
        if self.activity_enabled:
            for sensor_key, device_class in DIAGNOSTICS_SENSORS:
                diag_cfg = {
                    "name": f"camera {sensor_key.replace('_', ' ')}",
                    "unique_id": f"{self.device_id}_{sensor_key}",
                    "state_topic": self.diagnostics_topic(sensor_key),
                    "availability_topic": self.availability_topic,
                    "device": self._device_block(),
                }
                if device_class:
                    diag_cfg["device_class"] = device_class
                msgs.append(
                    (
                        f"{self.prefix}/sensor/"
                        f"{self.node}_{sensor_key}/config",
                        json.dumps(diag_cfg),
                    )
                )
        if self._learning_handler is not None:
            for sensor_key, device_class in LEARNING_SENSORS:
                learn_cfg = {
                    "name": f"learning {sensor_key.replace('_', ' ')}",
                    "unique_id": f"{self.device_id}_learning_{sensor_key}",
                    "state_topic": self.learning_state_topic(sensor_key),
                    "availability_topic": self.availability_topic,
                    "device": self._device_block(),
                }
                if device_class:
                    learn_cfg["device_class"] = device_class
                msgs.append(
                    (
                        f"{self.prefix}/sensor/"
                        f"{self.node}_learning_{sensor_key}/config",
                        json.dumps(learn_cfg),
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
        if self._learning_handler is not None:
            client.on_message = self._on_message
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
        if self._learning_handler is not None:
            # (Re)subscribe on every connect: paho subscriptions do
            # not survive a reconnect with a clean session.
            self._subscribe_learning(client)
            # Re-send the retained learning values cached by
            # publish_learning_stats(), so a reconnect restores them.
            for sensor_key, payload in self._learning_published.items():
                client.publish(
                    self.learning_state_topic(sensor_key),
                    payload, qos=1, retain=True)

    # -- learning inbox (opt-in; contract in docs/LEARNING_CONTRACT.md) --
    def enable_learning_inbox(self, handler) -> None:
        """Opt in to receiving Learning App messages.

        ``handler`` is a callable(topic, payload_bytes). Once enabled,
        the two contract topics are subscribed on the existing
        connection (in _on_connect, so reconnects resubscribe) and the
        learning sensor discovery configs are emitted. Existing
        publish-only behaviour is unchanged until this is called.
        """
        self._learning_handler = handler
        if self._client is not None:
            self._client.on_message = self._on_message
            self._subscribe_learning(self._client)

    def _subscribe_learning(self, client) -> None:
        subscribe = getattr(client, "subscribe", None)
        if subscribe is None:
            return
        subscribe([(topic, 1) for topic in self.learning_topics()])

    def _on_message(self, client, userdata, msg) -> None:
        """Dispatch an inbound message to the learning handler.

        Runs on paho's network thread: a handler failure is logged,
        never propagated — it must not kill the loop or the worker.
        """
        if self._learning_handler is None:
            return
        try:
            self._learning_handler(msg.topic, msg.payload)
        except Exception:
            log.exception(
                "learning message handler failed for topic %s", msg.topic)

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

    def publish_activity(self, class_name: str, snapshot: dict) -> None:
        """Publish one class's activity snapshot (zone + today's totals).

        Sensor states go to their own retained topics; the full
        snapshot (including baseline fields, when the tracker provides
        them) goes to the activity attributes topic as JSON.
        """
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        for sensor_key, _unit in ACTIVITY_SENSORS:
            value = snapshot.get(_ACTIVITY_SNAPSHOT_KEYS[sensor_key])
            if value is None:
                continue
            if isinstance(value, float):
                payload = f"{value:.1f}"
            else:
                payload = str(value)
            self._client.publish(
                self.activity_state_topic(class_name, sensor_key),
                payload,
                qos=1,
                retain=True,
            )
        self._client.publish(
            self.activity_attributes_topic(class_name),
            json.dumps(snapshot),
            qos=1,
            retain=True,
        )

    def publish_diagnostics(self, camera_status: str,
                            last_frame_iso: str | None,
                            failures_today: int) -> None:
        """Publish the camera-health diagnostic sensors.

        One set per camera (not per class). ``last_frame_iso`` is the
        local timestamp of the last successful frame fetch; when it
        is None (no frame yet) that topic is left unpublished.
        """
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.diagnostics_topic("camera_status"),
            str(camera_status),
            qos=1,
            retain=True,
        )
        if last_frame_iso:
            self._client.publish(
                self.diagnostics_topic("last_frame_at"),
                str(last_frame_iso),
                qos=1,
                retain=True,
            )
        self._client.publish(
            self.diagnostics_topic("camera_failures_today"),
            str(int(failures_today)),
            qos=1,
            retain=True,
        )

    def publish_learning_stats(self, stats: dict,
                               status: dict | None = None) -> None:
        """Publish the Learning App sensors (retained, QoS 1).

        ``stats`` is LearningStore.stats(); ``status`` is the newest
        parsed learning_status message, if one has been seen. Values
        with no source are simply not published — in particular
        pending_uploads comes only from the app's own status message
        (never invented here), and last_sync is the newest of the
        store's last received event and the status's last_sync_at.
        """
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        if status is not None:
            self._last_learning_status = status
        effective_status = (
            status if status is not None else self._last_learning_status)

        values: dict[str, str] = {
            "examples_total": str(int(stats.get("total", 0))),
        }
        if effective_status is not None:
            pending = effective_status.get("pending_uploads")
            if pending is not None:
                values["pending_uploads"] = str(int(pending))
        sync_candidates = [
            value for value in (
                stats.get("last_sync"),
                effective_status.get("last_sync_at")
                if effective_status else None,
            )
            if value
        ]
        if sync_candidates:
            values["last_sync"] = max(sync_candidates)
        activity = stats.get("last_confirmed_activity")
        if activity:
            values["last_confirmed_activity"] = str(activity)

        for sensor_key, payload in values.items():
            self._client.publish(
                self.learning_state_topic(sensor_key),
                payload,
                qos=1,
                retain=True,
            )
        self._learning_published.update(values)

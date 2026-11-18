"""Publish detection presence to Home Assistant via MQTT discovery.

Pattern (same shape HA's own docs example uses):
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
import time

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
        # Blank camera name (the default in direct_rtsp mode, where
        # camera_entity is ignored) must NOT produce an empty node:
        # that used to give device_id "animal_detector_", topics
        # "animal_detector//bearded_dragon/state" (empty topic
        # level) and discovery "homeassistant/binary_sensor/
        # _bearded_dragon/config". Fall back to the source mode
        # name, so topics/discovery are always well-formed.
        # Note: a blank-name install that already created the
        # broken entities will get NEW, well-formed entities
        # from this version; the old orphan entities should be
        # removed from HA's MQTT integration by the owner.
        self.node = slugify(camera_entity) or "direct_rtsp"
        self.device_id = f"animal_detector_{self.node}"
        self.pet_slug = slugify(settings.get("pet_name") or "")
        # v1.12.27 dragon-only: never create a lamp entity, even
        # if a caller still passes the full model class list.
        self.class_names = [c for c in (class_names or ())
                            if c != "heating_lamp"]
        self.prefix = discovery_prefix.strip("/")
        self.availability_topic = f"animal_detector/{self.node}/availability"
        self.activity_enabled = bool(activity_enabled)
        # The binary entity's confidence attribute is retained separately
        # from its ON/OFF state so a score change is never held back merely
        # because presence remained OFF.
        self._confidence_state: dict[str, tuple[float, float]] = {}
        self._client = client  # injectable for tests
        # Phone lessons (v1.12.59, opt-in via enable_phone_lessons):
        # the handler callable(topic, payload_bytes) for the
        # learning contract v2 topics. None (the default) means the
        # publisher is exactly the publish-only presence publisher
        # it has always been — discovery output is identical either
        # way; this feature adds NO sensors.
        self._phone_lessons_handler = None
        # Teach-to-phone (teach contract v1, opt-in via
        # enable_teach): the answer handler callable(topic,
        # payload_bytes) plus an on-(re)connect reconcile hook
        # for the question sync engine. Same deal as phone
        # lessons: no new sensors, discovery output identical.
        self._teach_handler = None
        self._teach_reconnect = None
        self._teach_request_handler = None

    # -- topics / discovery payloads ------------------------------------
    def state_topic(self, class_name: str) -> str:
        return f"animal_detector/{self.node}/{slugify(class_name)}/state"

    def presence_entity_id(self, class_name: str) -> str:
        """Short, stable Home Assistant entity id for a presence sensor."""
        return f"binary_sensor.{self.presence_object_id(class_name)}"

    def presence_object_id(self, class_name: str) -> str:
        """Discovery object id: pet-based for the one animal this app tracks."""
        if class_name == "bearded_dragon":
            return f"{self.pet_slug or 'animal'}_present"
        return f"{self.node}_{slugify(class_name)}_present"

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

    # -- phone lessons (learning contract v2, v1.12.59) -------------
    def learning_v2_frame_topic(self) -> str:
        return f"animal_detector/{self.node}/learning/v2/frame/+"

    def learning_v2_meta_topic(self) -> str:
        return f"animal_detector/{self.node}/learning/v2/meta/+"

    def learning_v2_ack_topic(self, event_id: str) -> str:
        return f"animal_detector/{self.node}/learning/v2/ack/{event_id}"

    def learning_v2_topics(self) -> list[str]:
        """The two v2 subscription patterns (frame + meta)."""
        return [self.learning_v2_frame_topic(),
                self.learning_v2_meta_topic()]

    # -- teach-to-phone (teach contract v1) -------------------------
    def teach_v1_question_topic(self, question_id: str) -> str:
        return f"animal_detector/{self.node}/teach/v1/question/{question_id}"

    def teach_v1_meta_topic(self, question_id: str) -> str:
        return f"animal_detector/{self.node}/teach/v1/meta/{question_id}"

    def teach_v1_queue_topic(self) -> str:
        return f"animal_detector/{self.node}/teach/v1/queue"

    def teach_v1_answer_topic(self) -> str:
        return f"animal_detector/{self.node}/teach/v1/answer/+"

    def teach_v1_request_topic(self) -> str:
        return f"animal_detector/{self.node}/teach/v1/request/+"

    def teach_v1_request_status_topic(self, request_id: str) -> str:
        return f"animal_detector/{self.node}/teach/v1/request_status/{request_id}"

    def teach_v1_ack_topic(self, question_id: str) -> str:
        return f"animal_detector/{self.node}/teach/v1/ack/{question_id}"

    def _device_block(self) -> dict:
        pet = str(self.settings.get("pet_name") or "").strip()
        name = f"{pet} detector" if pet else "Bearded Dragon Detector"
        return {
            "identifiers": [self.device_id],
            "name": name,
            "manufacturer": "Bearded Dragon Detector",
            "model": "Generic camera animal detector",
        }

    def discovery_messages(self) -> list[tuple[str, str]]:
        """(topic, payload) pairs for every entity, retained."""
        msgs: list[tuple[str, str]] = []
        for cls in self.class_names:
            cslug = slugify(cls)
            sensor_cfg = {
                # Discovery's has_entity_name prevents Home Assistant from
                # prepending the long device/camera name.  In this app the
                # one presence sensor is simply "Present".
                "name": "Present" if cls == "bearded_dragon"
                else f"{cls} present",
                "has_entity_name": True,
                "object_id": self.presence_object_id(cls),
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
        return msgs

    def retired_activity_discovery_topics(self) -> list[str]:
        """Discovery topics to clear when Zones/activity is retired.

        MQTT Discovery configs are retained by the broker.  Simply stopping
        the publisher would leave the old basking and zone entities visible
        in Home Assistant, so publish an empty retained config for each.
        """
        topics = []
        for cls in self.class_names:
            cslug = slugify(cls)
            for sensor_key, _unit in ACTIVITY_SENSORS:
                topics.append(
                    f"{self.prefix}/sensor/"
                    f"{self.node}_{cslug}_{sensor_key}/config")
        for sensor_key, _device_class in DIAGNOSTICS_SENSORS:
            topics.append(
                f"{self.prefix}/sensor/{self.node}_{sensor_key}/config")
        return topics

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
        if self._phone_lessons_handler is not None \
                or self._teach_handler is not None \
                or self._teach_request_handler is not None:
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
        if not self.activity_enabled:
            for topic in self.retired_activity_discovery_topics():
                client.publish(topic, "", qos=1, retain=True)
        if self._phone_lessons_handler is not None:
            # (Re)subscribe on every connect: paho subscriptions
            # do not survive a reconnect with a clean session.
            self._subscribe_phone_lessons(client)
        if self._teach_handler is not None:
            self._subscribe_teach(client)
            if self._teach_reconnect is not None:
                # Full reconcile on every (re)connect: republish
                # the current question set (SPEC §7) — retained
                # state on the broker is never trusted blindly.
                try:
                    self._teach_reconnect()
                except Exception:
                    log.exception("teach reconcile on connect failed")

    # -- phone lessons: opt-in subscribe (v1.12.59) -------------------
    def enable_phone_lessons(self, handler) -> None:
        """Opt in to receiving phone-lesson messages.

        ``handler`` is a callable(topic, payload_bytes). Once
        enabled, the contract v2 frame/meta topics are subscribed
        on the existing connection (in _on_connect, so reconnects
        resubscribe). Discovery messages are unchanged whether or
        not this is called — the feature adds no sensors.
        """
        self._phone_lessons_handler = handler
        if self._client is not None:
            self._client.on_message = self._on_message
            self._subscribe_phone_lessons(self._client)

    def _subscribe_phone_lessons(self, client) -> None:
        subscribe = getattr(client, "subscribe", None)
        if subscribe is None:
            return
        subscribe([(topic, 1) for topic in self.learning_v2_topics()])

    # -- teach-to-phone: opt-in subscribe ----------------------------
    def enable_teach(self, handler, on_reconnect=None,
                     request_handler=None) -> None:
        """Opt in to teach contract v1 traffic.

        ``handler`` is a callable(topic, payload_bytes) for the
        teach/v1 answer topic; ``on_reconnect`` (optional) runs
        after every (re)connect's resubscribe so the sync engine
        can reconcile the retained question set.
        ``request_handler`` (optional, teach on demand) is the
        callable for the teach/v1 request topic. Discovery
        messages are unchanged — the feature adds no sensors."""
        self._teach_handler = handler
        self._teach_reconnect = on_reconnect
        self._teach_request_handler = request_handler
        if self._client is not None:
            self._client.on_message = self._on_message
            self._subscribe_teach(self._client)

    def _subscribe_teach(self, client) -> None:
        subscribe = getattr(client, "subscribe", None)
        if subscribe is None:
            return
        topics = [(self.teach_v1_answer_topic(), 1)]
        if self._teach_request_handler is not None:
            topics.append((self.teach_v1_request_topic(), 1))
        subscribe(topics)

    def _on_message(self, client, userdata, msg) -> None:
        """Dispatch an inbound message to the right handler.

        Runs on paho's network thread: a handler failure is logged,
        never propagated — it must not kill the loop or the worker.
        Teach answers are recognised by their topic namespace;
        everything else goes to the phone-lessons handler (the
        only other inbound traffic there has ever been).
        """
        topic = str(getattr(msg, "topic", "") or "")
        if self._teach_request_handler is not None and topic.startswith(
                f"animal_detector/{self.node}/teach/v1/request/"):
            try:
                self._teach_request_handler(topic, msg.payload)
            except Exception:
                log.exception(
                    "teach request handler failed for topic %s", topic)
            return
        if self._teach_handler is not None and topic.startswith(
                f"animal_detector/{self.node}/teach/v1/answer/"):
            try:
                self._teach_handler(topic, msg.payload)
            except Exception:
                log.exception(
                    "teach answer handler failed for topic %s", topic)
            return
        if self._phone_lessons_handler is None:
            return
        try:
            self._phone_lessons_handler(msg.topic, msg.payload)
        except Exception:
            log.exception(
                "phone lesson handler failed for topic %s", msg.topic)

    def publish_phone_ack(self, event_id: str, ack: dict) -> None:
        """Publish one filing ack for a phone lesson (QoS 1, not
        retained — an ack is a moment in time, not a state)."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.learning_v2_ack_topic(event_id),
            json.dumps(ack),
            qos=1,
            retain=False,
        )

    # -- teach-to-phone publishes (teach contract v1) ----------------
    def publish_teach_question(self, question_id: str,
                               sealed_payload: bytes) -> None:
        """One SEALED question view copy (QoS 1, retained — the
        retention is what lets an offline phone pick up waiting
        questions when it next connects)."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.teach_v1_question_topic(question_id),
            bytes(sealed_payload),
            qos=1,
            retain=True,
        )

    def publish_teach_meta(self, question_id: str, meta: dict) -> None:
        """One question meta (QoS 1, retained), published after
        its question frame — meta arrival is the commit point."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.teach_v1_meta_topic(question_id),
            json.dumps(meta),
            qos=1,
            retain=True,
        )

    def withdraw_teach_question(self, question_id: str) -> None:
        """Retract one question: zero-byte retained publishes on
        both its topics (the standard retained tombstone)."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        for topic in (self.teach_v1_question_topic(question_id),
                      self.teach_v1_meta_topic(question_id)):
            self._client.publish(topic, b"", qos=1, retain=True)

    def publish_teach_queue(self, queue: dict) -> None:
        """The retained queue totals (QoS 1). The sync engine
        publishes this LAST in every pass — see SPEC §4.3."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.teach_v1_queue_topic(),
            json.dumps(queue),
            qos=1,
            retain=True,
        )

    def publish_teach_ack(self, question_id: str, ack: dict) -> None:
        """Publish one filing ack for a teach answer (QoS 1, not
        retained — an ack is a moment in time, not a state)."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.teach_v1_ack_topic(question_id),
            json.dumps(ack),
            qos=1,
            retain=False,
        )

    def publish_teach_request_status(self, request_id: str,
                                     status: dict) -> None:
        """Publish one teach-on-demand request status (QoS 1,
        not retained — a status is a moment in time, not a
        state; the requested item itself is the retained
        state)."""
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        self._client.publish(
            self.teach_v1_request_status_topic(request_id),
            json.dumps(status),
            qos=1,
            retain=False,
        )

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

    def publish_current_confidence(
            self, class_name: str, confidence: float | None,
            last_seen_iso: str | None = None,
            *, max_age_seconds: float = 900.0) -> None:
        """Refresh the binary sensor's retained confidence attribute.

        The established attribute remains a fractional score (0.0–1.0).
        A no-detection frame publishes 0.0; state is sent on any score
        change, and at least every ``max_age_seconds`` while unchanged.
        """
        if self._client is None:
            raise MqttError("publish attempted before connect()")
        score = round(max(0.0, min(1.0, float(confidence or 0.0))), 3)
        now = time.monotonic()
        prior = self._confidence_state.get(class_name)
        if (prior is not None and prior[0] == score and
                now - prior[1] < max(1.0, float(max_age_seconds))):
            return
        attrs = {"confidence": score}
        if last_seen_iso:
            attrs["last_seen"] = last_seen_iso
        self._client.publish(
            self.attributes_topic(class_name), json.dumps(attrs),
            qos=1, retain=True)
        self._confidence_state[class_name] = (score, now)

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

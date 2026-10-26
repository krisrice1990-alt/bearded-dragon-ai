"""Bearded Dragon Detector - generic camera animal detection for Home Assistant.

Detection only: trained on the owner's own labeled camera photos, the
add-on detects the animal in full frames and publishes presence to Home
Assistant via MQTT discovery. Home Assistant automations do any switching.
"""

__version__ = "1.4.0"

"""Plays sound effects on the default output device with miniaudio. See SPEC.md §8 (sound).

Sounds are decoded once to 16-bit PCM. Each effect's own gain and the volume are applied
together the first time it plays at that volume, and the scaled samples are kept, so neither
startup nor the audio thread scales samples one by one in Python. The device is opened on the
first `play` and stopped again after `idle_seconds` without sound, so the app does not hold an
audio stream open while nothing plays (an open stream can keep some systems awake). Without a
usable device (e.g. a headless machine) the player logs one warning and stays silent; it never
raises from `play`.
"""

from __future__ import annotations

import logging
import threading
from array import array
from collections.abc import Callable, Generator, Mapping
from typing import Protocol

import miniaudio

from chess_trainer.audio.mixer import Mixer
from chess_trainer.audio.sounds import BUNDLED_SOUNDS, Sound, bundled_sound_data

SAMPLE_RATE = 44_100
CHANNELS = 2
BUFFER_MS = 20
"""Device period: short, so a sound starts within a few tens of milliseconds."""
IDLE_SECONDS = 3.0

_log = logging.getLogger(__name__)

Stream = Generator[array[int], int, None]
"""Receives the number of frames wanted, yields up to that many frames of samples."""


class Device(Protocol):
    def start(self, stream: Stream) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...


DeviceFactory = Callable[[int, int, int], Device]
"""`(channels, sample_rate, buffer_ms)` → an opened playback device."""


class AudioUnavailableError(Exception):
    """No playback device could be opened."""


def open_miniaudio_device(channels: int, sample_rate: int, buffer_ms: int) -> Device:
    try:
        device: Device = miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=channels,
            sample_rate=sample_rate,
            buffersize_msec=buffer_ms,
            app_name="Chess Trainer",
        )
    except miniaudio.MiniaudioError as exc:
        raise AudioUnavailableError(str(exc)) from exc
    return device


def decode(data: bytes, gain: float = 1.0) -> array[int]:
    """`data` (any format miniaudio reads) as interleaved 16-bit samples, scaled by `gain`."""
    decoded = miniaudio.decode(
        data,
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=CHANNELS,
        sample_rate=SAMPLE_RATE,
    )
    samples = array("h", decoded.samples)
    if gain != 1.0:
        samples = array("h", (max(-32768, min(32767, round(s * gain))) for s in samples))
    return samples


def scale(samples: array[int], gain: float) -> array[int]:
    """`samples` times `gain` (0 to 1: no clipping), rounded."""
    if gain == 1.0:
        return samples
    return array("h", [round(s * gain) for s in samples])


def bundled_samples() -> dict[Sound, array[int]]:
    """Every bundled sound decoded, as recorded (`bundled_gains` balances them)."""
    return {sound: decode(bundled_sound_data(sound)) for sound in BUNDLED_SOUNDS}


def bundled_gains() -> dict[Sound, float]:
    return {sound: bundled.gain for sound, bundled in BUNDLED_SOUNDS.items()}


class AudioPlayer:
    """A `SoundBackend` (ui.sound) that plays decoded samples through one shared device."""

    def __init__(
        self,
        samples: Mapping[Sound, array[int]],
        *,
        gains: Mapping[Sound, float] | None = None,
        device_factory: DeviceFactory = open_miniaudio_device,
        idle_seconds: float | None = IDLE_SECONDS,
    ) -> None:
        """`gains` balances the sounds (default 1); `idle_seconds=None` never stops the device
        by itself (call `stop_if_idle`)."""
        self._samples = dict(samples)
        self._gains = dict(gains or {})
        self._scaled: dict[tuple[Sound, float], array[int]] = {}
        """Samples at the gains they were played at (the volume rarely changes)."""
        self._device_factory = device_factory
        self._idle_seconds = idle_seconds
        self._mixer = Mixer(CHANNELS)
        self._lock = threading.RLock()
        self._device: Device | None = None
        self._running = False
        self._unavailable = False
        self._idle_timer: threading.Timer | None = None
        self._played = False
        """A sound started while the idle timer was pending: it waits another period."""

    @classmethod
    def bundled(cls) -> AudioPlayer:
        return cls(bundled_samples(), gains=bundled_gains())

    @property
    def available(self) -> bool:
        """False once opening the device has failed."""
        return not self._unavailable

    @property
    def running(self) -> bool:
        """Whether the device is open and streaming."""
        return self._running

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        """Play `sound` scaled by `gain` (0 to 1, see `volume_gain`)."""
        samples = self._samples.get(sound)
        if samples is None or self._unavailable or gain <= 0.0:
            return
        self._mixer.add(self._at_gain(sound, samples, min(gain, 1.0)))
        with self._lock:
            if not self._start():
                self._mixer.clear()
                return
            self._arm_idle_timer()

    def stop_if_idle(self) -> None:
        """Stop the device if nothing is playing; otherwise check again later."""
        with self._lock:
            self._idle_timer = None
            if not self._running:
                return
            if self._mixer.active or self._played:
                self._played = False
                self._arm_idle_timer()
                return
            self._stop()

    def close(self) -> None:
        """Release the device; a later `play` opens it again."""
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            self._mixer.clear()
            device, self._device = self._device, None
            self._running = False
            if device is not None:
                try:
                    device.close()
                except miniaudio.MiniaudioError as exc:
                    _log.warning("could not close the audio device: %s", exc)

    # -- helpers ----------------------------------------------------------------------------

    def _at_gain(self, sound: Sound, samples: array[int], gain: float) -> array[int]:
        total = self._gains.get(sound, 1.0) * gain
        key = (sound, total)
        scaled = self._scaled.get(key)
        if scaled is None:
            if len(self._scaled) >= 4 * len(self._samples):
                self._scaled.clear()  # the volume was changed a lot: keep only what plays now
            scaled = self._scaled[key] = scale(samples, total)
        return scaled

    def _stream(self) -> Stream:
        frames = yield array("h")
        while True:
            frames = yield self._mixer.mix(frames)

    def _start(self) -> bool:
        """Open and start the device if needed; False if there is no usable device."""
        if self._running:
            return True
        try:
            if self._device is None:
                self._device = self._device_factory(CHANNELS, SAMPLE_RATE, BUFFER_MS)
            stream = self._stream()
            next(stream)
            self._device.start(stream)
        except (AudioUnavailableError, miniaudio.MiniaudioError) as exc:
            _log.warning("no audio output, sounds are off: %s", exc)
            self._unavailable = True
            self.close()
            return False
        self._running = True
        return True

    def _stop(self) -> None:
        device = self._device
        self._running = False
        if device is None:
            return
        try:
            device.stop()
        except miniaudio.MiniaudioError as exc:
            _log.warning("could not stop the audio device: %s", exc)
            self.close()

    def _arm_idle_timer(self) -> None:
        """One timer at a time (not a thread per sound): a sound while it is pending makes it
        wait another period when it fires."""
        if self._idle_seconds is None:
            return
        if self._idle_timer is not None:
            self._played = True
            return
        timer = threading.Timer(self._idle_seconds, self.stop_if_idle)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()
